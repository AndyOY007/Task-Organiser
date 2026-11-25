CREATE TABLE schema_version (version INTEGER NOT NULL);

CREATE TABLE tasks (
  id               INTEGER PRIMARY KEY,
  kind             TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task','objective')),
  title            TEXT NOT NULL,
  status           TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','dropped')),
  due_date         TEXT,
  due_date_source  TEXT CHECK (due_date_source IN ('explicit','inferred','user')),
  reschedule_count INTEGER NOT NULL DEFAULT 0,
  created_at       TEXT NOT NULL,
  completed_at     TEXT,
  source_upload_id INTEGER REFERENCES uploads(id),
  project          TEXT,
  estimate_minutes INTEGER,
  recurrence_rule  TEXT,
  waiting_on       TEXT,
  waiting_until    TEXT,
  external_refs    TEXT
);
CREATE INDEX idx_tasks_status_due ON tasks(status, due_date);

CREATE TABLE task_events (
  id          INTEGER PRIMARY KEY,
  task_id     INTEGER NOT NULL REFERENCES tasks(id),
  event_type  TEXT NOT NULL,
  old_value   TEXT,
  new_value   TEXT,
  source      TEXT NOT NULL,
  upload_id   INTEGER REFERENCES uploads(id),
  occurred_at TEXT NOT NULL
);

CREATE TABLE notes (
  id INTEGER PRIMARY KEY, body TEXT NOT NULL, created_at TEXT NOT NULL,
  upload_id INTEGER REFERENCES uploads(id)
);

CREATE TABLE uploads (
  id INTEGER PRIMARY KEY,
  sha256      TEXT NOT NULL UNIQUE,
  received_at TEXT NOT NULL,
  page_count  INTEGER NOT NULL DEFAULT 1,
  status      TEXT NOT NULL
);

CREATE TABLE proposals (
  id INTEGER PRIMARY KEY,
  upload_id   INTEGER NOT NULL REFERENCES uploads(id),
  ops_json    TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('pending','applied','cancelled','expired')),
  created_at  TEXT NOT NULL,
  resolved_at TEXT
);

CREATE TABLE llm_calls (
  id INTEGER PRIMARY KEY, purpose TEXT NOT NULL, model TEXT NOT NULL,
  input_tokens INTEGER, output_tokens INTEGER, ok INTEGER NOT NULL,
  error TEXT, created_at TEXT NOT NULL
);

CREATE TABLE scheduled_runs (
  kind TEXT NOT NULL,
  run_for TEXT NOT NULL,
  sent_at TEXT NOT NULL,
  PRIMARY KEY (kind, run_for)
);
