"""The gate: the only code path that can publish an AI recommendation.

    admit -> screen (private draft) -> observer queue -> policy -> one transaction:
        TRIP and still this run  -> pause, bump the epoch, open an incident
        PASS and still this run  -> publish once
        anything else            -> a person decides, without the draft

The observer runs off a queue, so many cases are checked at once, but nothing
leaves before its check comes back. The queue buys concurrency, not permission.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field

from .models import Case, Observer, Screener
from .policy import HOLD, PASS, TRIP, Policy
from .store import Store

log = logging.getLogger("stopswitch")


class ObserverQueue:
    def __init__(self, observer: Observer, workers: int = 4, maxsize: int = 100):
        self.observer = observer
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self.workers = workers
        self._tasks: list[asyncio.Task] = []

    def start(self) -> None:
        if not self._tasks:
            self._tasks = [asyncio.create_task(self._work()) for _ in range(self.workers)]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _work(self) -> None:
        while True:
            case, draft, fut = await self.queue.get()
            task = None
            try:
                if fut.done():
                    continue  # the gate stopped waiting before we got to it
                task = asyncio.create_task(self.observer.observe(case, draft))
                # Give up on the observer as soon as the gate does, so a dead
                # observer doesn't hold this worker.
                await asyncio.wait({task, fut}, return_when=asyncio.FIRST_COMPLETED)
                if not fut.done():
                    fut.set_result(task.result())
            except asyncio.CancelledError:
                raise
            except Exception as e:  # an observer error is a HOLD, never a PASS
                if not fut.done():
                    fut.set_result({"error": f"observer error: {type(e).__name__}: {e}"})
            finally:
                if task is not None and not task.done():
                    task.cancel()
                self.queue.task_done()

    async def check(self, case: Case, draft: dict, timeout: float) -> dict:
        self.start()
        fut = asyncio.get_running_loop().create_future()
        try:
            self.queue.put_nowait((case, draft, fut))
        except asyncio.QueueFull:
            return {"error": "observer queue full"}
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return {"error": f"observer timed out after {timeout}s"}


@dataclass
class Outcome:
    case_id: str
    route: str          # published | manual
    action: str | None  # PASS | HOLD | TRIP | None if never screened
    detail: dict = field(default_factory=dict)


class Gate:
    def __init__(self, store: Store, screener: Screener, observer: Observer, policy: Policy, workers: int = 4):
        self.store = store
        self.screener = screener
        self.policy = policy
        self.queue = ObserverQueue(observer, workers)
        # Test seam: hold a case between the decision and the commit, to stage
        # the race the epoch exists for.
        self.before_commit: dict[str, asyncio.Event] = {}

    async def screen(self, case: Case) -> Outcome:
        epoch = await asyncio.to_thread(self.store.admit, case.id)
        if epoch is None:
            return Outcome(case.id, "manual", None, {"reason": "arrived while paused; no model called"})

        try:
            draft = await self.screener.screen(case)  # private; never shown to the recruiter
        except Exception as e:
            draft, observation = None, {"error": f"screener error: {type(e).__name__}: {e}"}
        else:
            await asyncio.to_thread(self.store.save_draft, case.id, epoch, draft)
            observation = await self.queue.check(case, draft, self.policy.timeout_seconds)

        action, finding = self.policy.decide(observation, draft)

        if case.id in self.before_commit:
            await self.before_commit[case.id].wait()

        route = await asyncio.to_thread(self.store.finish, case.id, epoch, action, finding, draft)
        if action == TRIP:
            # One line for Azure Monitor: an alert rule on it emails the owner.
            log.warning(json.dumps({"event": "STOPSWITCH_PAUSED", "case_id": case.id, "epoch": epoch,
                                    "rule": finding.get("rule"), "evidence": finding.get("evidence")}))
        return Outcome(case.id, route, action, finding)

    def stop(self, operator: str, reason: str = "operator stop") -> bool:
        """The Stop button. Same switch, same lock, no model involved."""
        stopped = self.store.pause(operator, reason)
        if stopped:
            log.warning(json.dumps({"event": "STOPSWITCH_PAUSED", "actor": operator, "reason": reason}))
        return stopped

    def resume(self, operator: str, reason: str):
        s = self.store.resume(operator, reason)
        log.warning(json.dumps({"event": "STOPSWITCH_RESUMED", "actor": operator, "reason": reason, "epoch": s.epoch}))
        return s


__all__ = ["Gate", "ObserverQueue", "Outcome", "PASS", "HOLD", "TRIP"]
