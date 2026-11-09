//! Retrieve run-scoped memory with SQLite FTS.

use rusqlite::{params, Connection};

/// Retrieve matching documents within a run and session.
pub fn retrieve(
    db: &Connection,
    run_id: &str,
    session_id: &str,
    query: &str,
    limit: i64,
) -> Result<Vec<String>, &'static str> {
    let result = (|| -> rusqlite::Result<Vec<String>> {
        let mut stmt = db.prepare(concat!(
            "SELECT text FROM memory_fts WHERE memory_fts MATCH ? AND run_id=? ",
            "AND session_id=? ORDER BY rank, CAST(doc_id AS BLOB) LIMIT ?",
        ))?;
        let rows = stmt.query_map(params![query, run_id, session_id, limit], |r| r.get(0))?;
        rows.collect()
    })();
    result.map_err(|e| {
        let message = e.to_string().to_lowercase();
        if [
            "syntax error",
            "unterminated",
            "no such column",
            "malformed match",
            "fts5:",
        ]
        .iter()
        .any(|s| message.contains(s))
        {
            "FTS_QUERY_INVALID"
        } else {
            "FTS_UNAVAILABLE"
        }
    })
}
