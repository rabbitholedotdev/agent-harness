//! Resolve fixture-backed HTTP requests.

use serde_json::Value;
use std::path::{Path, PathBuf};

/// Resolve a fixture path inside its root.
pub fn safe_path(root: &Path, path: &str) -> Result<PathBuf, &'static str> {
    if crate::policy::path_reason(path) != "OK" {
        return Err("INVALID_PATH");
    }
    let root = root.canonicalize().map_err(|_| "INVALID_PATH")?;
    let target = root.join(path).canonicalize().map_err(|_| "INVALID_PATH")?;
    if !target.starts_with(root) {
        return Err("INVALID_PATH");
    }
    Ok(target)
}

/// Find the fixture route matching an action.
pub fn lookup<'a>(routes: &'a [Value], action: &Value) -> Option<&'a Value> {
    routes.iter().find(|r| {
        ["method", "path", "body"]
            .iter()
            .all(|k| r[*k] == action[*k])
    })
}
