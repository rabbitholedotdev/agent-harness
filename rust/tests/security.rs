use agent_harness::{mock_http, policy};
use std::fs;

#[test]
fn paths_and_symlink_escape() {
    for path in ["../x", "/tmp/x", "a/../b", "a\\b", "https://x", "a//b"] {
        assert_eq!(policy::path_reason(path), "INVALID_PATH");
    }
    let root = tempfile::tempdir().unwrap();
    let outside = tempfile::tempdir().unwrap();
    fs::write(root.path().join("inside"), "ok").unwrap();
    fs::write(outside.path().join("outside"), "no").unwrap();
    assert!(mock_http::safe_path(root.path(), "inside").is_ok());
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(outside.path(), root.path().join("escape")).unwrap();
        assert!(mock_http::safe_path(root.path(), "escape/outside").is_err());
    }
}

#[test]
fn router_has_no_network_api() {
    let source = include_str!("../src/mock_http.rs");
    for forbidden in ["std::net", "TcpStream", "ToSocketAddrs"] {
        assert!(!source.contains(forbidden));
    }
}

#[test]
fn oversized_fixture_rejected_before_run() {
    use std::process::Command;
    let dir = tempfile::tempdir().unwrap();
    let fixture = dir.path().join("fixture.json");
    let mut value: serde_json::Value =
        serde_json::from_str(&fs::read_to_string("fixtures/http.json").unwrap()).unwrap();
    value["routes"][0]["response_body"] = serde_json::json!("x".repeat(1048577));
    fs::write(&fixture, value.to_string()).unwrap();
    let db = dir.path().join("db");
    let out = dir.path().join("out");
    let result = Command::new(env!("CARGO_BIN_EXE_agent-harness"))
        .args([
            "run",
            "--cases",
            "fixtures/workloads.jsonl",
            "--fixtures",
            fixture.to_str().unwrap(),
            "--db",
            db.to_str().unwrap(),
            "--output",
            out.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("INVALID_INPUT"));
    assert!(!db.exists());
}
