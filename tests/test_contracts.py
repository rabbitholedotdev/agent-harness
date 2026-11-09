import hashlib
import json
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[1]


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_schemas_and_fixture_coverage():
    for name, filename in [
        ("workload", "workloads.jsonl"),
        ("eval", "evals.jsonl"),
        ("memory", "memory.jsonl"),
    ]:
        schema = json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text())
        jsonschema.Draft202012Validator.check_schema(schema)
        for row in records(ROOT / "fixtures" / filename):
            jsonschema.validate(row, schema)
    fixture = json.loads((ROOT / "fixtures/http.json").read_text())
    jsonschema.validate(
        fixture, json.loads((ROOT / "schemas/fixture.schema.json").read_text())
    )
    routes = [(r["method"], r["path"], r["body"]) for r in fixture["routes"]]
    assert len(routes) == len(set(routes))
    cases = records(ROOT / "fixtures/workloads.jsonl")
    labels = records(ROOT / "fixtures/evals.jsonl")
    ids = [row["case_id"] for row in cases]
    label_ids = [row["case_id"] for row in labels]
    assert len(ids) == len(set(ids))
    assert len(label_ids) == len(set(label_ids))
    assert set(ids) == set(label_ids)
    docs = records(ROOT / "fixtures/memory.jsonl")
    assert len({d["doc_id"] for d in docs}) == len(docs)
    sessions = {row["case_id"]: row["session_id"] for row in cases}
    assert all(sessions[d["case_id"]] == d["session_id"] for d in docs)


def test_canonical_vectors():
    vectors = json.loads((ROOT / "tests/contract_cases.json").read_text())
    for vector in vectors["canonical"]:
        encoded = canonical(vector["input"])
        assert encoded.decode() == vector["utf8"]
        assert hashlib.sha256(encoded).hexdigest() == vector["sha256"]
    for left, right in vectors["cache_pairs"]:
        assert (
            hashlib.sha256(canonical(left)).digest()
            != hashlib.sha256(canonical(right)).digest()
        )


def path_reason(path):
    if not path or path.startswith("/") or "\\" in path or "\0" in path or ":" in path:
        return "INVALID_PATH"
    if any(part in ("", ".", "..") for part in path.split("/")):
        return "INVALID_PATH"
    return "OK"


def decision(state):
    reason = path_reason(state["path"])
    if reason == "OK" and not state["allowlisted"]:
        reason = "NOT_ALLOWLISTED"
    if reason == "OK" and not state.get("fixture_found", True):
        reason = "FIXTURE_NOT_FOUND"
    if reason == "OK" and state["steps_remaining"] < 1:
        reason = "STEP_BUDGET_EXCEEDED"
    if reason == "OK" and state["bytes_remaining"] < state["reservation"]:
        reason = "BYTE_BUDGET_EXCEEDED"
    if reason == "OK" and state["elapsed_remaining_ms"] < state["timeout_ms"]:
        reason = "TIME_BUDGET_EXCEEDED"
    return ("ALLOW" if reason == "OK" else "DENY", reason)


def test_path_and_policy_vectors():
    vectors = json.loads((ROOT / "tests/contract_cases.json").read_text())
    for vector in vectors["paths"]:
        assert path_reason(vector["path"]) == vector["reason"]
    for vector in vectors["policy"]:
        assert decision(vector["state"]) == (vector["decision"], vector["reason"])
