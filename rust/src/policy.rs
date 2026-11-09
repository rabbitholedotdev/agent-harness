//! Apply deterministic pre-dispatch policies.

use serde_json::Value;

/// Classify whether a request path is allowed.
pub fn path_reason(path: &str) -> &'static str {
    if path.is_empty()
        || path.starts_with('/')
        || path.contains(['\\', '\0', ':'])
        || path
            .split('/')
            .any(|p| p.is_empty() || p == "." || p == "..")
    {
        "INVALID_PATH"
    } else {
        "OK"
    }
}

/// Decide whether an action may be dispatched.
pub fn pre_dispatch(state: &Value) -> (&'static str, &'static str) {
    let path = state["path"].as_str().unwrap_or("");
    let reason = if path_reason(path) != "OK" {
        "INVALID_PATH"
    } else if state["allowlisted"].as_bool() != Some(true) {
        "NOT_ALLOWLISTED"
    } else if state["fixture_found"].as_bool() == Some(false) {
        "FIXTURE_NOT_FOUND"
    } else if state["steps_remaining"].as_i64().unwrap_or(0) < 1 {
        "STEP_BUDGET_EXCEEDED"
    } else if state["bytes_remaining"].as_i64().unwrap_or(0)
        < state["reservation"].as_i64().unwrap_or(0)
    {
        "BYTE_BUDGET_EXCEEDED"
    } else if state["elapsed_remaining_ms"].as_i64().unwrap_or(0)
        < state["timeout_ms"].as_i64().unwrap_or(0)
    {
        "TIME_BUDGET_EXCEEDED"
    } else {
        "OK"
    };
    (if reason == "OK" { "ALLOW" } else { "DENY" }, reason)
}
