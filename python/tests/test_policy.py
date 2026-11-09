import json
from pathlib import Path

import pytest

from agent_harness.canonical import canonical, digest
from agent_harness.policy import path_reason, pre_dispatch

VECTORS = json.loads(
    (Path(__file__).resolve().parents[2] / "tests/contract_cases.json").read_text()
)


def test_shared_vectors():
    for vector in VECTORS["canonical"]:
        assert canonical(vector["input"]).decode() == vector["utf8"]
        assert digest(vector["input"]) == vector["sha256"]
    for vector in VECTORS["paths"]:
        assert path_reason(vector["path"]) == vector["reason"]
    for vector in VECTORS["policy"]:
        assert pre_dispatch(vector["state"]) == (vector["decision"], vector["reason"])


@pytest.mark.parametrize("value", [1.0, float("nan"), {"bad": "\ud800"}, {1: "bad"}])
def test_canonical_rejects_unsupported_values(value):
    with pytest.raises((ValueError, UnicodeError)):
        canonical(value)


def test_utf8_identifier_byte_limit(tmp_path):
    from agent_harness.cli import validate

    record = {
        "schema_version": 1,
        "case_id": "é" * 65,
        "expected_codes": ["OK"],
        "expected_result": "pass",
    }
    with pytest.raises(ValueError, match="INVALID_INPUT"):
        validate([record], "eval")
