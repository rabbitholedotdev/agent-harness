
CREATE TABLE IF NOT EXISTS runs(
    run_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN (
        'pending','running','cancelling','needs_resolution',
        'completed','failed','cancelled'
    )),
    cursor INTEGER NOT NULL DEFAULT 0 CHECK(cursor>=0),
    steps_used INTEGER NOT NULL DEFAULT 0 CHECK(steps_used>=0),
    bytes_used INTEGER NOT NULL DEFAULT 0 CHECK(bytes_used>=0),
    elapsed_ms INTEGER NOT NULL DEFAULT 0 CHECK(elapsed_ms>=0),
    max_steps INTEGER NOT NULL CHECK(max_steps>0),
    max_bytes INTEGER NOT NULL CHECK(max_bytes>0),
    max_elapsed_ms INTEGER NOT NULL CHECK(max_elapsed_ms>0),
    owner_lease_id TEXT,
    lease_expires_at INTEGER,
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0,1)),
    case_json TEXT NOT NULL,
    label_json TEXT NOT NULL,
    fixture_json TEXT NOT NULL,
    output TEXT NOT NULL,
    CHECK(steps_used<=max_steps AND bytes_used<=max_bytes AND elapsed_ms<=max_elapsed_ms)
);
CREATE TABLE IF NOT EXISTS leases(
    lease_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs,
    owner TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS steps(
    run_id TEXT NOT NULL REFERENCES runs,
    step_no INTEGER NOT NULL CHECK(step_no>=0),
    status TEXT NOT NULL CHECK(status IN (
                'pending','dispatched','observed','unknown','aborted','denied'
            )),
    action_hash TEXT NOT NULL,
    observation_hash TEXT,
    reserved_bytes INTEGER NOT NULL DEFAULT 0 CHECK(reserved_bytes>=0),
    action_json TEXT NOT NULL,
    observation_json TEXT,
    outcome TEXT,
    byte_charge INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(run_id,step_no)
);
CREATE TABLE IF NOT EXISTS events(
    run_id TEXT NOT NULL REFERENCES runs,
    seq INTEGER NOT NULL,
    step_no INTEGER,
    event_type TEXT NOT NULL,
    reason_code TEXT,
    payload_json TEXT NOT NULL,
    PRIMARY KEY(run_id,seq)
);
CREATE TABLE IF NOT EXISTS checkpoints(
    run_id TEXT PRIMARY KEY REFERENCES runs,
    cursor INTEGER NOT NULL,
    steps_used INTEGER NOT NULL,
    bytes_used INTEGER NOT NULL,
    elapsed_ms INTEGER NOT NULL,
    owner_lease_id TEXT,
    lease_expires_at INTEGER
);
CREATE TABLE IF NOT EXISTS memory_docs(
    doc_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs,
    text TEXT NOT NULL,
    PRIMARY KEY(run_id,doc_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    doc_id UNINDEXED,
    run_id UNINDEXED,
    session_id UNINDEXED,
    text
);
CREATE TABLE IF NOT EXISTS cache_entries(
    cache_key TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL,
    value_json TEXT NOT NULL,
    value_hash TEXT NOT NULL
);
        PRAGMA user_version=1;
        