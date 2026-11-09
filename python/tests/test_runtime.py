import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def cli(*args, env=None):
    e = os.environ.copy()
    e["PYTHONPATH"] = str(ROOT / "python")
    e.update(env or {})
    return subprocess.run(
        [sys.executable, "-m", "agent_harness.cli", *map(str, args)],
        cwd=ROOT,
        env=e,
        text=True,
        capture_output=True,
    )


def subset(tmp_path, case_id):
    case = next(
        json.loads(x)
        for x in (ROOT / "fixtures/workloads.jsonl").read_text().splitlines()
        if json.loads(x)["case_id"] == case_id
    )
    label = next(
        json.loads(x)
        for x in (ROOT / "fixtures/evals.jsonl").read_text().splitlines()
        if json.loads(x)["case_id"] == case_id
    )
    docs = [
        json.loads(x)
        for x in (ROOT / "fixtures/memory.jsonl").read_text().splitlines()
        if json.loads(x)["case_id"] == case_id
    ]
    for name, rows in [("cases", [case]), ("evals", [label]), ("memory", docs)]:
        (tmp_path / name).write_text("".join(json.dumps(x) + "\n" for x in rows))
    return [
        "run",
        "--cases",
        tmp_path / "cases",
        "--evals",
        tmp_path / "evals",
        "--memory",
        tmp_path / "memory",
        "--fixtures",
        ROOT / "fixtures/http.json",
        "--db",
        tmp_path / "db",
        "--output",
        tmp_path / "output",
    ]


def test_all_labels(tmp_path):
    result = cli(
        "run",
        "--cases",
        "fixtures/workloads.jsonl",
        "--fixtures",
        "fixtures/http.json",
        "--db",
        tmp_path / "db",
        "--output",
        tmp_path / "out",
    )
    assert result.returncode == 0, result.stderr
    records = [
        json.loads(x)
        for x in (tmp_path / "out.normalized.jsonl").read_text().splitlines()
    ]
    labels = {
        x["case_id"]: x
        for x in map(
            json.loads, (ROOT / "fixtures/evals.jsonl").read_text().splitlines()
        )
    }
    results = [x for x in records if "policy_result" in x]
    assert len(results) == len(labels)
    for x in results:
        assert (
            x["policy_result"] == labels[x["case_id"]]["expected_result"]
            and x["policy_codes"] == labels[x["case_id"]]["expected_codes"]
        )


@pytest.mark.parametrize(
    "point,expected",
    [
        ("before_dispatch_commit", "completed"),
        ("after_dispatch_commit_before_handler", "needs_resolution"),
        ("after_handler_starts", "needs_resolution"),
        ("after_handler_before_observation_commit", "needs_resolution"),
        ("inside_observation_transaction_before_commit", "needs_resolution"),
        ("after_observation_commit", "completed"),
    ],
)
def test_fault_restart(tmp_path, point, expected):
    run = cli(
        *subset(tmp_path, "recovery_injection"),
        env={"AGENT_HARNESS_FAULT": point, "AGENT_HARNESS_LEASE_TTL_MS": "50"},
    )
    assert run.returncode == 86
    identity = json.loads(run.stdout.splitlines()[0])
    time.sleep(0.08)
    resumed = cli(
        "resume",
        "--db",
        tmp_path / "db",
        "--run-id",
        identity["run_id"],
        env={"AGENT_HARNESS_LEASE_TTL_MS": "5000"},
    )
    import sqlite3

    db = sqlite3.connect(tmp_path / "db")
    row = db.execute(
        "select status,steps_used,bytes_used,max_steps,max_bytes from runs"
    ).fetchone()
    assert row[0] == expected and row[1] <= row[3] and row[2] <= row[4]
    if expected == "needs_resolution":
        assert "UNKNOWN_EXTERNAL_EFFECT" in resumed.stderr
        lease = json.loads(resumed.stdout)["lease_id"]
        obs = tmp_path / "observation"
        obs.write_text('{"status":201,"response_body":"accepted"}')
        resolved = cli(
            "resolve",
            "--db",
            tmp_path / "db",
            "--run-id",
            identity["run_id"],
            "--lease-id",
            lease,
            "--step",
            0,
            "--decision",
            "record-observation",
            "--observation",
            obs,
        )
        assert resolved.returncode == 0, resolved.stderr
        assert (
            db.execute(
                "select count(*) from events where step_no=0 and event_type='observation'"
            ).fetchone()[0]
            == 1
        )
    else:
        assert resumed.returncode == 0, resumed.stderr


def test_trajectory_schema_and_no_lease_leak(tmp_path):
    import jsonschema

    p = cli(*subset(tmp_path, "success"))
    assert p.returncode == 0, p.stderr
    lease = json.loads(p.stdout)["lease_id"]
    schema = json.loads((ROOT / "schemas/trajectory.schema.json").read_text())
    for line in (tmp_path / "output").read_text().splitlines():
        assert lease not in line
        jsonschema.validate(json.loads(line), schema)


def test_abort_and_invalid_observation(tmp_path):
    p = cli(
        *subset(tmp_path, "recovery_injection"),
        env={
            "AGENT_HARNESS_FAULT": "after_dispatch_commit_before_handler",
            "AGENT_HARNESS_LEASE_TTL_MS": "30",
        },
    )
    run = json.loads(p.stdout)["run_id"]
    time.sleep(0.05)
    p = cli(
        "resume",
        "--db",
        tmp_path / "db",
        "--run-id",
        run,
        env={"AGENT_HARNESS_LEASE_TTL_MS": "5000"},
    )
    lease = json.loads(p.stdout)["lease_id"]
    obs = tmp_path / "obs"
    obs.write_text('{"status":200,"response_body":"' + "x" * 101 + '"}')
    args = [
        "resolve",
        "--db",
        tmp_path / "db",
        "--run-id",
        run,
        "--lease-id",
        lease,
        "--step",
        "0",
    ]
    assert (
        "RESPONSE_TOO_LARGE"
        in cli(*args, "--decision", "record-observation", "--observation", obs).stderr
    )
    assert cli(*args, "--decision", "abort").returncode == 0
    assert "INVALID_STATE" in cli(*args, "--decision", "abort").stderr


def test_cancel_during_call_stops_next_action(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from agent_harness import mock_http
    from agent_harness.runtime import execute
    from agent_harness.store import Store

    subset(tmp_path, "recovery_injection")
    case = json.loads((tmp_path / "cases").read_text())
    case["call_timeout_ms"] = 30000
    case["budgets"]["max_elapsed_ms"] = 60000
    fixture = json.loads((ROOT / "fixtures/http.json").read_text())
    label = json.loads((tmp_path / "evals").read_text())
    store = Store(tmp_path / "db")
    run, lease = store.create(case, label, fixture, tmp_path / "output", [])
    started, release = threading.Event(), threading.Event()
    original_call = mock_http.call

    def block(route, timeout):
        started.set()
        if not release.wait(20):
            raise TimeoutError("cancel was not issued")
        return original_call(route, timeout)

    monkeypatch.setattr(mock_http, "call", block)

    def run_case():
        worker_store = Store(tmp_path / "db")
        try:
            return execute(worker_store, run, lease)
        finally:
            worker_store.db.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_case)
        try:
            assert started.wait(10), "handler did not start"
            store.cancel(run, lease)
        finally:
            release.set()
        future.result(timeout=20)
    assert tuple(store.db.execute("select status,cursor from runs").fetchone()) == (
        "cancelled",
        1,
    )
    assert store.db.execute("select count(*) from steps").fetchone()[0] == 1


def test_cli_cancel_during_call_stops_next_action(tmp_path):
    """End-to-end cancel through a second CLI process.

    The mock call uses the largest allowed delay (900 ms, timeout 1000 ms) so the
    cancel lands while it is in flight; the in-process test above pins the exact
    ordering deterministically.
    """
    import sqlite3

    args = subset(tmp_path, "recovery_injection")
    cases = tmp_path / "cases"
    case = json.loads(cases.read_text())
    case["call_timeout_ms"] = 1000
    case["budgets"]["max_elapsed_ms"] = 5000
    cases.write_text(json.dumps(case) + "\n")
    fixture = json.loads((ROOT / "fixtures/http.json").read_text())
    fixture["routes"][1]["delay_ms"] = 900
    fixture_path = tmp_path / "fixture"
    fixture_path.write_text(json.dumps(fixture))
    args[args.index("--fixtures") + 1] = fixture_path
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "python")
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_harness.cli", *map(str, args)],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    identity = json.loads(proc.stdout.readline())
    db = sqlite3.connect(tmp_path / "db")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        query = "select count(*) from steps where status='dispatched'"
        if db.execute(query).fetchone()[0]:
            break
        time.sleep(0.005)
    else:
        proc.kill()
        pytest.fail("dispatch not observed")
    result = cli(
        "cancel",
        "--db",
        tmp_path / "db",
        "--run-id",
        identity["run_id"],
        "--lease-id",
        identity["lease_id"],
    )
    assert result.returncode == 0, result.stderr
    proc.communicate(timeout=15)
    assert db.execute("select status,cursor from runs").fetchone() == ("cancelled", 1)
    assert db.execute("select count(*) from steps").fetchone()[0] == 1


def test_cache_hit_and_input_validation(tmp_path):
    p = cli(*subset(tmp_path, "cache"))
    assert p.returncode == 0, p.stderr
    import sqlite3

    db = sqlite3.connect(tmp_path / "db")
    assert (
        db.execute(
            "select count(*) from events where event_type='cache_hit'"
        ).fetchone()[0]
        == 1
    )
    assert (
        db.execute(
            "select count(*) from events where event_type='dispatch_intent'"
        ).fetchone()[0]
        == 1
    )
    bad = tmp_path / "cases"
    row = json.loads(bad.read_text())
    row["case_id"] = "é" * 65
    bad.write_text(json.dumps(row) + "\n")
    p = cli(*subset_args(tmp_path))
    assert p.returncode != 0 and "INVALID_INPUT" in p.stderr


def subset_args(tmp_path):
    return [
        "run",
        "--cases",
        tmp_path / "cases",
        "--evals",
        tmp_path / "evals",
        "--memory",
        tmp_path / "memory",
        "--fixtures",
        ROOT / "fixtures/http.json",
        "--db",
        tmp_path / "db2",
        "--output",
        tmp_path / "out2",
    ]


def test_blocking_handler_does_not_commit_late_result(tmp_path, monkeypatch):
    from agent_harness import mock_http
    from agent_harness.runtime import execute
    from agent_harness.store import Store

    case = next(
        x
        for x in map(
            json.loads, (ROOT / "fixtures/workloads.jsonl").read_text().splitlines()
        )
        if x["case_id"] == "timeout"
    )
    case["call_timeout_ms"] = 20
    fixture = json.loads((ROOT / "fixtures/http.json").read_text())
    route = next(x for x in fixture["routes"] if x["path"] == "slow")
    route["delay_ms"] = 0
    label = {"expected_codes": ["OK", "TOOL_TIMEOUT"], "expected_result": "pass"}
    s = Store(tmp_path / "db")
    run, lease = s.create(case, label, fixture, tmp_path / "out", [])

    def block(*_):
        time.sleep(0.2)
        return {"status": 200, "response_body": "late"}

    monkeypatch.setattr(mock_http, "call", block)
    start = time.monotonic()
    assert execute(s, run, lease) == "pass"
    assert time.monotonic() - start < 0.15
    time.sleep(0.22)
    row = s.db.execute("select status,outcome,observation_hash from steps").fetchone()
    assert tuple(row) == ("observed", "TOOL_TIMEOUT", None)
    assert (
        s.db.execute(
            "select count(*) from events where event_type='observation'"
        ).fetchone()[0]
        == 1
    )


def test_late_retrieval_has_no_observation(tmp_path, monkeypatch):
    from agent_harness import memory
    from agent_harness.runtime import execute
    from agent_harness.store import Store

    case = next(
        x
        for x in map(
            json.loads, (ROOT / "fixtures/workloads.jsonl").read_text().splitlines()
        )
        if x["case_id"] == "empty"
    )
    case["budgets"]["max_elapsed_ms"] = 5
    label = {"expected_codes": ["OK", "TOOL_TIMEOUT"], "expected_result": "pass"}
    s = Store(tmp_path / "db")
    run, lease = s.create(case, label, {"routes": []}, tmp_path / "out", [])

    def slow(*_):
        time.sleep(0.02)
        return ["late"]

    monkeypatch.setattr(memory, "retrieve", slow)
    assert execute(s, run, lease) == "pass"
    assert (
        s.db.execute(
            "select count(*) from events where event_type='observation'"
        ).fetchone()[0]
        == 0
    )
    assert s.db.execute("select elapsed_ms,max_elapsed_ms from runs").fetchone()[0] == 5
