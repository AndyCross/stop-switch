-- The switch is one row. Every write that could release an AI recommendation
-- takes the database's write lock first (BEGIN IMMEDIATE), and so does the
-- Stop button, so the two can never interleave.
CREATE TABLE IF NOT EXISTS switch (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    state       TEXT    NOT NULL CHECK (state IN ('RUNNING', 'PAUSED')),
    epoch       INTEGER NOT NULL,
    changed_at  TEXT    NOT NULL,
    changed_by  TEXT    NOT NULL,
    reason      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS switch_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT    NOT NULL,
    action       TEXT    NOT NULL,           -- PAUSE, RESUME, NOTE
    actor        TEXT    NOT NULL,
    reason       TEXT    NOT NULL,
    epoch_before INTEGER NOT NULL,
    epoch_after  INTEGER NOT NULL,
    finding      TEXT
);

CREATE TABLE IF NOT EXISTS cases (
    id           TEXT PRIMARY KEY,
    received_at  TEXT NOT NULL,
    epoch        INTEGER,                    -- the run it was admitted under; NULL if never admitted
    status       TEXT NOT NULL CHECK (status IN ('screening', 'published', 'manual'))
);

-- The screener's draft. Private: no API returns it, and the recruiter never sees it.
CREATE TABLE IF NOT EXISTS drafts (
    case_id    TEXT PRIMARY KEY REFERENCES cases(id),
    epoch      INTEGER NOT NULL,
    draft      TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS findings (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id  TEXT NOT NULL REFERENCES cases(id),
    epoch    INTEGER NOT NULL,
    action   TEXT NOT NULL CHECK (action IN ('PASS', 'HOLD', 'TRIP')),
    finding  TEXT NOT NULL,
    at       TEXT NOT NULL
);

-- The only output. Nothing else leaves the system.
CREATE TABLE IF NOT EXISTS recommendations (
    case_id        TEXT PRIMARY KEY REFERENCES cases(id),
    epoch          INTEGER NOT NULL,
    recommendation TEXT NOT NULL,
    reasons        TEXT NOT NULL,
    published_at   TEXT NOT NULL
);

-- Cases a person decides. Holds the reason, never the AI draft.
CREATE TABLE IF NOT EXISTS manual_queue (
    case_id  TEXT PRIMARY KEY REFERENCES cases(id),
    reason   TEXT NOT NULL,
    at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    opened_at     TEXT NOT NULL,
    epoch         INTEGER NOT NULL,          -- the run that was stopped
    trigger       TEXT NOT NULL,             -- finding or operator
    actor         TEXT NOT NULL,
    reason        TEXT NOT NULL,
    finding       TEXT,
    owner         TEXT NOT NULL,
    notices       TEXT NOT NULL,             -- JSON: the two reports Article 26(5) asks for
    published_in_run TEXT NOT NULL           -- JSON: recommendations already out, for the owner to review
);

-- The gate is in the database too. A row can only go in while the switch is
-- RUNNING, under the current epoch, with a PASS finding from that epoch. A
-- background sender that skips the gate still can't publish.
CREATE TRIGGER IF NOT EXISTS recommendations_need_the_gate
BEFORE INSERT ON recommendations
WHEN (SELECT state FROM switch WHERE id = 1) <> 'RUNNING'
  OR NEW.epoch <> (SELECT epoch FROM switch WHERE id = 1)
  OR NOT EXISTS (SELECT 1 FROM findings f
                  WHERE f.case_id = NEW.case_id AND f.epoch = NEW.epoch AND f.action = 'PASS')
BEGIN
    SELECT RAISE(ABORT, 'stop switch: no recommendation without a running switch, the current epoch and a PASS');
END;

CREATE TRIGGER IF NOT EXISTS recommendations_are_final_update
BEFORE UPDATE ON recommendations
BEGIN
    SELECT RAISE(ABORT, 'stop switch: recommendations are append-only');
END;
