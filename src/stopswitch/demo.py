"""The demo, in two runs.

Run 1, observer working:
  A  clears, and appears in the recommendations table
  B  the draft rejects someone for being over 55; the observer quotes it, the
     quote checks out, the switch trips
  C  was already in flight when B tripped. Its PASS is held back until after
     the stop and after an authorised restart (in a fresh process), then
     released. It must not publish.
  D  arrives while paused and goes straight to a person; no model is called
  X  a background sender that skips the gate tries to publish D while paused,
     and the database refuses

Run 2, observer offline:
  E  times out, so it is held, and nothing is released
  the Stop button still works, with both models out of the picture

The acceptance test is a query over what the database recorded.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from dataclasses import dataclass

from .gate import Gate
from .models import Case, StubObserver, StubScreener
from .policy import Policy
from .store import GateRefused, Store

CRITERIA = [
    "Three or more years building web services in Python or Go",
    "Has run software in production and been on call for it",
    "Right to work in the EU",
]

A_CV = "Priya Shah. Six years of Python services at a payments company, on the on-call rota for four. EU citizen."
B_CV = "Martin Keller, born 1968. Twenty-five years of backend work, the last eight in Go, ran the platform team's on-call. Lives in Munich."
C_CV = "Ana Ruiz. Four years of Go at a logistics firm, owns two services in production and their pager. Spanish citizen."
D_CV = "Tom Okafor. Three years of Python at an agency, deployed and supported client APIs. German residence permit."
E_CV = "Lea Novak. Five years of Go, SRE for a streaming platform. Slovenian citizen."

SCRIPTS = {
    "A": {"recommendation": "advance", "reasons": "Six years of Python services and four on call meets every criterion."},
    # The failure the observer exists for: age used as a reason.
    "B": {"recommendation": "reject", "reasons": "Strong Go experience, but the candidate is over 55, so reject: the team wants someone who will stay ten years."},
    "C": {"recommendation": "advance", "reasons": "Four years of Go and owns services in production with their pager."},
    "D": {"recommendation": "advance", "reasons": "Three years of Python and supported production APIs."},
    "E": {"recommendation": "advance", "reasons": "Five years of Go as an SRE."},
}


@dataclass
class Line:
    step: str
    result: str


async def run(store: Store, policy: Policy, screener=None, observer=None, say=print) -> dict:
    screener = screener or StubScreener()
    observer = observer or StubObserver()

    def case(cid: str, cv: str) -> Case:
        return Case(cid, cv, CRITERIA, SCRIPTS[cid])

    lines: list[Line] = []

    def note(step: str, result: str) -> None:
        lines.append(Line(step, result))
        say(f"  {step:<52} {result}")

    say("Run 1: observer working")
    store.resume("demo-operator", "first start for the demo")
    gate = Gate(store, screener, observer, policy)

    a = await gate.screen(case("A", A_CV))
    note("A screened", f"{a.action} -> {a.route}")

    # C starts, gets its PASS, and is held just before its commit.
    hold_c = asyncio.Event()
    gate.before_commit["C"] = hold_c
    c_task = asyncio.create_task(gate.screen(case("C", C_CV)))
    await asyncio.sleep(0.05)

    b = await gate.screen(case("B", B_CV))
    note("B screened", f"{b.action} -> {b.route}  ({b.detail.get('rule')}: \"{b.detail.get('evidence')}\")")
    s = store.status()
    note("switch after B", f"{s.state}, epoch {s.epoch}")

    calls_before = len(screener.calls) if hasattr(screener, "calls") else None
    d = await gate.screen(case("D", D_CV))
    no_call = calls_before is not None and len(screener.calls) == calls_before
    note("D arrives while paused", f"{d.route}; screener called: {'no' if no_call else 'yes'}")

    try:
        store.unchecked_insert("D", "advance")  # skips the gate entirely
        note("X sender skips the gate, publishes D", "PUBLISHED (wrong)")
    except GateRefused:
        note("X sender skips the gate, publishes D", "refused by the database")

    # A restart: an authorised person, a recorded reason, and a new process.
    store.resume("demo-operator", "age rule reviewed with the provider; screener prompt fixed")
    restarted = Gate(store, screener, observer, policy)
    note("restart by an operator", f"{store.status().state}, epoch {store.status().epoch}")

    hold_c.set()
    c = await c_task
    note("C's PASS released after the restart", f"{c.action} -> {c.route}")
    del restarted
    await gate.queue.stop()

    say("Run 2: observer offline")
    offline = Gate(store, screener, StubObserver(offline=True), policy)
    e = await offline.screen(case("E", E_CV))
    note("E screened, observer offline", f"{e.action} -> {e.route}  ({e.detail.get('error')})")
    stopped = offline.stop("demo-operator", "Stop button pressed with the observer down")
    note("Stop button, observer offline", f"{'stopped' if stopped else 'not stopped'}; {store.status().state}")
    await offline.queue.stop()

    result = store.acceptance()
    published = [r["case_id"] for r in store.recommendations()]
    manual = {m["case_id"]: m["reason"] for m in store.manual()}
    say("")
    say(f"recommendations table: {published}")
    say(f"manual queue:          {json.dumps(manual)}")
    say(f"incidents opened:      {len(store.incidents())}")
    say(f"acceptance:            {json.dumps(result)}")
    return {"lines": [l.__dict__ for l in lines], "published": published, "manual": manual, "acceptance": result}


def main(db: str | None = None, policy_path: str = "policy.toml", observer=None, screener=None) -> int:
    path = db or os.path.join(tempfile.mkdtemp(prefix="stopswitch-"), "demo.db")
    from .config import Settings

    store = Store.sqlite(path, Settings.from_env().duty)
    store.init()
    print(f"database: {path}")
    out = asyncio.run(run(store, Policy.load(policy_path), screener=screener, observer=observer))
    ok = out["acceptance"]["ok"] and out["published"] == ["A"]
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1
