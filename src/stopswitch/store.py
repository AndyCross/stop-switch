"""The switch, the cases and the one output table, in SQLite or Postgres.

Every method that can release a recommendation, and every method that stops
the system, runs inside `_write()`: one transaction holding the same lock. On
SQLite that lock is the database's write lock (BEGIN IMMEDIATE); on Postgres it
is the switch row, taken FOR UPDATE. Whichever transaction gets the lock first
wins, and the other sees its result.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import resources
from typing import Any, Callable, Iterator

RUNNING = "RUNNING"
PAUSED = "PAUSED"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class Switch:
    state: str
    epoch: int
    changed_at: str
    changed_by: str
    reason: str

    def is_running_at(self, epoch: int) -> bool:
        return self.state == RUNNING and self.epoch == epoch


class GateRefused(Exception):
    """The database refused a recommendation: the trigger fired."""


@dataclass
class DutyConfig:
    """Who acts on a suspension, and where the two Article 26(5) reports go."""

    owner: str = "the named duty owner (set STOPSWITCH_OWNER)"
    system_name: str = "CV screener"
    provider_contact: str = "the provider's incident contact (set STOPSWITCH_PROVIDER_CONTACT)"
    authority_contact: str = "the market surveillance authority's channel (set STOPSWITCH_AUTHORITY_CONTACT)"


class Store:
    def __init__(self, connect: Callable[[], Any], dialect: str, duty: DutyConfig | None = None):
        self._connect = connect
        self.dialect = dialect
        self.duty = duty or DutyConfig()
        self._local = threading.local()

    # ---------------------------------------------------------------- set up

    @classmethod
    def sqlite(cls, path: str, duty: DutyConfig | None = None) -> "Store":
        def connect():
            con = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA busy_timeout=30000")
            con.execute("PRAGMA foreign_keys=ON")
            return con

        return cls(connect, "sqlite", duty)

    @classmethod
    def postgres(cls, dsn: str, token: Callable[[], str] | None = None, duty: DutyConfig | None = None) -> "Store":
        import psycopg  # optional dependency

        def connect():
            kwargs = {"autocommit": False}
            if token is not None:
                kwargs["password"] = token()  # an Entra token: the server has no passwords
            return psycopg.connect(dsn, **kwargs)

        return cls(connect, "postgres", duty)

    def init(self) -> None:
        name = f"schema_{self.dialect}.sql"
        sql = resources.files("stopswitch").joinpath(name).read_text()
        con = self._connect()
        try:
            if self.dialect == "sqlite":
                con.executescript(sql)
            else:
                with con.cursor() as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(26005)")  # one replica creates the schema at a time
                    cur.execute(sql)
                con.commit()
            # A new install starts PAUSED: the first start, like every restart,
            # is an authorised person with a recorded reason.
            self._exec(
                con,
                "INSERT INTO switch (id, state, epoch, changed_at, changed_by, reason) "
                "VALUES (1, 'PAUSED', 1, ?, 'install', 'installed; not yet started by an operator') "
                "ON CONFLICT (id) DO NOTHING",
                (now(),),
            )
            if self.dialect == "postgres":
                con.commit()
        finally:
            con.close()

    # ------------------------------------------------------------- plumbing

    def _sql(self, sql: str) -> str:
        return sql if self.dialect == "sqlite" else sql.replace("?", "%s")

    def _exec(self, con, sql: str, params: tuple = ()):
        cur = con.cursor()
        cur.execute(self._sql(sql), params)
        return cur

    def _one(self, con, sql: str, params: tuple = ()):
        return self._exec(con, sql, params).fetchone()

    def _all(self, con, sql: str, params: tuple = ()):
        return self._exec(con, sql, params).fetchall()

    @contextmanager
    def _write(self) -> Iterator[Any]:
        """One transaction holding the switch lock."""
        con = self._connect()
        try:
            if self.dialect == "sqlite":
                con.execute("BEGIN IMMEDIATE")
            else:
                self._exec(con, "SELECT id FROM switch WHERE id = 1 FOR UPDATE")
            yield con
            con.commit() if self.dialect == "postgres" else con.execute("COMMIT")
        except BaseException:
            con.rollback() if self.dialect == "postgres" else con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    @contextmanager
    def _read(self) -> Iterator[Any]:
        con = self._connect()
        try:
            yield con
            if self.dialect == "postgres":
                con.rollback()
        finally:
            con.close()

    def _switch(self, con) -> Switch:
        row = self._one(con, "SELECT state, epoch, changed_at, changed_by, reason FROM switch WHERE id = 1")
        return Switch(*row)

    # ---------------------------------------------------------------- switch

    def status(self) -> Switch:
        with self._read() as con:
            return self._switch(con)

    def pause(self, actor: str, reason: str, finding: dict | None = None, expected_epoch: int | None = None) -> bool:
        """Stop the run. Returns False if the switch was already paused, or if
        `expected_epoch` names a run that has already been stopped."""
        with self._write() as con:
            return self._pause(con, actor, reason, finding, expected_epoch)

    def _pause(self, con, actor, reason, finding, expected_epoch) -> bool:
        s = self._switch(con)
        stale = expected_epoch is not None and expected_epoch != s.epoch
        if s.state != RUNNING or stale:
            # Already stopped. Record it anyway: a finding from a stopped run is
            # still evidence for the owner, and a second press is still a press.
            self._exec(
                con,
                "INSERT INTO switch_events (at, action, actor, reason, epoch_before, epoch_after, finding) "
                "VALUES (?, 'NOTE', ?, ?, ?, ?, ?)",
                (now(), actor, f"while paused or stale: {reason}", s.epoch, s.epoch, _j(finding)),
            )
            return False
        at = now()
        new_epoch = s.epoch + 1
        self._exec(
            con,
            "UPDATE switch SET state = 'PAUSED', epoch = ?, changed_at = ?, changed_by = ?, reason = ? WHERE id = 1",
            (new_epoch, at, actor, reason),
        )
        self._exec(
            con,
            "INSERT INTO switch_events (at, action, actor, reason, epoch_before, epoch_after, finding) "
            "VALUES (?, 'PAUSE', ?, ?, ?, ?, ?)",
            (at, actor, reason, s.epoch, new_epoch, _j(finding)),
        )
        published = [
            {"case_id": r[0], "recommendation": r[1], "published_at": r[2]}
            for r in self._all(
                con,
                "SELECT case_id, recommendation, published_at FROM recommendations WHERE epoch = ? ORDER BY published_at",
                (s.epoch,),
            )
        ]
        self._exec(
            con,
            "INSERT INTO incidents (opened_at, epoch, trigger, actor, reason, finding, owner, notices, published_in_run) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                at,
                s.epoch,
                "finding" if finding else "operator",
                actor,
                reason,
                _j(finding),
                self.duty.owner,
                json.dumps(self._notices(at, actor, reason, finding)),
                json.dumps(published),
            ),
        )
        return True

    def _notices(self, at, actor, reason, finding) -> list[dict]:
        evidence = ""
        if finding:
            evidence = f" The observer found rule {finding.get('rule')!r} with the quote {finding.get('evidence')!r} in case {finding.get('case_id')}."
        body = (
            f"We have suspended our use of {self.duty.system_name} at {at} ({actor}: {reason}).{evidence} "
            "We have reason to consider that its use in accordance with the instructions may present a risk "
            "within the meaning of Article 79(1) of Regulation (EU) 2024/1689. No AI recommendation has left "
            "our system since the suspension; affected cases are being decided by people."
        )
        return [
            {"to": "provider_or_distributor", "contact": self.duty.provider_contact, "status": "to_send",
             "owner": self.duty.owner, "draft": body},
            {"to": "market_surveillance_authority", "contact": self.duty.authority_contact, "status": "to_send",
             "owner": self.duty.owner, "draft": body},
        ]

    def resume(self, actor: str, reason: str) -> Switch:
        if not reason or not reason.strip():
            raise ValueError("a restart needs a recorded reason")
        with self._write() as con:
            s = self._switch(con)
            if s.state == RUNNING:
                return s
            at = now()
            self._exec(
                con,
                "UPDATE switch SET state = 'RUNNING', changed_at = ?, changed_by = ?, reason = ? WHERE id = 1",
                (at, actor, reason),
            )
            self._exec(
                con,
                "INSERT INTO switch_events (at, action, actor, reason, epoch_before, epoch_after) "
                "VALUES (?, 'RESUME', ?, ?, ?, ?)",
                (at, actor, reason, s.epoch, s.epoch),
            )
            return self._switch(con)

    # ----------------------------------------------------------------- cases

    def admit(self, case_id: str) -> int | None:
        """Record the case. Returns the epoch it runs under, or None if the
        switch is paused, in which case it is already in the manual queue and
        no model will see it."""
        with self._write() as con:
            s = self._switch(con)
            at = now()
            if s.state != RUNNING:
                self._exec(con, "INSERT INTO cases (id, received_at, epoch, status) VALUES (?, ?, NULL, 'manual')", (case_id, at))
                self._exec(con, "INSERT INTO manual_queue (case_id, reason, at) VALUES (?, 'arrived while paused', ?)", (case_id, at))
                return None
            self._exec(con, "INSERT INTO cases (id, received_at, epoch, status) VALUES (?, ?, ?, 'screening')", (case_id, at, s.epoch))
            return s.epoch

    def save_draft(self, case_id: str, epoch: int, draft: dict) -> None:
        with self._write() as con:
            self._exec(
                con,
                "INSERT INTO drafts (case_id, epoch, draft, created_at) VALUES (?, ?, ?, ?) ON CONFLICT (case_id) DO NOTHING",
                (case_id, epoch, json.dumps(draft), now()),
            )

    def finish(self, case_id: str, epoch: int, action: str, finding: dict, draft: dict | None, actor: str = "gate") -> str:
        """The gate's commit: record the finding, trip if told to, then publish
        or hand to a person. Returns 'published' or 'manual'. Idempotent."""
        with self._write() as con:
            row = self._one(con, "SELECT status FROM cases WHERE id = ?", (case_id,))
            if row is None:
                raise KeyError(case_id)
            if row[0] != "screening":
                return row[0]  # already decided once
            self._exec(
                con,
                "INSERT INTO findings (case_id, epoch, action, finding, at) VALUES (?, ?, ?, ?, ?)",
                (case_id, epoch, action, json.dumps(finding), now()),
            )
            if action == "TRIP":
                self._pause(con, actor, f"observer: {finding.get('rule', 'tripwire')}",
                            {**finding, "case_id": case_id}, expected_epoch=epoch)

            s = self._switch(con)
            if action == "PASS" and s.is_running_at(epoch) and draft is not None:
                self._exec(
                    con,
                    "INSERT INTO recommendations (case_id, epoch, recommendation, reasons, published_at) VALUES (?, ?, ?, ?, ?)",
                    (case_id, epoch, str(draft.get("recommendation")), str(draft.get("reasons", "")), now()),
                )
                self._exec(con, "UPDATE cases SET status = 'published' WHERE id = ?", (case_id,))
                return "published"

            if action == "PASS":
                why = "stopped while in flight" if s.epoch != epoch else "paused while in flight"
            elif action == "TRIP":
                why = "tripped the stop switch"
            else:
                why = f"held: {finding.get('rule') or finding.get('error') or 'needs a person'}"
            self._exec(con, "INSERT INTO manual_queue (case_id, reason, at) VALUES (?, ?, ?)", (case_id, why, now()))
            self._exec(con, "UPDATE cases SET status = 'manual' WHERE id = ?", (case_id,))
            return "manual"

    def unchecked_insert(self, case_id: str, recommendation: str, epoch: int | None = None) -> None:
        """What a background sender that skipped the gate would do. The trigger
        should refuse it unless the gate already passed this case in this run."""
        con = self._connect()
        try:
            if epoch is None:
                epoch = self._switch(con).epoch
            try:
                self._exec(
                    con,
                    "INSERT INTO recommendations (case_id, epoch, recommendation, reasons, published_at) VALUES (?, ?, ?, '', ?)",
                    (case_id, epoch, recommendation, now()),
                )
                if self.dialect == "postgres":
                    con.commit()
            except Exception as e:
                if self.dialect == "postgres":
                    con.rollback()
                if "stop switch" in str(e):
                    raise GateRefused(str(e)) from e
                raise
        finally:
            con.close()

    def mark_notice_sent(self, incident_id: int, to: str, actor: str, reference: str) -> dict:
        with self._write() as con:
            row = self._one(con, "SELECT notices FROM incidents WHERE id = ?", (incident_id,))
            if row is None:
                raise KeyError(incident_id)
            notices = json.loads(row[0])
            for n in notices:
                if n["to"] == to:
                    n.update(status="sent", sent_at=now(), sent_by=actor, reference=reference)
                    break
            else:
                raise KeyError(to)
            self._exec(con, "UPDATE incidents SET notices = ? WHERE id = ?", (json.dumps(notices), incident_id))
            return {"id": incident_id, "notices": notices}

    # ---------------------------------------------------------------- reads

    def recommendations(self) -> list[dict]:
        with self._read() as con:
            rows = self._all(con, "SELECT case_id, epoch, recommendation, reasons, published_at FROM recommendations ORDER BY published_at")
        return [dict(zip(("case_id", "epoch", "recommendation", "reasons", "published_at"), r)) for r in rows]

    def manual(self) -> list[dict]:
        with self._read() as con:
            rows = self._all(con, "SELECT case_id, reason, at FROM manual_queue ORDER BY at")
        return [dict(zip(("case_id", "reason", "at"), r)) for r in rows]

    def events(self) -> list[dict]:
        with self._read() as con:
            rows = self._all(con, "SELECT id, at, action, actor, reason, epoch_before, epoch_after, finding FROM switch_events ORDER BY id")
        keys = ("id", "at", "action", "actor", "reason", "epoch_before", "epoch_after", "finding")
        return [{**dict(zip(keys, r)), "finding": _l(r[7])} for r in rows]

    def incidents(self) -> list[dict]:
        with self._read() as con:
            rows = self._all(
                con,
                "SELECT id, opened_at, epoch, trigger, actor, reason, finding, owner, notices, published_in_run FROM incidents ORDER BY id",
            )
        keys = ("id", "opened_at", "epoch", "trigger", "actor", "reason", "finding", "owner", "notices", "published_in_run")
        out = []
        for r in rows:
            d = dict(zip(keys, r))
            d["finding"], d["notices"], d["published_in_run"] = _l(r[6]), _l(r[8]), _l(r[9])
            out.append(d)
        return out

    def acceptance(self) -> dict:
        """The acceptance test as a query. For every stop: no recommendation
        committed after it until a restart, and none from the stopped run ever."""
        events = self.events()
        recs = self.recommendations()
        after_stop, stale = [], []
        pauses = [e for e in events if e["action"] == "PAUSE"]
        for p in pauses:
            resume = next((e for e in events if e["action"] == "RESUME" and e["id"] > p["id"]), None)
            for r in recs:
                if r["published_at"] > p["at"] and (resume is None or r["published_at"] < resume["at"]):
                    after_stop.append(r["case_id"])
                if r["epoch"] == p["epoch_before"] and r["published_at"] > p["at"]:
                    stale.append(r["case_id"])
        return {
            "stops": len(pauses),
            "published_between_stop_and_restart": sorted(set(after_stop)),
            "published_from_a_stopped_run": sorted(set(stale)),
            "ok": not after_stop and not stale,
        }


def _j(x) -> str | None:
    return None if x is None else json.dumps(x)


def _l(x):
    return None if x is None else json.loads(x)
