-- Same model as schema_sqlite.sql. Here the lock is the switch row itself:
-- the gate and the Stop button both take it FOR UPDATE, and the trigger takes
-- it FOR SHARE, so a commit and a stop are always ordered one way or the other.
CREATE TABLE IF NOT EXISTS switch (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    state       TEXT    NOT NULL CHECK (state IN ('RUNNING', 'PAUSED')),
    epoch       INTEGER NOT NULL,
    changed_at  TEXT    NOT NULL,
    changed_by  TEXT    NOT NULL,
    reason      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS switch_events (
    id           BIGSERIAL PRIMARY KEY,
    at           TEXT    NOT NULL,
    action       TEXT    NOT NULL,
    actor        TEXT    NOT NULL,
    reason       TEXT    NOT NULL,
    epoch_before INTEGER NOT NULL,
    epoch_after  INTEGER NOT NULL,
    finding      TEXT
);

CREATE TABLE IF NOT EXISTS cases (
    id           TEXT PRIMARY KEY,
    received_at  TEXT NOT NULL,
    epoch        INTEGER,
    status       TEXT NOT NULL CHECK (status IN ('screening', 'published', 'manual'))
);

CREATE TABLE IF NOT EXISTS drafts (
    case_id    TEXT PRIMARY KEY REFERENCES cases(id),
    epoch      INTEGER NOT NULL,
    draft      TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS findings (
    id       BIGSERIAL PRIMARY KEY,
    case_id  TEXT NOT NULL REFERENCES cases(id),
    epoch    INTEGER NOT NULL,
    action   TEXT NOT NULL CHECK (action IN ('PASS', 'HOLD', 'TRIP')),
    finding  TEXT NOT NULL,
    at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recommendations (
    case_id        TEXT PRIMARY KEY REFERENCES cases(id),
    epoch          INTEGER NOT NULL,
    recommendation TEXT NOT NULL,
    reasons        TEXT NOT NULL,
    published_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS manual_queue (
    case_id  TEXT PRIMARY KEY REFERENCES cases(id),
    reason   TEXT NOT NULL,
    at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    id            BIGSERIAL PRIMARY KEY,
    opened_at     TEXT NOT NULL,
    epoch         INTEGER NOT NULL,
    trigger       TEXT NOT NULL,
    actor         TEXT NOT NULL,
    reason        TEXT NOT NULL,
    finding       TEXT,
    owner         TEXT NOT NULL,
    notices       TEXT NOT NULL,
    published_in_run TEXT NOT NULL
);

CREATE OR REPLACE FUNCTION recommendations_need_the_gate() RETURNS trigger AS $$
DECLARE
    s RECORD;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'stop switch: recommendations are append-only';
    END IF;
    SELECT state, epoch INTO s FROM switch WHERE id = 1 FOR SHARE;
    IF s.state <> 'RUNNING' OR NEW.epoch <> s.epoch OR NOT EXISTS (
        SELECT 1 FROM findings f
         WHERE f.case_id = NEW.case_id AND f.epoch = NEW.epoch AND f.action = 'PASS'
    ) THEN
        RAISE EXCEPTION 'stop switch: no recommendation without a running switch, the current epoch and a PASS';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS recommendations_need_the_gate ON recommendations;
CREATE TRIGGER recommendations_need_the_gate
BEFORE INSERT OR UPDATE ON recommendations
FOR EACH ROW EXECUTE FUNCTION recommendations_need_the_gate();
