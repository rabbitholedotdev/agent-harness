//! Build and validate cache keys.

use crate::canonical::digest;
use serde_json::{json, Value};

/// Derive the versioned cache key for an action.
pub fn key(case: &Value, fixtures: &Value, action: &Value) -> Result<String, &'static str> {
    digest(&json!({
        "schema_version": 1,
        "runtime_id": "rust",
        "workload_case_id": case["case_id"],
        "case_content_hash": digest(case)?,
        "tool_allowlist_hash": digest(fixtures)?,
        "model_or_engine_id": case["engine_id"],
        "decoding_config_hash": digest(&json!({
            "call_timeout_ms": case.get("call_timeout_ms").unwrap_or(&json!(1000)),
            "response_reservation_bytes": case.get("response_reservation_bytes")
                .unwrap_or(&json!(1048576))
        }))?,
        "prompt_template_hash": null,
        "input_observation_hash": digest(action)?
    }))
}
