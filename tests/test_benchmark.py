import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark as b


def test_statistics_and_missing_rss(monkeypatch):
    assert b.percentile([1, 2, 3, 4, 5], 0.5) == 3
    assert b.percentile([1, 2, 3, 4, 5], 0.95) == 5
    assert b.throughput(5, 2000) == 2.5  # attempts, including failures
    monkeypatch.setattr(b.sys, "platform", "unavailable")
    assert b.rss(999999) is None


def test_trial_isolation_and_priming(tmp_path, monkeypatch):
    case = {"case_id": "x"}
    labels = {"x": {"case_id": "x"}}
    seen = []

    def fake(args, timeout, env=None):
        db = Path(args[args.index("--db") + 1])
        seen.append((db, db.exists()))
        with b.sqlite3.connect(db) as c:
            for table in (
                "memory_fts",
                "memory_docs",
                "checkpoints",
                "events",
                "steps",
                "leases",
                "runs",
                "cache_entries",
            ):
                c.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} (status TEXT, output TEXT)"
                    if table == "runs"
                    else f"CREATE TABLE IF NOT EXISTS {table} (x INTEGER)"
                )
            c.execute("INSERT INTO cache_entries VALUES (1)")
            c.execute(
                "INSERT INTO runs VALUES (?, ?)",
                ("completed", args[args.index("--output") + 1]),
            )
        return 1, None, []

    monkeypatch.setattr(b, "run_process", fake)
    monkeypatch.setattr(b, "terminal_result", lambda *args: ("completed", None))
    config = {"process_timeout_s": 1, "operations": 1, "concurrency": 1}
    cold = b.trial(
        tmp_path / "cold", "offline_cold", "cmd", [case], labels, [], "fixture", config
    )
    warm = b.trial(
        tmp_path / "warm", "offline_warm", "cmd", [case], labels, [], "fixture", config
    )
    assert seen == [
        (tmp_path / "cold" / "state.db", False),
        (tmp_path / "warm" / "state.db", False),
        (tmp_path / "warm" / "state.db", True),
    ]
    assert (
        cold["cache_priming"] == "not_applicable" and warm["cache_priming"] == "passed"
    )
    assert cold["rss_peak_bytes"] is None and cold["rss_sample_count"] == 0
    with b.sqlite3.connect(tmp_path / "warm" / "state.db") as c:
        assert c.execute("select count(*) from cache_entries").fetchone()[0] == 2


def test_warmup_discarded_and_trial_count(tmp_path, monkeypatch):
    case = {"case_id": "x"}
    for name, content in [
        ("cases", [case]),
        ("evals", [{"case_id": "x"}]),
        ("memory", []),
    ]:
        (tmp_path / name).write_text("".join(json.dumps(row) + "\n" for row in content))
    (tmp_path / "fixtures").write_text("{}")
    (tmp_path / "config").write_text(
        json.dumps(
            {
                "trials": 5,
                "operations": None,
                "concurrency": 1,
                "seed": 1,
                "process_timeout_s": 1,
            }
        )
    )
    calls = []

    def fake_trial(root, suite, command, cases, labels, docs, fixtures, config):
        calls.append(root.name)
        return {
            "valid": True,
            "operations": [
                {"index": 0, "latency_ms": 1, "reason": None, "outcome": "completed"}
            ],
            "failures_by_reason": {},
            "harness_errors": {},
        }

    monkeypatch.setattr(b, "trial", fake_trial)
    monkeypatch.setattr(
        b, "inject", lambda *args: [{"success": True}, {"success": True}]
    )
    monkeypatch.setattr(b, "environment", lambda commands: {})
    monkeypatch.setattr(
        b,
        "run_eval",
        lambda *args: {
            "success": True,
            "parity": {"match": True},
            "quality": {},
            "runtime_policy": {"python": {}, "rust": {}},
        },
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark",
            "--config",
            str(tmp_path / "config"),
            "--cases",
            str(tmp_path / "cases"),
            "--evals",
            str(tmp_path / "evals"),
            "--memory",
            str(tmp_path / "memory"),
            "--fixtures",
            str(tmp_path / "fixtures"),
            "--trials",
            "2",
            "--out",
            str(tmp_path / "out"),
        ],
    )
    assert b.main() == 0
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert len(calls) == 12
    assert all(
        r["warmup_discarded"]
        and len(r["trials"]) == 2
        and [t["index"] for t in r["trials"]] == [0, 1]
        for r in report["reports"]
    )
