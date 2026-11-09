use agent_harness::{canonical, policy};
use serde_json::Value;

#[test]
fn shared_vectors() {
    let vectors: Value =
        serde_json::from_str(include_str!("../../tests/contract_cases.json")).unwrap();
    for v in vectors["canonical"].as_array().unwrap() {
        assert_eq!(
            canonical::canonical(&v["input"]).unwrap(),
            v["utf8"].as_str().unwrap().as_bytes()
        );
        assert_eq!(
            canonical::digest(&v["input"]).unwrap(),
            v["sha256"].as_str().unwrap()
        );
    }
    for pair in vectors["cache_pairs"].as_array().unwrap() {
        assert_ne!(
            canonical::digest(&pair[0]).unwrap(),
            canonical::digest(&pair[1]).unwrap()
        );
    }
    for v in vectors["paths"].as_array().unwrap() {
        assert_eq!(
            policy::path_reason(v["path"].as_str().unwrap()),
            v["reason"].as_str().unwrap()
        );
    }
    for v in vectors["policy"].as_array().unwrap() {
        assert_eq!(
            policy::pre_dispatch(&v["state"]),
            (
                v["decision"].as_str().unwrap(),
                v["reason"].as_str().unwrap()
            )
        );
    }
}

#[test]
fn canonical_rejects_floats() {
    assert!(canonical::canonical(&serde_json::json!({"n": 1.5})).is_err());
}

#[test]
fn fixture_labels_and_cache_namespace() {
    use std::{fs, process::Command};
    let dir = tempfile::tempdir().unwrap();
    let output = dir.path().join("out");
    let db = dir.path().join("db");
    let result = Command::new(env!("CARGO_BIN_EXE_agent-harness"))
        .args([
            "run",
            "--cases",
            "fixtures/workloads.jsonl",
            "--fixtures",
            "fixtures/http.json",
            "--db",
            db.to_str().unwrap(),
            "--output",
            output.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let labels: Vec<Value> = fs::read_to_string("fixtures/evals.jsonl")
        .unwrap()
        .lines()
        .map(|s| serde_json::from_str(s).unwrap())
        .collect();
    let lines = fs::read_to_string(format!("{}.normalized.jsonl", output.display())).unwrap();
    let rows: Vec<Value> = lines
        .lines()
        .map(|s| serde_json::from_str::<Value>(s).unwrap())
        .filter(|v| v.get("policy_result").is_some())
        .collect();
    assert_eq!(rows.len(), labels.len());
    for row in rows {
        let label = labels
            .iter()
            .find(|l| l["case_id"] == row["case_id"])
            .unwrap();
        assert_eq!(row["policy_result"], label["expected_result"]);
        assert_eq!(row["policy_codes"], label["expected_codes"]);
    }
    let case: Value = serde_json::from_str(
        fs::read_to_string("fixtures/workloads.jsonl")
            .unwrap()
            .lines()
            .next()
            .unwrap(),
    )
    .unwrap();
    let fixture: Value =
        serde_json::from_str(&fs::read_to_string("fixtures/http.json").unwrap()).unwrap();
    let action = &case["actions"][0];
    let key = agent_harness::cache::key(&case, &fixture, action).unwrap();
    let mut changed = case.clone();
    changed["case_id"] = serde_json::json!("different");
    assert_ne!(
        key,
        agent_harness::cache::key(&changed, &fixture, action).unwrap()
    );
}
