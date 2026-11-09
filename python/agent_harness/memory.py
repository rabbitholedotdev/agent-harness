"""Run and session-scoped FTS lookup."""

import sqlite3


def retrieve(db, run_id, session_id, query, limit):
    """Retrieve matching documents within a run and session."""
    try:
        return [
            r["text"]
            for r in db.execute(
                "SELECT text FROM memory_fts WHERE memory_fts MATCH ? AND run_id=? "
                "AND session_id=? ORDER BY rank, CAST(doc_id AS BLOB) LIMIT ?",
                (query, run_id, session_id, limit),
            )
        ]
    except sqlite3.OperationalError as exc:
        message = str(exc).lower()
        if any(
            s in message
            for s in (
                "syntax error",
                "unterminated",
                "no such column",
                "malformed match",
                "fts5:",
            )
        ):
            raise ValueError("FTS_QUERY_INVALID") from exc
        raise ValueError("FTS_UNAVAILABLE") from exc
