"""Versioned content-addressed, non-authoritative observation cache."""

import json
from .canonical import digest


def key(case, fixtures, action):
    """Derive the versioned cache key for an action."""
    return digest(
        {
            "schema_version": 1,
            "runtime_id": "python",
            "workload_case_id": case["case_id"],
            "case_content_hash": digest(case),
            "tool_allowlist_hash": digest(fixtures),
            "model_or_engine_id": case["engine_id"],
            "decoding_config_hash": digest(
                {
                    "call_timeout_ms": case.get("call_timeout_ms", 1000),
                    "response_reservation_bytes": case.get(
                        "response_reservation_bytes", 1048576
                    ),
                }
            ),
            "prompt_template_hash": None,
            "input_observation_hash": digest(action),
        }
    )


def get(db, cache_key):
    """Read and validate a cached observation."""
    row = db.execute(
        "SELECT * FROM cache_entries WHERE cache_key=?", (cache_key,)
    ).fetchone()
    if not row:
        return None, None
    if row["schema_version"] != 1:
        return None, "CACHE_VERSION_MISMATCH"
    try:
        value = json.loads(row["value_json"])
        if (
            not isinstance(value, dict)
            or set(value) != {"status", "response_body"}
            or type(value["status"]) is not int
            or not 100 <= value["status"] <= 599
            or not isinstance(value["response_body"], str)
            or digest(value) != row["value_hash"]
        ):
            raise ValueError()
        return value, None
    except (ValueError, TypeError, KeyError):
        return None, "CACHE_CORRUPT"
