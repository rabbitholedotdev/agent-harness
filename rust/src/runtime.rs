//! Execute and resolve durable runs.

use crate::{cache, canonical, memory, mock_http, policy, store};
use rusqlite::{params, Connection, OptionalExtension};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    fs::OpenOptions,
    io::Write,
    time::{Duration, Instant},
};
use store::{checkpoint, event, owner, run, tx, HarnessResult};
fn sql(e: rusqlite::Error) -> String {
    store::sql_error(e)
}
fn hash(v: &Value) -> HarnessResult<String> {
    canonical::digest(v).map_err(str::to_owned)
}
fn fault(point: &str) {
    if std::env::var("AGENT_HARNESS_BARRIER").ok().as_deref() == Some(point) {
        std::fs::write(std::env::var("AGENT_HARNESS_BARRIER_FILE").unwrap(), "").unwrap();
        loop {
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }
    if std::env::var("AGENT_HARNESS_FAULT").ok().as_deref() == Some(point) {
        std::process::exit(86);
    }
}
fn ms(start: Instant) -> i64 {
    start.elapsed().as_millis() as i64
}
fn num(v: &Value, name: &str, default: i64) -> i64 {
    v.get(name).and_then(Value::as_i64).unwrap_or(default)
}
#[derive(Serialize)]
struct Projection<'a> {
    case_id: &'a str,
    step_no: i64,
    action_hash: String,
    outcome: Option<String>,
    observation_hash: Option<String>,
    step_charge: i32,
    byte_charge: i64,
}
#[derive(Serialize)]
struct ResultProjection<'a> {
    case_id: &'a str,
    policy_result: &'a str,
    policy_codes: Vec<String>,
}
#[derive(Serialize)]
struct Trajectory<'a> {
    schema_version: i32,
    run_id: &'a str,
    case_id: &'a str,
    session_id: &'a str,
    seq: i64,
    step_no: Option<i64>,
    event_type: String,
    reason_code: Option<String>,
    payload: Value,
}
/// Append durable run projections to the output file.
pub fn write_outputs(db: &Connection, id: &str) -> HarnessResult<String> {
    let r = run(db, id)?;
    let mut out = OpenOptions::new()
        .append(true)
        .open(&r.output)
        .map_err(|e| e.to_string())?;
    let mut stmt = db
        .prepare(concat!(
            "SELECT seq,step_no,event_type,reason_code,payload_json FROM ",
            "events WHERE run_id=? ORDER BY seq",
        ))
        .map_err(sql)?;
    let rows = stmt
        .query_map([id], |row| {
            Ok((
                row.get::<_, i64>(0)?,
                row.get::<_, Option<i64>>(1)?,
                row.get::<_, String>(2)?,
                row.get::<_, Option<String>>(3)?,
                row.get::<_, String>(4)?,
            ))
        })
        .map_err(sql)?;
    let mut codes = Vec::new();
    for row in rows {
        let (seq, step, kind, reason, payload) = row.map_err(sql)?;
        if kind == "policy_decision" {
            codes.push(reason.clone().unwrap_or_default());
        }
        let record = Trajectory {
            schema_version: 1,
            run_id: id,
            case_id: &r.case_id,
            session_id: &r.session_id,
            seq,
            step_no: step,
            event_type: kind,
            reason_code: reason,
            payload: serde_json::from_str(&payload).map_err(|e| e.to_string())?,
        };
        writeln!(out, "{}", serde_json::to_string(&record).unwrap()).map_err(|e| e.to_string())?;
    }
    let mut out = OpenOptions::new()
        .append(true)
        .open(format!("{}.normalized.jsonl", r.output))
        .map_err(|e| e.to_string())?;
    let mut stmt = db
        .prepare(concat!(
            "SELECT ",
            "step_no,status,action_hash,outcome,observation_hash,byte_charge ",
            "FROM steps WHERE run_id=? ORDER BY step_no",
        ))
        .map_err(sql)?;
    let rows = stmt
        .query_map([id], |row| {
            Ok((
                row.get::<_, i64>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, String>(2)?,
                row.get::<_, Option<String>>(3)?,
                row.get::<_, Option<String>>(4)?,
                row.get::<_, i64>(5)?,
            ))
        })
        .map_err(sql)?;
    for row in rows {
        let (step, status, action, outcome, observation, bytes) = row.map_err(sql)?;
        let p = Projection {
            case_id: &r.case_id,
            step_no: step,
            action_hash: action,
            outcome,
            observation_hash: observation,
            step_charge: if status == "denied" { 0 } else { 1 },
            byte_charge: bytes,
        };
        writeln!(out, "{}", serde_json::to_string(&p).unwrap()).map_err(|e| e.to_string())?;
    }
    let result = if json!(codes) == r.label["expected_codes"]
        && r.label["expected_result"] == r.case["expected_policy"]
    {
        "pass"
    } else {
        "fail"
    };
    writeln!(
        out,
        "{}",
        serde_json::to_string(&ResultProjection {
            case_id: &r.case_id,
            policy_result: result,
            policy_codes: codes
        })
        .unwrap()
    )
    .map_err(|e| e.to_string())?;
    Ok(result.into())
}
fn deny(
    db: &Connection,
    id: &str,
    lease: &str,
    index: i64,
    action: &Value,
    code: &str,
) -> HarnessResult<()> {
    tx(db, || {
        let r = owner(db, id, lease)?;
        if r.cancel {
            return Ok(());
        }
        if r.cursor != index || r.status != "running" {
            return Err("INVALID_STATE".into());
        }
        db.execute(
            concat!(
                "INSERT INTO ",
                "steps(run_id,step_no,status,action_hash,action_json,outcome) ",
                "VALUES (?,?,'denied',?,?,?)",
            ),
            params![id, index, hash(action)?, action.to_string(), code],
        )
        .map_err(sql)?;
        event(
            db,
            id,
            "policy_decision",
            Some(index),
            Some(code),
            json!({"decision":"DENY"}),
        )?;
        db.execute("UPDATE runs SET status='failed' WHERE run_id=?", [id])
            .map_err(sql)?;
        event(
            db,
            id,
            "run_terminal",
            Some(index),
            Some(code),
            json!({"status":"failed"}),
        )?;
        checkpoint(db, id)
    })
}
/// Execute a run until it reaches a stopping state.
pub fn execute(db: &Connection, id: &str, lease: &str) -> HarnessResult<String> {
    loop {
        let r = run(db, id)?;
        let index = r.cursor;
        if r.status == "needs_resolution" {
            return Err("UNKNOWN_EXTERNAL_EFFECT".into());
        }
        if ["completed", "failed", "cancelled"].contains(&r.status.as_str()) {
            return write_outputs(db, id);
        }
        let actions = r.case["actions"].as_array().ok_or("INVALID_INPUT")?;
        if r.cancel || index as usize >= actions.len() {
            let status = if r.cancel { "cancelled" } else { "completed" };
            tx(db, || {
                owner(db, id, lease)?;
                db.execute(
                    "UPDATE runs SET status=? WHERE run_id=?",
                    params![status, id],
                )
                .map_err(sql)?;
                event(
                    db,
                    id,
                    "run_terminal",
                    None,
                    if status == "cancelled" {
                        Some("CANCELLED")
                    } else {
                        None
                    },
                    json!({"status":status}),
                )?;
                checkpoint(db, id)
            })?;
            continue;
        }
        tx(db, || {
            store::renew(db, id, lease)?;
            checkpoint(db, id)
        })?;
        let r = run(db, id)?;
        let action = &r.case["actions"][index as usize];
        let timeout = num(&r.case, "call_timeout_ms", 1000);
        let reserve = num(&r.case, "response_reservation_bytes", 1048576);
        let start = Instant::now();
        let remaining = r.max_bytes - r.bytes_used;
        let time_left = r.max_elapsed_ms - r.elapsed_ms;
        let mut code = "OK";
        let mut observation = None;
        let mut hit = None;
        let mut miss = None;
        let mut route = None;
        if action["kind"] == "mock_http.request" {
            code = policy::path_reason(action["path"].as_str().unwrap_or(""));
            let routes = r.fixtures["routes"].as_array().ok_or("INVALID_INPUT")?;
            if code == "OK"
                && !routes
                    .iter()
                    .any(|x| x["method"] == action["method"] && x["path"] == action["path"])
            {
                code = "NOT_ALLOWLISTED";
            }
            if code == "OK" {
                route = mock_http::lookup(routes, action);
                if route.is_none() {
                    code = "FIXTURE_NOT_FOUND";
                }
            }
        } else {
            match memory::retrieve(
                db,
                id,
                &r.session_id,
                action["query"].as_str().ok_or("INVALID_INPUT")?,
                action["limit"].as_i64().ok_or("INVALID_INPUT")?,
            ) {
                Ok(v) => observation = Some(json!(v)),
                Err(err) => code = err,
            }
        }
        if code == "OK" && r.steps_used >= r.max_steps {
            code = "STEP_BUDGET_EXCEEDED";
        }
        let mut key = None;
        if code == "OK" && route.is_some_and(|x| x["idempotent"] == true) {
            let k = cache::key(&r.case, &r.fixtures, action).map_err(str::to_owned)?;
            (hit, miss) = store::cached(db, &k).map_err(sql)?;
            key = Some(k);
        }
        if code == "OK" {
            let size = if let Some(ref h) = hit {
                h["response_body"].as_str().unwrap().len() as i64
            } else if action["kind"] == "retrieve" {
                canonical::canonical(observation.as_ref().unwrap())
                    .map_err(str::to_owned)?
                    .len() as i64
            } else {
                reserve
            };
            if size > remaining {
                code = "BYTE_BUDGET_EXCEEDED";
            } else if time_left
                < if route.is_some() && hit.is_none() {
                    timeout
                } else {
                    1
                }
            {
                code = "TIME_BUDGET_EXCEEDED";
            }
        }
        if code != "OK" {
            deny(db, id, lease, index, action, code)?;
            continue;
        }
        if action["kind"] == "retrieve" && ms(start) >= time_left {
            tx(db, || {
                let x = owner(db, id, lease)?;
                if x.cancel {
                    return Ok(());
                }
                if x.cursor != index || x.status != "running" {
                    return Err("INVALID_STATE".into());
                }
                event(
                    db,
                    id,
                    "policy_decision",
                    Some(index),
                    Some("OK"),
                    json!({"decision":"ALLOW"}),
                )?;
                event(
                    db,
                    id,
                    "policy_decision",
                    Some(index),
                    Some("TOOL_TIMEOUT"),
                    json!({"decision":"DENY"}),
                )?;
                db.execute(
                    concat!(
                        "INSERT INTO ",
                        "steps(run_id,step_no,status,action_hash,action_json,outcome) ",
                        "VALUES (?,?,'observed',?,?,'TOOL_TIMEOUT')",
                    ),
                    params![id, index, hash(action)?, action.to_string()],
                )
                .map_err(sql)?;
                db.execute(
                    concat!(
                        "UPDATE runs SET ",
                        "steps_used=steps_used+1,elapsed_ms=max_elapsed_ms,cursor=cursor+1,",
                        "status='failed'",
                        " WHERE run_id=?",
                    ),
                    [id],
                )
                .map_err(sql)?;
                event(
                    db,
                    id,
                    "run_terminal",
                    Some(index),
                    Some("TOOL_TIMEOUT"),
                    json!({"status":"failed"}),
                )?;
                checkpoint(db, id)
            })?;
            continue;
        }
        if action["kind"] == "retrieve" || hit.is_some() {
            let is_hit = hit.is_some();
            let value = hit.or(observation).unwrap();
            let n = if is_hit {
                value["response_body"].as_str().unwrap().len()
            } else {
                canonical::canonical(&value).map_err(str::to_owned)?.len()
            } as i64;
            let duration = ms(start).min(time_left);
            let h = hash(&value)?;
            tx(db, || {
                let x = owner(db, id, lease)?;
                if x.cancel {
                    return Ok(());
                }
                if x.cursor != index || x.status != "running" {
                    return Err("INVALID_STATE".into());
                }
                event(
                    db,
                    id,
                    "policy_decision",
                    Some(index),
                    Some("OK"),
                    json!({"decision":"ALLOW"}),
                )?;
                db.execute(
                    "INSERT INTO steps VALUES (?,?,'observed',?,?,0,?,?,'OK',?)",
                    params![
                        id,
                        index,
                        hash(action)?,
                        h,
                        action.to_string(),
                        value.to_string(),
                        n
                    ],
                )
                .map_err(sql)?;
                db.execute(
                    concat!(
                        "UPDATE runs SET ",
                        "steps_used=steps_used+1,bytes_used=bytes_used+?,",
                        "elapsed_ms=elapsed_ms+?,cursor=cursor+1",
                        " WHERE run_id=?",
                    ),
                    params![n, duration, id],
                )
                .map_err(sql)?;
                let payload = json!({
                    "observation_hash": h, "step_charge": 1,
                    "byte_charge": n, "elapsed_charge_ms": duration
                });
                event(
                    db,
                    id,
                    if is_hit {
                        "cache_hit"
                    } else {
                        "memory_retrieved"
                    },
                    Some(index),
                    None,
                    payload.clone(),
                )?;
                event(db, id, "observation", Some(index), Some("OK"), payload)?;
                checkpoint(db, id)
            })?;
            continue;
        }
        let mut dispatched = false;
        tx(db, || {
            let x = owner(db, id, lease)?;
            if x.cancel {
                return Ok(());
            }
            if x.cursor != index || x.status != "running" {
                return Err("INVALID_STATE".into());
            }
            event(
                db,
                id,
                "policy_decision",
                Some(index),
                Some("OK"),
                json!({"decision":"ALLOW"}),
            )?;
            if key.is_some() {
                event(
                    db,
                    id,
                    "cache_miss",
                    Some(index),
                    miss,
                    json!({"cache_miss_reason":miss}),
                )?;
            }
            db.execute(
                concat!(
                    "INSERT INTO ",
                    "steps(run_id,step_no,status,action_hash,reserved_bytes,action_json)",
                    " VALUES (?,?,'dispatched',?,?,?)",
                ),
                params![id, index, hash(action)?, reserve, action.to_string()],
            )
            .map_err(sql)?;
            db.execute(
                concat!(
                    "UPDATE runs SET steps_used=steps_used+1,bytes_used=bytes_used+? ",
                    "WHERE run_id=?",
                ),
                params![reserve, id],
            )
            .map_err(sql)?;
            event(
                db,
                id,
                "dispatch_intent",
                Some(index),
                None,
                json!({"action_hash":hash(action)?,"step_charge":1,"byte_reservation":reserve}),
            )?;
            checkpoint(db, id)?;
            fault("before_dispatch_commit");
            dispatched = true;
            Ok(())
        })?;
        if !dispatched {
            continue;
        }
        fault("after_dispatch_commit_before_handler");
        let route = route.unwrap().clone();
        let start = Instant::now();
        let delay = num(&route, "delay_ms", 0);
        let (send, recv) = std::sync::mpsc::sync_channel(1);
        std::thread::spawn(move || {
            fault("after_handler_starts");
            std::thread::sleep(Duration::from_millis(delay as u64));
            let _ =
                send.send(json!({"status":route["status"],"response_body":route["response_body"]}));
        });
        let mut value = recv
            .recv_timeout(Duration::from_millis(timeout.min(time_left) as u64))
            .ok();
        let duration = ms(start);
        if value.is_some() {
            fault("after_handler_before_observation_commit");
        }
        let mut outcome =
            if value.is_none() || delay > timeout || duration >= timeout || duration >= time_left {
                "TOOL_TIMEOUT"
            } else {
                "OK"
            };
        let mut n = value
            .as_ref()
            .and_then(|v| v["response_body"].as_str())
            .map_or(0, |s| s.len()) as i64;
        if outcome == "OK" && (n > reserve || n > 1048576) {
            outcome = "RESPONSE_TOO_LARGE";
        }
        if outcome != "OK" {
            value = None;
            n = 0;
        }
        tx(db, || {
            let x = owner(db, id, lease)?;
            let duration = duration.min(x.max_elapsed_ms - x.elapsed_ms);
            let h = value.as_ref().map(hash).transpose()?;
            db.execute(
                concat!(
"UPDATE steps SET ",
"status='observed',observation_hash=?,observation_json=?,outcome=?,byte_charge=?",
" WHERE run_id=? AND step_no=?",
),
                params![
                    h,
                    value.as_ref().map(Value::to_string),
                    outcome,
                    n,
                    id,
                    index
                ],
            )
            .map_err(sql)?;
            db.execute(
                concat!(
                    "UPDATE runs SET ",
                    "bytes_used=bytes_used-?+?,elapsed_ms=elapsed_ms+?,cursor=cursor+1,status=CASE",
                    " WHEN ? != 'OK' THEN 'failed' ELSE status END WHERE run_id=?",
                ),
                params![reserve, n, duration, outcome, id],
            )
            .map_err(sql)?;
            if outcome != "OK" {
                event(
                    db,
                    id,
                    "policy_decision",
                    Some(index),
                    Some(outcome),
                    json!({"decision":"DENY"}),
                )?;
            }
            event(
                db,
                id,
                "observation",
                Some(index),
                Some(outcome),
                json!({
                    "observation_hash": h, "step_charge": 1,
                    "byte_charge": n, "elapsed_charge_ms": duration
                }),
            )?;
            if let (Some(k), Some(v)) = (&key, &value) {
                db.execute(
                    "INSERT OR REPLACE INTO cache_entries VALUES (?,1,?,?)",
                    params![k, v.to_string(), hash(v)?],
                )
                .map_err(sql)?;
            }
            if outcome != "OK" {
                event(
                    db,
                    id,
                    "run_terminal",
                    Some(index),
                    Some(outcome),
                    json!({"status":"failed"}),
                )?;
            }
            checkpoint(db, id)?;
            fault("inside_observation_transaction_before_commit");
            Ok(())
        })?;
        fault("after_observation_commit");
    }
}
/// Resolve an uncertain dispatched step.
pub fn resolve(
    db: &Connection,
    id: &str,
    lease: &str,
    step: i64,
    decision: &str,
    obs: Option<Value>,
) -> HarnessResult<()> {
    tx(db, || {
        let r = owner(db, id, lease)?;
        let s: Option<(String, i64)> = db
            .query_row(
                "SELECT status,reserved_bytes FROM steps WHERE run_id=? AND step_no=?",
                params![id, step],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()
            .map_err(sql)?;
        let Some((status, reserve)) = s else {
            return Err("INVALID_STATE".into());
        };
        if r.status != "needs_resolution" || status != "unknown" {
            return Err("INVALID_STATE".into());
        }
        if decision == "record-observation" {
            let v = obs.as_ref().ok_or("INVALID_INPUT")?;
            if !v.as_object().is_some_and(|x| x.len() == 2)
                || !v["status"]
                    .as_i64()
                    .is_some_and(|x| (100..=599).contains(&x))
                || !v["response_body"].is_string()
            {
                return Err("INVALID_INPUT".into());
            }
            let n = v["response_body"].as_str().unwrap().len() as i64;
            if n > reserve || n > 1048576 {
                return Err("RESPONSE_TOO_LARGE".into());
            }
            let h = hash(v)?;
            db.execute(
                concat!(
                    "UPDATE steps SET ",
                    "status='observed',observation_hash=?,observation_json=?,",
                    "outcome='OK',byte_charge=?",
                    " WHERE run_id=? AND step_no=?",
                ),
                params![h, v.to_string(), n, id, step],
            )
            .map_err(sql)?;
            db.execute(
                concat!(
                    "UPDATE runs SET ",
                    "bytes_used=bytes_used-?+?,cursor=cursor+1,status=CASE WHEN ",
                    "cancel_requested THEN 'cancelled' ELSE 'running' END WHERE ",
                    "run_id=?",
                ),
                params![reserve, n, id],
            )
            .map_err(sql)?;
            event(
                db,
                id,
                "resolution_recorded",
                Some(step),
                None,
                json!({"decision":decision,"observation_hash":h,"byte_charge":n}),
            )?;
            event(
                db,
                id,
                "observation",
                Some(step),
                Some("OK"),
                json!({"observation_hash":h,"step_charge":1,"byte_charge":n,"elapsed_charge_ms":0}),
            )?;
        } else {
            db.execute(
                concat!(
                    "UPDATE steps SET status='aborted',outcome='CANCELLED' WHERE ",
                    "run_id=? AND step_no=?",
                ),
                params![id, step],
            )
            .map_err(sql)?;
            db.execute(
                "UPDATE runs SET status='cancelled',bytes_used=bytes_used-? WHERE run_id=?",
                params![reserve, id],
            )
            .map_err(sql)?;
            event(
                db,
                id,
                "resolution_recorded",
                Some(step),
                Some("CANCELLED"),
                json!({"decision":"abort"}),
            )?;
        }
        if run(db, id)?.status == "cancelled" {
            event(
                db,
                id,
                "run_terminal",
                Some(step),
                Some("CANCELLED"),
                json!({"status":"cancelled"}),
            )?;
        }
        checkpoint(db, id)
    })
}
