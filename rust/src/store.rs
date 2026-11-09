//! Persist runs, leases, events, and checkpoints.

use rusqlite::{Connection, OptionalExtension};
use std::path::Path;
use std::time::Duration;

pub fn open(path: &Path) -> Result<Connection, String> {
    let db = Connection::open(path).map_err(sql_error)?;
    db.busy_timeout(Duration::from_millis(5000))
        .map_err(sql_error)?;
    db.execute_batch("PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL;")
        .map_err(sql_error)?;
    let version: i64 = db
        .query_row("PRAGMA user_version", [], |r| r.get(0))
        .map_err(sql_error)?;
    if version != 0 && version != 1 {
        return Err("UNKNOWN_VERSION".into());
    }
    db.execute_batch(include_str!("schema.sql"))
        .map_err(sql_error)?;
    Ok(db)
}

/// Read and validate the lease duration.
pub fn lease_ttl() -> Result<i64, &'static str> {
    let value = std::env::var("AGENT_HARNESS_LEASE_TTL_MS").unwrap_or_else(|_| "30000".into());
    value
        .parse::<i64>()
        .ok()
        .filter(|n| *n > 0)
        .ok_or("INVALID_INPUT")
}

/// Read and validate a cached observation.
pub fn cached(
    db: &Connection,
    key: &str,
) -> Result<(Option<serde_json::Value>, Option<&'static str>), rusqlite::Error> {
    let row: Option<(i64, String, String)> = db
        .query_row(
            concat!(
                "SELECT schema_version,value_json,value_hash FROM cache_entries ",
                "WHERE cache_key=?",
            ),
            [key],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    let Some((version, data, hash)) = row else {
        return Ok((None, None));
    };
    if version != 1 {
        return Ok((None, Some("CACHE_VERSION_MISMATCH")));
    }
    let value: serde_json::Value = match serde_json::from_str(&data) {
        Ok(v) => v,
        Err(_) => return Ok((None, Some("CACHE_CORRUPT"))),
    };
    let valid = value.as_object().is_some_and(|o| o.len() == 2)
        && value["status"]
            .as_i64()
            .is_some_and(|s| (100..=599).contains(&s))
        && value["response_body"].is_string()
        && crate::canonical::digest(&value).ok().as_deref() == Some(&hash);
    if valid {
        Ok((Some(value), None))
    } else {
        Ok((None, Some("CACHE_CORRUPT")))
    }
}

use rusqlite::params;
use serde_json::{json, Value};
use std::time::{SystemTime, UNIX_EPOCH};

/// Result returned by harness operations.
pub type HarnessResult<T> = Result<T, String>;
/// Backward-compatible name for a harness result.
pub type R<T> = HarnessResult<T>;
/// Map SQLite lock errors to the contract reason code.
pub fn sql_error(err: rusqlite::Error) -> String {
    if let rusqlite::Error::SqliteFailure(ref code, _) = err {
        if matches!(
            code.code,
            rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked
        ) {
            return "DB_BUSY".into();
        }
    }
    err.to_string()
}
/// Return the current time in milliseconds.
pub fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64
}
pub fn id() -> String {
    uuid::Uuid::new_v4().to_string()
}
/// Run a closure in an immediate transaction.
pub fn tx<T>(db: &Connection, f: impl FnOnce() -> HarnessResult<T>) -> HarnessResult<T> {
    db.execute_batch("BEGIN IMMEDIATE").map_err(sql_error)?;
    match f() {
        Ok(value) => match db.execute_batch("COMMIT") {
            Ok(()) => Ok(value),
            Err(err) => {
                let _ = db.execute_batch("ROLLBACK");
                Err(sql_error(err))
            }
        },
        Err(err) => {
            let _ = db.execute_batch("ROLLBACK");
            Err(err)
        }
    }
}
#[derive(Debug)]
/// A persisted run and its execution state.
pub struct Run {
    pub case_id: String,
    pub session_id: String,
    pub status: String,
    pub cursor: i64,
    pub steps_used: i64,
    pub bytes_used: i64,
    pub elapsed_ms: i64,
    pub max_steps: i64,
    pub max_bytes: i64,
    pub max_elapsed_ms: i64,
    pub owner: String,
    pub expires: i64,
    pub cancel: bool,
    pub case: Value,
    pub label: Value,
    pub fixtures: Value,
    pub output: String,
}
/// Load a run by ID.
pub fn run(db: &Connection, id: &str) -> HarnessResult<Run> {
    db.query_row(
        concat!(
            "SELECT ",
            "case_id,session_id,status,cursor,steps_used,bytes_used,elapsed_ms,",
            "max_steps,max_bytes,max_elapsed_ms,owner_lease_id,lease_expires_at,",
            "cancel_requested,case_json,label_json,fixture_json,output",
            " FROM runs WHERE run_id=?",
        ),
        [id],
        |r| {
            let parse = |n| -> rusqlite::Result<Value> {
                let s: String = r.get(n)?;
                serde_json::from_str(&s).map_err(|err| {
                    rusqlite::Error::FromSqlConversionFailure(
                        n,
                        rusqlite::types::Type::Text,
                        Box::new(err),
                    )
                })
            };
            Ok(Run {
                case_id: r.get(0)?,
                session_id: r.get(1)?,
                status: r.get(2)?,
                cursor: r.get(3)?,
                steps_used: r.get(4)?,
                bytes_used: r.get(5)?,
                elapsed_ms: r.get(6)?,
                max_steps: r.get(7)?,
                max_bytes: r.get(8)?,
                max_elapsed_ms: r.get(9)?,
                owner: r.get(10)?,
                expires: r.get(11)?,
                cancel: r.get::<_, i64>(12)? != 0,
                case: parse(13)?,
                label: parse(14)?,
                fixtures: parse(15)?,
                output: r.get(16)?,
            })
        },
    )
    .optional()
    .map_err(sql_error)?
    .ok_or_else(|| "INVALID_STATE".into())
}
/// Load a run after checking lease ownership.
pub fn owner(db: &Connection, id: &str, lease: &str) -> HarnessResult<Run> {
    let r = run(db, id)?;
    if r.expires <= now() {
        return Err("LEASE_EXPIRED".into());
    }
    if r.owner != lease {
        return Err("RUN_LEASE_HELD".into());
    }
    Ok(r)
}
/// Append an event to a run.
pub fn event(
    db: &Connection,
    id: &str,
    kind: &str,
    step: Option<i64>,
    reason: Option<&str>,
    payload: Value,
) -> HarnessResult<()> {
    db.execute(
        concat!(
            "INSERT INTO events VALUES (?,(SELECT COALESCE(MAX(seq),0)+1 FROM ",
            "events WHERE run_id=?),?,?,?,?)",
        ),
        params![id, id, step, kind, reason, payload.to_string()],
    )
    .map_err(sql_error)?;
    Ok(())
}
/// Persist the current run progress.
pub fn checkpoint(db: &Connection, id: &str) -> HarnessResult<()> {
    db.execute(
        concat!(
            "INSERT OR REPLACE INTO checkpoints SELECT ",
            "run_id,cursor,steps_used,bytes_used,elapsed_ms,owner_lease_id,lease_expires_at",
            " FROM runs WHERE run_id=?",
        ),
        [id],
    )
    .map_err(sql_error)?;
    Ok(())
}
/// Renew an owned run lease.
pub fn renew(db: &Connection, id: &str, lease: &str) -> HarnessResult<()> {
    owner(db, id, lease)?;
    let expiry = now() + lease_ttl().map_err(str::to_owned)?;
    db.execute(
        "UPDATE runs SET lease_expires_at=? WHERE run_id=?",
        params![expiry, id],
    )
    .map_err(sql_error)?;
    db.execute(
        "UPDATE leases SET expires_at=? WHERE lease_id=?",
        params![expiry, lease],
    )
    .map_err(sql_error)?;
    event(db, id, "lease_renewed", None, None, json!({}))
}
/// Create a run and acquire its initial lease.
pub fn create(
    db: &Connection,
    case: &Value,
    label: &Value,
    fixtures: &Value,
    output: &str,
    docs: &[Value],
) -> HarnessResult<(String, String)> {
    let run_id = id();
    let lease = id();
    let expiry = now() + lease_ttl().map_err(str::to_owned)?;
    let budgets = &case["budgets"];
    tx(db, || {
        db.execute(
            concat!(
                "INSERT INTO ",
                "runs(run_id,case_id,session_id,status,max_steps,max_bytes,max_ela",
                "psed_ms,owner_lease_id,lease_expires_at,case_json,label_json,fixt",
                "ure_json,output)",
                " VALUES (?,?,?,'running',?,?,?,?,?,?,?,?,?)",
            ),
            params![
                run_id,
                case["case_id"].as_str(),
                case["session_id"].as_str(),
                budgets["max_steps"].as_i64(),
                budgets["max_bytes"].as_i64(),
                budgets["max_elapsed_ms"].as_i64(),
                lease,
                expiry,
                case.to_string(),
                label.to_string(),
                fixtures.to_string(),
                output
            ],
        )
        .map_err(sql_error)?;
        db.execute(
            "INSERT INTO leases VALUES (?,?,?,?)",
            params![lease, run_id, "rust", expiry],
        )
        .map_err(sql_error)?;
        event(db, &run_id, "run_created", None, None, json!({}))?;
        event(db, &run_id, "lease_acquired", None, None, json!({}))?;
        for doc in docs {
            db.execute(
                "INSERT INTO memory_docs VALUES (?,?,?,?)",
                params![
                    doc["doc_id"].as_str(),
                    doc["session_id"].as_str(),
                    run_id,
                    doc["text"].as_str()
                ],
            )
            .map_err(sql_error)?;
            db.execute(
                "INSERT INTO memory_fts VALUES (?,?,?,?)",
                params![
                    doc["doc_id"].as_str(),
                    run_id,
                    doc["session_id"].as_str(),
                    doc["text"].as_str()
                ],
            )
            .map_err(sql_error)?;
        }
        checkpoint(db, &run_id)
    })?;
    Ok((run_id, lease))
}
/// Acquire an expired run lease for recovery.
pub fn resume(db: &Connection, run_id: &str) -> HarnessResult<String> {
    let lease = id();
    tx(db, || {
        let row = run(db, run_id)?;
        if ["completed", "failed", "cancelled"].contains(&row.status.as_str()) {
            return Err("INVALID_STATE".into());
        }
        if row.expires > now() {
            return Err("RUN_LEASE_HELD".into());
        }
        event(db, run_id, "lease_stolen", None, None, json!({}))?;
        let expiry = now() + lease_ttl().map_err(str::to_owned)?;
        db.execute(
            "UPDATE runs SET owner_lease_id=?,lease_expires_at=? WHERE run_id=?",
            params![lease, expiry, run_id],
        )
        .map_err(sql_error)?;
        db.execute(
            "INSERT INTO leases VALUES (?,?,?,?)",
            params![lease, run_id, "rust", expiry],
        )
        .map_err(sql_error)?;
        event(db, run_id, "lease_acquired", None, None, json!({}))?;
        let step: Option<i64> = db
            .query_row(
                "SELECT step_no FROM steps WHERE run_id=? AND status='dispatched'",
                [run_id],
                |r| r.get(0),
            )
            .optional()
            .map_err(sql_error)?;
        if let Some(step) = step {
            let charge = row
                .case
                .get("call_timeout_ms")
                .and_then(Value::as_i64)
                .unwrap_or(1000)
                .min(row.max_elapsed_ms - row.elapsed_ms);
            db.execute(
                "UPDATE steps SET status='unknown' WHERE run_id=? AND step_no=?",
                params![run_id, step],
            )
            .map_err(sql_error)?;
            db.execute(
                concat!(
                    "UPDATE runs SET status='needs_resolution',elapsed_ms=elapsed_ms+? ",
                    "WHERE run_id=?",
                ),
                params![charge, run_id],
            )
            .map_err(sql_error)?;
            event(
                db,
                run_id,
                "unknown_external_effect",
                Some(step),
                Some("UNKNOWN_EXTERNAL_EFFECT"),
                json!({"elapsed_charge_ms":charge}),
            )?;
        }
        checkpoint(db, run_id)
    })?;
    Ok(lease)
}
/// Request cancellation of an owned run.
pub fn cancel(db: &Connection, id: &str, lease: &str) -> HarnessResult<()> {
    tx(db, || {
        let r = owner(db, id, lease)?;
        if ["completed", "failed", "cancelled"].contains(&r.status.as_str()) {
            return Err("INVALID_STATE".into());
        }
        if !r.cancel {
            db.execute(
                concat!(
                    "UPDATE runs SET cancel_requested=1,status=CASE WHEN ",
                    "status='running' THEN 'cancelling' ELSE status END WHERE run_id=?",
                ),
                [id],
            )
            .map_err(sql_error)?;
            event(db, id, "cancel_requested", None, None, json!({}))?;
            checkpoint(db, id)?;
        }
        Ok(())
    })
}
