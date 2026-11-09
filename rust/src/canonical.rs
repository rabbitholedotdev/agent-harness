//! Encode and hash canonical JSON.

use serde_json::Value;
use sha2::{Digest, Sha256};

/// Encode a value as canonical JSON bytes.
pub fn canonical(value: &Value) -> Result<Vec<u8>, &'static str> {
    fn validate(value: &Value) -> Result<(), &'static str> {
        match value {
            Value::Number(n) if !n.is_i64() && !n.is_u64() => Err("INVALID_INPUT"),
            Value::Array(a) => a.iter().try_for_each(validate),
            Value::Object(o) => o.values().try_for_each(validate),
            _ => Ok(()),
        }
    }
    validate(value)?;
    serde_json::to_vec(value).map_err(|_| "INVALID_INPUT")
}

/// Hash the canonical JSON representation.
pub fn digest(value: &Value) -> Result<String, &'static str> {
    Ok(hex::encode(Sha256::digest(canonical(value)?)))
}
