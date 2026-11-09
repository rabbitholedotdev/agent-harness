"""SQLite persistence and transactional lease ownership."""

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager


def now():
    """Return the current time in milliseconds."""
    return time.time_ns() // 1_000_000


def ttl():
    """Read and validate the lease duration."""
    value = int(os.environ.get("AGENT_HARNESS_LEASE_TTL_MS", "30000"))
    if value <= 0:
        raise ValueError("INVALID_INPUT")
    return value


class Store:
    """Persist runs, leases, events, and checkpoints."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("UNKNOWN_VERSION")
        self.db.executescript("""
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
        """)

    @contextmanager
    def tx(self):
        """Run statements in an immediate transaction."""
        try:
            self.db.execute("BEGIN IMMEDIATE")
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def run(self, run_id):
        row = self.db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("INVALID_STATE")
        return row

    def owner(self, run_id, lease):
        """Load a run after checking lease ownership."""
        row = self.run(run_id)
        if row["lease_expires_at"] <= now():
            raise ValueError("LEASE_EXPIRED")
        if row["owner_lease_id"] != lease:
            raise ValueError("RUN_LEASE_HELD")
        return row

    def event(self, run_id, event_type, step=None, reason=None, payload=None):
        """Append an event to a run."""
        self.db.execute(
            "INSERT INTO events VALUES (?,(SELECT COALESCE(MAX(seq),0)+1 FROM "
            "events WHERE run_id=?),?,?,?,?)",
            (
                run_id,
                run_id,
                step,
                event_type,
                reason,
                json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":")),
            ),
        )

    def checkpoint(self, run_id):
        """Persist the current run progress."""
        self.db.execute(
            "INSERT OR REPLACE INTO checkpoints SELECT "
            "run_id,cursor,steps_used,bytes_used,elapsed_ms,owner_lease_id,lease_expires_at"
            " FROM runs WHERE run_id=?",
            (run_id,),
        )

    def renew(self, run_id, lease):
        """Renew an owned run lease."""
        self.owner(run_id, lease)
        expiry = now() + ttl()
        self.db.execute(
            "UPDATE runs SET lease_expires_at=? WHERE run_id=?", (expiry, run_id)
        )
        self.db.execute(
            "UPDATE leases SET expires_at=? WHERE lease_id=?", (expiry, lease)
        )
        self.event(run_id, "lease_renewed")

    def create(self, case, label, fixtures, output, docs):
        """Create a run and acquire its initial lease."""
        run_id, lease = str(uuid.uuid4()), str(uuid.uuid4())
        expiry = now() + ttl()
        budgets = case["budgets"]
        with self.tx():
            self.db.execute(
                "INSERT INTO "
                "runs(run_id,case_id,session_id,status,max_steps,max_byt"
                "es,max_elapsed_ms,owner_lease_id,lease_expires_at,case_"
                "json,label_json,fixture_json,output)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    case["case_id"],
                    case["session_id"],
                    "running",
                    budgets["max_steps"],
                    budgets["max_bytes"],
                    budgets["max_elapsed_ms"],
                    lease,
                    expiry,
                    json.dumps(case),
                    json.dumps(label),
                    json.dumps(fixtures),
                    str(output),
                ),
            )
            self.db.execute(
                "INSERT INTO leases VALUES (?,?,?,?)", (lease, run_id, "python", expiry)
            )
            self.event(run_id, "run_created")
            self.event(run_id, "lease_acquired")
            for doc in docs:
                self.db.execute(
                    "INSERT INTO memory_docs VALUES (?,?,?,?)",
                    (doc["doc_id"], doc["session_id"], run_id, doc["text"]),
                )
                self.db.execute(
                    "INSERT INTO memory_fts VALUES (?,?,?,?)",
                    (doc["doc_id"], run_id, doc["session_id"], doc["text"]),
                )
            self.checkpoint(run_id)
        return run_id, lease

    def resume(self, run_id):
        """Acquire an expired run lease for recovery."""
        lease = str(uuid.uuid4())
        with self.tx():
            row = self.run(run_id)
            if row["status"] in ("completed", "failed", "cancelled"):
                raise ValueError("INVALID_STATE")
            if row["lease_expires_at"] > now():
                raise ValueError("RUN_LEASE_HELD")
            self.event(run_id, "lease_stolen")
            expiry = now() + ttl()
            self.db.execute(
                "UPDATE runs SET owner_lease_id=?,lease_expires_at=? WHERE run_id=?",
                (lease, expiry, run_id),
            )
            self.db.execute(
                "INSERT INTO leases VALUES (?,?,?,?)", (lease, run_id, "python", expiry)
            )
            self.event(run_id, "lease_acquired")
            step = self.db.execute(
                "SELECT * FROM steps WHERE run_id=? AND status='dispatched'", (run_id,)
            ).fetchone()
            if step:
                case = json.loads(row["case_json"])
                charge = min(
                    case.get("call_timeout_ms", 1000),
                    row["max_elapsed_ms"] - row["elapsed_ms"],
                )
                self.db.execute(
                    "UPDATE steps SET status='unknown' WHERE run_id=? AND step_no=?",
                    (run_id, step["step_no"]),
                )
                self.db.execute(
                    "UPDATE runs SET status='needs_resolution',elapsed_ms=elapsed_ms+?"
                    " WHERE run_id=?",
                    (charge, run_id),
                )
                self.event(
                    run_id,
                    "unknown_external_effect",
                    step["step_no"],
                    "UNKNOWN_EXTERNAL_EFFECT",
                    {"elapsed_charge_ms": charge},
                )
            self.checkpoint(run_id)
        return lease

    def cancel(self, run_id, lease):
        """Request cancellation of an owned run."""
        with self.tx():
            row = self.owner(run_id, lease)
            if row["status"] in ("completed", "failed", "cancelled"):
                raise ValueError("INVALID_STATE")
            if not row["cancel_requested"]:
                self.db.execute(
                    "UPDATE runs SET cancel_requested=1,status=CASE WHEN "
                    "status='running' THEN 'cancelling' ELSE status END WHERE run_id=?",
                    (run_id,),
                )
                self.event(run_id, "cancel_requested")
                self.checkpoint(run_id)
