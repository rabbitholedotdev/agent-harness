import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from eval import compare


def test_parity_and_divergence():
    cases = [{"case_id": "x"}]
    row = {"case_id": "x", "policy_result": "pass", "policy_codes": ["OK"]}
    match = compare([row], [row], cases)
    assert match["parity"]["match"] and match["quality"]["python"]["pass"] == 1
    mismatch = compare([row], [{**row, "policy_codes": ["DENY"]}], cases)
    assert mismatch["parity"]["first_mismatch"]["index"] == 0
    assert mismatch["quality"] == "suppressed_due_to_divergence"
    assert mismatch["runtime_policy"]["rust"]["x"] == "pass"
