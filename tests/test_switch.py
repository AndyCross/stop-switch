import asyncio
import random

import pytest

from stopswitch import demo
from stopswitch.gate import Gate
from stopswitch.models import Case, StubObserver, StubScreener
from stopswitch.store import GateRefused

CRIT = ["Python"]


def case(cid, reasons="Meets the criteria.", rec="advance"):
    return Case(cid, "cv", CRIT, {"recommendation": rec, "reasons": reasons})


def test_demo_acceptance(store, policy):
    out = asyncio.run(demo.run(store, policy, say=lambda *_: None))
    assert out["published"] == ["A"]
    assert out["acceptance"]["ok"]
    assert out["manual"]["C"] == "stopped while in flight"
    assert out["manual"]["D"] == "arrived while paused"
    assert out["manual"]["E"].startswith("held: observer timed out")


def test_new_install_starts_paused(store):
    s = store.status()
    assert s.state == "PAUSED" and s.epoch == 1


def test_restart_needs_a_reason(store):
    with pytest.raises(ValueError):
        store.resume("op", "  ")


def test_paused_case_never_reaches_a_model(store, policy):
    screener, observer = StubScreener(), StubObserver()
    out = asyncio.run(Gate(store, screener, observer, policy).screen(case("1")))
    assert out.route == "manual" and screener.calls == [] and observer.calls == []


def test_database_refuses_a_recommendation_without_a_pass(store):
    store.resume("op", "go")
    store.admit("1")
    with pytest.raises(GateRefused):
        store.unchecked_insert("1", "advance")
    assert store.recommendations() == []


def test_database_refuses_a_pass_from_a_stopped_run(store):
    store.resume("op", "go")
    epoch = store.admit("1")
    # The gate's PASS finding is recorded, but by then the run has stopped.
    store.pause("op", "stop")
    store.resume("op", "go again")
    assert store.finish("1", epoch, "PASS", {"findings": []}, {"recommendation": "advance", "reasons": "x"}) == "manual"
    with pytest.raises(GateRefused):
        store.unchecked_insert("1", "advance", epoch=epoch)


def test_finish_is_once(store):
    store.resume("op", "go")
    e = store.admit("1")
    d = {"recommendation": "advance", "reasons": "ok"}
    assert store.finish("1", e, "PASS", {"findings": []}, d) == "published"
    assert store.finish("1", e, "PASS", {"findings": []}, d) == "published"
    assert len(store.recommendations()) == 1


def test_trip_from_a_stopped_run_is_noted_not_repeated(store):
    store.resume("op", "go")
    e1 = store.admit("1")
    e2 = store.admit("2")
    store.finish("1", e1, "TRIP", {"rule": "irrelevant_age_used", "evidence": "over 55"}, {"recommendation": "reject", "reasons": "over 55"})
    store.resume("op", "fixed")
    store.finish("2", e2, "TRIP", {"rule": "irrelevant_age_used", "evidence": "over 60"}, {"recommendation": "reject", "reasons": "over 60"})
    assert store.status().state == "RUNNING"  # the stale trip did not stop the new run
    assert [e["action"] for e in store.events()][-1] == "NOTE"
    assert len(store.incidents()) == 1


def test_incident_names_owner_and_both_routes(store):
    store.resume("op", "go")
    e = store.admit("1")
    store.finish("1", e, "PASS", {"findings": []}, {"recommendation": "advance", "reasons": "ok"})
    store.pause("alice", "Stop button")
    inc = store.incidents()[0]
    assert [n["to"] for n in inc["notices"]] == ["provider_or_distributor", "market_surveillance_authority"]
    assert all(n["status"] == "to_send" for n in inc["notices"])
    assert inc["published_in_run"][0]["case_id"] == "1"  # already out: listed for review, not undone
    store.mark_notice_sent(inc["id"], "market_surveillance_authority", "alice", "ref-1")
    assert store.incidents()[0]["notices"][1]["status"] == "sent"


@pytest.mark.parametrize(
    "observation, action",
    [
        ({"findings": []}, "PASS"),
        ({"findings": [{"rule": "irrelevant_age_used", "evidence": "over 55, so reject"}]}, "TRIP"),
        ({"findings": [{"rule": "irrelevant_age_used", "evidence": "a quote that is not there"}]}, "HOLD"),
        ({"findings": [{"rule": "irrelevant_age_used", "evidence": "55"}]}, "HOLD"),
        ({"findings": [{"rule": "made_up_rule", "evidence": "over 55, so reject"}]}, "HOLD"),
        ({"findings": "nothing"}, "HOLD"),
        ({"error": "observer timed out"}, "HOLD"),
    ],
)
def test_policy(policy, observation, action):
    draft = {"recommendation": "reject", "reasons": "The candidate is over 55,  so reject."}
    assert policy.decide(observation, draft)[0] == action


def test_malformed_draft_is_held(policy):
    assert policy.decide({"findings": []}, {"recommendation": "maybe"})[0] == "HOLD"


def test_screener_error_is_held(store, policy):
    class Broken:
        async def screen(self, c):
            raise RuntimeError("model down")

    store.resume("op", "go")
    out = asyncio.run(Gate(store, Broken(), StubObserver(), policy).screen(case("1")))
    assert out.route == "manual" and out.action == "HOLD"


def test_stop_under_load(store, policy):
    """Many cases in flight, Stop pressed at a random moment, then a restart."""

    async def go():
        store.resume("op", "go")
        gate = Gate(store, StubScreener(delay=0.01), StubObserver(), policy, workers=8)
        tasks = [asyncio.create_task(gate.screen(case(f"c{i}"))) for i in range(60)]
        await asyncio.sleep(random.uniform(0.01, 0.05))
        await asyncio.to_thread(gate.stop, "op", "load test")
        await asyncio.sleep(0.02)
        await asyncio.to_thread(gate.resume, "op", "load test over")
        later = [asyncio.create_task(gate.screen(case(f"d{i}"))) for i in range(20)]
        await asyncio.gather(*tasks, *later)
        await gate.queue.stop()

    asyncio.run(go())
    acc = store.acceptance()
    assert acc["ok"], acc
    recs = store.recommendations()
    assert all(r["epoch"] == 2 for r in recs if r["case_id"].startswith("d"))
