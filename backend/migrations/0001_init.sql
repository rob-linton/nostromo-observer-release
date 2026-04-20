-- Session Observer schema v1.
-- Verified against PLAN.md §2. Indexes use compound (ts DESC, id DESC) to handle
-- clock-skew / NTP-jump / out-of-order JSONL replay.

PRAGMA user_version = 1;

CREATE TABLE events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ts                REAL    NOT NULL,
    received_at       REAL    NOT NULL,
    session_id        TEXT    NOT NULL,
    hook_event        TEXT    NOT NULL,
    notification_kind TEXT,
    tool_name         TEXT,
    tool_use_id       TEXT,
    cwd               TEXT    NOT NULL,
    transcript_path   TEXT,
    payload           TEXT    NOT NULL,
    summary           TEXT,
    dedupe_key        TEXT    NOT NULL,
    schema_hint       TEXT
);
CREATE INDEX idx_events_session_ts ON events(session_id, ts DESC, id DESC);
CREATE INDEX idx_events_ts         ON events(ts DESC, id DESC);
CREATE INDEX idx_events_hook       ON events(hook_event);
CREATE UNIQUE INDEX idx_events_dedupe ON events(dedupe_key);

CREATE TABLE sessions (
    session_id     TEXT    PRIMARY KEY,
    cwd            TEXT    NOT NULL,
    project_name   TEXT    NOT NULL,
    started_at     REAL    NOT NULL,
    last_event_at  REAL    NOT NULL,
    last_event_id  INTEGER NOT NULL,
    ended_at       REAL,
    label          TEXT
);

CREATE TABLE summaries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    range_hash   TEXT    NOT NULL UNIQUE,
    from_ts      REAL    NOT NULL,
    to_ts        REAL    NOT NULL,
    generated_at REAL    NOT NULL,
    content      TEXT    NOT NULL
);

CREATE TABLE alerts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ts               REAL    NOT NULL,
    session_id       TEXT    NOT NULL,
    kind             TEXT    NOT NULL,  -- 'waiting_input' | 'error' | 'idle_after_wait'
    trigger_event_id INTEGER NOT NULL,
    acknowledged     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_alerts_session_ts ON alerts(session_id, ts DESC);
CREATE INDEX idx_alerts_unack      ON alerts(acknowledged) WHERE acknowledged = 0;
