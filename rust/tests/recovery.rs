use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    fs,
    io::{BufRead, BufReader},
    path::Path,
    process::{Command, Output, Stdio},
    thread,
    time::{Duration, Instant},
};
fn cli(args: &[&str], env: &[(&str, &str)]) -> Output {
    let mut c = Command::new(env!("CARGO_BIN_EXE_agent-harness"));
    c.args(args);
    for (k, v) in env {
        c.env(k, v);
    }
    c.output().unwrap()
}
fn subset(dir: &Path) -> Vec<String> {
    for (source, target) in [
        ("fixtures/workloads.jsonl", "cases"),
        ("fixtures/evals.jsonl", "evals"),
        ("fixtures/memory.jsonl", "memory"),
    ] {
        let data = fs::read_to_string(source).unwrap();
        let lines: Vec<_> = data
            .lines()
            .filter(|s| {
                serde_json::from_str::<Value>(s).unwrap()["case_id"] == "recovery_injection"
            })
            .collect();
        fs::write(dir.join(target), lines.join("\n")).unwrap();
    }
    vec![
        "run".into(),
        "--cases".into(),
        dir.join("cases").display().to_string(),
        "--evals".into(),
        dir.join("evals").display().to_string(),
        "--memory".into(),
        dir.join("memory").display().to_string(),
        "--fixtures".into(),
        "fixtures/http.json".into(),
        "--db".into(),
        dir.join("db").display().to_string(),
        "--output".into(),
        dir.join("out").display().to_string(),
    ]
}
fn refs(args: &[String]) -> Vec<&str> {
    args.iter().map(String::as_str).collect()
}
fn identity(o: &Output) -> Value {
    serde_json::from_slice(&o.stdout).unwrap()
}
fn resume(dir: &Path, id: &str) -> Output {
    cli(
        &[
            "resume",
            "--db",
            dir.join("db").to_str().unwrap(),
            "--run-id",
            id,
        ],
        &[("AGENT_HARNESS_LEASE_TTL_MS", "5000")],
    )
}
#[test]
fn six_fault_points_and_resolution() {
    for (point, unknown) in [
        ("before_dispatch_commit", false),
        ("after_dispatch_commit_before_handler", true),
        ("after_handler_starts", true),
        ("after_handler_before_observation_commit", true),
        ("inside_observation_transaction_before_commit", true),
        ("after_observation_commit", false),
    ] {
        let dir = tempfile::tempdir().unwrap();
        let args = subset(dir.path());
        let p = cli(
            &refs(&args),
            &[
                ("AGENT_HARNESS_FAULT", point),
                ("AGENT_HARNESS_LEASE_TTL_MS", "50"),
            ],
        );
        assert_eq!(
            p.status.code(),
            Some(86),
            "{point}: {}",
            String::from_utf8_lossy(&p.stderr)
        );
        let id = identity(&p)["run_id"].as_str().unwrap().to_owned();
        let db = Connection::open(dir.path().join("db")).unwrap();
        if point == "before_dispatch_commit" {
            let n: i64 = db
                .query_row("SELECT count(*) FROM steps", [], |r| r.get(0))
                .unwrap();
            let used: i64 = db
                .query_row("SELECT steps_used FROM runs", [], |r| r.get(0))
                .unwrap();
            assert_eq!((n, used), (0, 0));
        }
        thread::sleep(Duration::from_millis(80));
        let p = resume(dir.path(), &id);
        if unknown {
            assert!(
                String::from_utf8_lossy(&p.stderr).contains("UNKNOWN_EXTERNAL_EFFECT"),
                "{point}: {:?}",
                p
            );
            let lease = identity(&p)["lease_id"].as_str().unwrap().to_owned();
            let obs = dir.path().join("obs");
            fs::write(&obs, r#"{"status":201,"response_body":"accepted"}"#).unwrap();
            let p = cli(
                &[
                    "resolve",
                    "--db",
                    dir.path().join("db").to_str().unwrap(),
                    "--run-id",
                    &id,
                    "--lease-id",
                    &lease,
                    "--step",
                    "0",
                    "--decision",
                    "record-observation",
                    "--observation",
                    obs.to_str().unwrap(),
                ],
                &[],
            );
            assert!(
                p.status.success(),
                "{point}: {}",
                String::from_utf8_lossy(&p.stderr)
            );
            let n: i64 = db
                .query_row(
                    "SELECT count(*) FROM events WHERE step_no=0 AND event_type='observation'",
                    [],
                    |r| r.get(0),
                )
                .unwrap();
            assert_eq!(n, 1);
        } else {
            assert!(
                p.status.success(),
                "{point}: {}",
                String::from_utf8_lossy(&p.stderr)
            );
        }
        let (steps, bytes, max_steps, max_bytes): (i64, i64, i64, i64) = db
            .query_row(
                "SELECT steps_used,bytes_used,max_steps,max_bytes FROM runs",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .unwrap();
        assert!(steps <= max_steps && bytes <= max_bytes);
    }
}
#[test]
fn held_stolen_expired_and_abort() {
    let dir = tempfile::tempdir().unwrap();
    let args = subset(dir.path());
    let p = cli(
        &refs(&args),
        &[
            (
                "AGENT_HARNESS_FAULT",
                "after_dispatch_commit_before_handler",
            ),
            ("AGENT_HARNESS_LEASE_TTL_MS", "300"),
        ],
    );
    let id = identity(&p)["run_id"].as_str().unwrap().to_owned();
    let old = identity(&p)["lease_id"].as_str().unwrap().to_owned();
    let held = resume(dir.path(), &id);
    assert!(String::from_utf8_lossy(&held.stderr).contains("RUN_LEASE_HELD"));
    thread::sleep(Duration::from_millis(350));
    let expired = cli(
        &[
            "cancel",
            "--db",
            dir.path().join("db").to_str().unwrap(),
            "--run-id",
            &id,
            "--lease-id",
            &old,
        ],
        &[],
    );
    assert!(String::from_utf8_lossy(&expired.stderr).contains("LEASE_EXPIRED"));
    let p = resume(dir.path(), &id);
    let lease = identity(&p)["lease_id"].as_str().unwrap().to_owned();
    let stale = cli(
        &[
            "cancel",
            "--db",
            dir.path().join("db").to_str().unwrap(),
            "--run-id",
            &id,
            "--lease-id",
            &old,
        ],
        &[],
    );
    assert!(String::from_utf8_lossy(&stale.stderr).contains("RUN_LEASE_HELD"));
    let p = cli(
        &[
            "resolve",
            "--db",
            dir.path().join("db").to_str().unwrap(),
            "--run-id",
            &id,
            "--lease-id",
            &lease,
            "--step",
            "0",
            "--decision",
            "abort",
        ],
        &[],
    );
    assert!(p.status.success(), "{}", String::from_utf8_lossy(&p.stderr));
    let db = Connection::open(dir.path().join("db")).unwrap();
    let status: String = db
        .query_row("SELECT status FROM runs", [], |r| r.get(0))
        .unwrap();
    assert_eq!(status, "cancelled");
    let n: i64 = db
        .query_row(
            "SELECT count(*) FROM events WHERE event_type='lease_stolen'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(n, 1);
}
#[test]
fn cancellation_during_call_stops_next_action() {
    let dir = tempfile::tempdir().unwrap();
    let mut args = subset(dir.path());
    let path = dir.path().join("cases");
    let mut case: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
    case["call_timeout_ms"] = json!(500);
    case["budgets"]["max_elapsed_ms"] = json!(2000);
    fs::write(&path, case.to_string()).unwrap();
    let mut fixture: Value =
        serde_json::from_str(&fs::read_to_string("fixtures/http.json").unwrap()).unwrap();
    fixture["routes"][1]["delay_ms"] = json!(250);
    let f = dir.path().join("fixture");
    fs::write(&f, fixture.to_string()).unwrap();
    let i = args.iter().position(|s| s == "--fixtures").unwrap();
    args[i + 1] = f.display().to_string();
    let mut p = Command::new(env!("CARGO_BIN_EXE_agent-harness"))
        .args(&args)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut line = String::new();
    BufReader::new(p.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let identity: Value = serde_json::from_str(&line).unwrap();
    let db = Connection::open(dir.path().join("db")).unwrap();
    let start = Instant::now();
    loop {
        let n: i64 = db
            .query_row(
                "SELECT count(*) FROM steps WHERE status='dispatched'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        if n > 0 {
            break;
        }
        assert!(start.elapsed() < Duration::from_secs(3));
        thread::sleep(Duration::from_millis(5));
    }
    let c = cli(
        &[
            "cancel",
            "--db",
            dir.path().join("db").to_str().unwrap(),
            "--run-id",
            identity["run_id"].as_str().unwrap(),
            "--lease-id",
            identity["lease_id"].as_str().unwrap(),
        ],
        &[],
    );
    assert!(c.status.success());
    let _ = p.wait().unwrap();
    let (status, cursor): (String, i64) = db
        .query_row("SELECT status,cursor FROM runs", [], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })
        .unwrap();
    assert_eq!((status.as_str(), cursor), ("cancelled", 1));
    let n: i64 = db
        .query_row("SELECT count(*) FROM steps", [], |r| r.get(0))
        .unwrap();
    assert_eq!(n, 1);
}
