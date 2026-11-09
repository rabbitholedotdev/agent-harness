#!/usr/bin/env python3
"""Local offline fixed-count benchmark; process startup is included in latency."""

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import platform
import random
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from eval import read_lines, run_eval

ROOT = Path(__file__).resolve().parents[1]


def percentile(values, q):
    """Select a percentile from measured values."""
    return sorted(values)[math.ceil(q * len(values)) - 1] if values else None


def throughput(count, wall_ms):
    return count * 1000 / wall_ms if wall_ms > 0 else None


def rss(pid):
    """Read process resident memory when available."""
    try:
        if sys.platform.startswith("linux"):
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
        elif sys.platform == "darwin":
            p = subprocess.run(
                ["ps", "-o", "rss=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=1,
            )
            if p.returncode == 0 and p.stdout.strip():
                return int(p.stdout.strip()) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def run_process(args, timeout, env=None):
    start = time.monotonic()
    samples = []
    try:
        p = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env
        )
        stop = threading.Event()

        def sample():
            while p.poll() is None:
                value = rss(p.pid)
                if value is not None:
                    samples.append(value)
                stop.wait(0.05)
            value = rss(p.pid)
            if value is not None:
                samples.append(value)

        thread = threading.Thread(target=sample)
        thread.start()
        try:
            _, err = p.communicate(timeout=timeout)
            reason = None if p.returncode == 0 else "PROCESS_FAILED"
        except subprocess.TimeoutExpired:
            p.kill()
            _, err = p.communicate()
            reason = "PROCESS_TIMEOUT"
        latency = (time.monotonic() - start) * 1000
        stop.set()
        thread.join()
        return latency, reason, samples
    except OSError:
        return (time.monotonic() - start) * 1000, "PROCESS_START_FAILED", samples


def write_subset(directory, case, labels, docs):
    directory.mkdir(parents=True, exist_ok=True)
    for name, rows in [
        ("cases", [case]),
        ("evals", [labels[case["case_id"]]]),
        ("memory", [d for d in docs if d["case_id"] == case["case_id"]]),
    ]:
        (directory / name).write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
        )


def args_for(command, directory, db, fixtures, output):
    return shlex.split(command) + [
        "run",
        "--cases",
        str(directory / "cases"),
        "--evals",
        str(directory / "evals"),
        "--memory",
        str(directory / "memory"),
        "--fixtures",
        str(fixtures),
        "--db",
        str(db),
        "--output",
        str(output),
    ]


def reset_state(db):
    with sqlite3.connect(db) as conn:
        for table in (
            "memory_fts",
            "memory_docs",
            "checkpoints",
            "events",
            "steps",
            "leases",
            "runs",
        ):
            conn.execute("DELETE FROM " + table)


def terminal_result(db, output):
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT run_id,status FROM runs WHERE output=?", (str(output),)
        ).fetchone()
        if not row:
            return None, None
        event = conn.execute(
            "SELECT reason_code FROM events WHERE run_id=? AND "
            "event_type='run_terminal' ORDER BY seq DESC LIMIT 1",
            (row[0],),
        ).fetchone()
        return row[1], event[0] if event else None


def trial(root, suite, command, cases, labels, docs, fixtures, config):
    """Run a fixed-count benchmark suite."""
    root.mkdir(parents=True)
    db = root / "state.db"
    inputs = root / "inputs"
    for case in cases:
        write_subset(inputs / case["case_id"], case, labels, docs)
    priming = "not_applicable"
    if suite == "offline_warm":
        priming = "passed"
        for i, case in enumerate(cases):
            _, reason, _ = run_process(
                args_for(
                    command, inputs / case["case_id"], db, fixtures, root / f"prime-{i}"
                ),
                config["process_timeout_s"],
            )
            if reason:
                priming = "failed"
                break
        if priming == "failed":
            return {"valid": False, "cache_priming": priming, "operations": []}
        reset_state(db)

    def operation(i):
        case = cases[i % len(cases)]
        latency, reason, samples = run_process(
            args_for(command, inputs / case["case_id"], db, fixtures, root / f"op-{i}"),
            config["process_timeout_s"],
        )
        terminal, terminal_reason = (
            (None, None) if reason else terminal_result(db, root / f"op-{i}")
        )
        if not reason and terminal not in ("completed", "failed", "cancelled"):
            reason = "NONTERMINAL"
        return {
            "index": i,
            "case_id": case["case_id"],
            "latency_ms": latency,
            "outcome": terminal or "failed",
            "reason": reason or terminal_reason,
            "harness_error": reason,
        }, samples

    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=config["concurrency"]
    ) as pool:
        results = list(pool.map(operation, range(config["operations"])))
    wall = (time.monotonic() - start) * 1000
    rows = [x[0] for x in results]
    samples = [v for _, s in results for v in s]
    return {
        "valid": True,
        "cache_priming": priming,
        "operations": rows,
        "wall_ms": wall,
        "p50_ms": percentile([r["latency_ms"] for r in rows], 0.5),
        "p95_ms": percentile([r["latency_ms"] for r in rows], 0.95),
        "throughput_ops_s": throughput(len(rows), wall),
        "rss_peak_bytes": max(samples) if samples else None,
        "rss_sample_count": len(samples),
        "failures_by_reason": dict(
            Counter(
                (r["reason"] or "UNKNOWN") for r in rows if r["outcome"] != "completed"
            )
        ),
        "harness_errors": dict(
            Counter(r["harness_error"] for r in rows if r["harness_error"])
        ),
    }


def inject(root, suite, command, cases, labels, docs, fixtures, config):
    """Exercise the configured fault and recovery scenario."""
    case = next(c for c in cases if c["case_id"] == config["injection_case"])
    result = []
    for point in (
        "after_dispatch_commit_before_handler",
        "after_handler_before_observation_commit",
    ):
        d = root / point
        d.mkdir(parents=True)
        inp = d / "input"
        write_subset(inp, case, labels, docs)
        db = d / "state.db"
        marker = d / "barrier"
        env = os.environ.copy()
        env.update(
            AGENT_HARNESS_BARRIER=point,
            AGENT_HARNESS_BARRIER_FILE=str(marker),
            AGENT_HARNESS_LEASE_TTL_MS=str(config["lease_ttl_ms"]),
        )
        reason = None
        p = None
        try:
            if suite == "offline_warm":
                _, failure, _ = run_process(
                    args_for(command, inp, db, fixtures, d / "prime"),
                    config["process_timeout_s"],
                )
                if failure:
                    raise RuntimeError("PRIMING_FAILED")
                reset_state(db)
            p = subprocess.Popen(
                args_for(command, inp, db, fixtures, d / "output"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            identity = json.loads(p.stdout.readline())
            deadline = time.monotonic() + config["process_timeout_s"]
            while (
                not marker.exists() and p.poll() is None and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            if not marker.exists():
                raise RuntimeError("BARRIER_NOT_REACHED")
            if point == "after_dispatch_commit_before_handler":
                cancelled = subprocess.run(
                    shlex.split(command)
                    + [
                        "cancel",
                        "--db",
                        str(db),
                        "--run-id",
                        identity["run_id"],
                        "--lease-id",
                        identity["lease_id"],
                    ],
                    capture_output=True,
                    text=True,
                )
                if cancelled.returncode:
                    raise RuntimeError("CANCEL_FAILED")
            p.kill()
            p.communicate()
            p = None
            with sqlite3.connect(db) as conn:
                expiry = conn.execute("select lease_expires_at from runs").fetchone()[0]
            time.sleep(max(0, expiry / 1000 - time.time()) + 0.1)
            resume_env = os.environ.copy()
            resume_env["AGENT_HARNESS_LEASE_TTL_MS"] = "30000"
            resumed = subprocess.run(
                shlex.split(command)
                + ["resume", "--db", str(db), "--run-id", identity["run_id"]],
                capture_output=True,
                text=True,
                env=resume_env,
            )
            if "UNKNOWN_EXTERNAL_EFFECT" not in resumed.stderr:
                raise RuntimeError("RESUME_FAILED")
            lease = json.loads(resumed.stdout.splitlines()[0])["lease_id"]
            action = case["actions"][0]
            fixture = json.loads(Path(fixtures).read_text())
            route = next(
                r
                for r in fixture["routes"]
                if all(r[k] == action[k] for k in ("method", "path", "body"))
            )
            obs = d / "observation"
            obs.write_text(
                json.dumps(
                    {"status": route["status"], "response_body": route["response_body"]}
                )
            )
            resolved = subprocess.run(
                shlex.split(command)
                + [
                    "resolve",
                    "--db",
                    str(db),
                    "--run-id",
                    identity["run_id"],
                    "--lease-id",
                    lease,
                    "--step",
                    "0",
                    "--decision",
                    "record-observation",
                    "--observation",
                    str(obs),
                ],
                capture_output=True,
                text=True,
                env=resume_env,
            )
            if resolved.returncode:
                raise RuntimeError("RESOLUTION_FAILED")
            with sqlite3.connect(db) as conn:
                count = conn.execute(
                    "select count(*) from events where step_no=0 and event_type='observation'"
                ).fetchone()[0]
                status, cursor = conn.execute(
                    "select status,cursor from runs"
                ).fetchone()
                steps = conn.execute("select count(*) from steps").fetchone()[0]
            if count != 1:
                raise RuntimeError("OBSERVATION_COUNT")
            if point == "after_dispatch_commit_before_handler" and (
                status != "cancelled" or cursor != 1 or steps != 1
            ):
                raise RuntimeError("CANCEL_CONTINUED")
        except (
            OSError,
            ValueError,
            RuntimeError,
            sqlite3.Error,
            StopIteration,
            IndexError,
        ) as exc:
            reason = str(exc) if isinstance(exc, RuntimeError) else "INJECTION_ERROR"
        finally:
            if p is not None:
                p.kill()
                p.communicate()
        result.append({"scenario": point, "success": reason is None, "reason": reason})
    return result


def version(args):
    try:
        return (
            subprocess.run(
                args, capture_output=True, text=True, timeout=10
            ).stdout.strip()
            or None
        )
    except (OSError, subprocess.SubprocessError):
        return None


def environment(commands):
    memory = None
    cpu = platform.processor() or None
    try:
        memory = int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (OSError, ValueError, AttributeError):
        v = version(["sysctl", "-n", "hw.memsize"])
        memory = int(v) if v and v.isdigit() else None
    if not cpu and sys.platform == "darwin":
        cpu = version(["sysctl", "-n", "machdep.cpu.brand_string"])
    return {
        "os": platform.platform(),
        "arch": platform.machine(),
        "cpu": cpu,
        "memory_bytes": memory,
        "python": sys.version,
        "rustc": version(["rustc", "--version"]),
        "cargo": version(["cargo", "--version"]),
        "commands": commands,
        "lock_hashes": {
            p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
            for p in ("uv.lock", "Cargo.lock")
        },
        "rss_collector": "linux_proc_status_vmrss"
        if sys.platform.startswith("linux")
        else ("macos_ps_rss_poll" if sys.platform == "darwin" else "unavailable"),
        "rss_peak_is_lower_bound": True,
        "latency_includes_process_startup": True,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="benchmark/config.json")
    p.add_argument("--cases", default="fixtures/workloads.jsonl")
    p.add_argument("--fixtures", default="fixtures/http.json")
    p.add_argument("--memory", default="fixtures/memory.jsonl")
    p.add_argument("--evals", default="fixtures/evals.jsonl")
    p.add_argument("--trials", type=int)
    p.add_argument("--operations", type=int)
    p.add_argument("--concurrency", type=int)
    p.add_argument(
        "--python-command",
        default=f"env PYTHONPATH=python {sys.executable} -m agent_harness.cli",
    )
    p.add_argument("--rust-command", default="target/release/agent-harness")
    p.add_argument("--out", default="benchmark/out/benchmark")
    a = p.parse_args()
    config = json.loads(Path(a.config).read_text())
    cases = read_lines(a.cases)
    labels = {x["case_id"]: x for x in read_lines(a.evals)}
    docs = read_lines(a.memory)
    config["trials"] = a.trials if a.trials is not None else config["trials"]
    config["operations"] = (
        a.operations
        if a.operations is not None
        else (config["operations"] or len(cases))
    )
    config["concurrency"] = (
        a.concurrency if a.concurrency is not None else config["concurrency"]
    )
    if (
        not cases
        or config["trials"] < 1
        or config["operations"] < 1
        or not 1 <= config["concurrency"] <= 4
    ):
        p.error("invalid trials, operations, concurrency, or empty cases")
    commands = {"python": a.python_command, "rust": a.rust_command}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    env = environment(commands)
    hashes = {
        str(f): hashlib.sha256(Path(f).read_bytes()).hexdigest()
        for f in (a.cases, a.fixtures, a.memory, a.evals, a.config)
    }
    config["token_limit"] = None
    config["percentile_method"] = "nearest-rank"
    config["limits"] = "per workload"
    config["latency_scope"] = (
        "single case per CLI process, admission through exit; process startup included"
    )
    reports = []
    rng = random.Random(config["seed"])
    order = ["python", "rust"]
    rng.shuffle(order)
    with tempfile.TemporaryDirectory(prefix="harness-benchmark-") as tmp:
        root = Path(tmp)
        evaluation = run_eval(
            a.cases, a.fixtures, a.memory, a.evals, commands, root / "evaluation"
        )
        for suite in ("offline_cold", "offline_warm"):
            grouped = {name: [] for name in commands}
            warmups = {}
            for index in range(-1, config["trials"]):
                current = order if index % 2 == 0 else list(reversed(order))
                for name in current:
                    t = trial(
                        root / f"{suite}-{name}-{index}",
                        suite,
                        commands[name],
                        cases,
                        labels,
                        docs,
                        a.fixtures,
                        config,
                    )
                    t["index"] = index
                    t["runtime_order"] = current
                    if index == -1:
                        warmups[name] = t
                    else:
                        grouped[name].append(t)
            for name in commands:
                measured = grouped[name]
                rows = [r for t in measured for r in t["operations"]]
                injections = inject(
                    root / f"injection-{suite}-{name}",
                    suite,
                    commands[name],
                    cases,
                    labels,
                    docs,
                    a.fixtures,
                    config,
                )
                report = {
                    "schema_version": 1,
                    "suite": suite,
                    "runtime": name,
                    "environment": env,
                    "config": config,
                    "fixture_hashes": hashes,
                    "warmup_discarded": True,
                    "warmup_valid": warmups[name]["valid"],
                    "trials": measured,
                    "aggregate": {
                        "p50_ms": percentile([r["latency_ms"] for r in rows], 0.5),
                        "p95_ms": percentile([r["latency_ms"] for r in rows], 0.95),
                        "attempts": len(rows),
                        "throughput_ops_s": throughput(
                            len(rows), sum(t.get("wall_ms", 0) for t in measured)
                        ),
                        "failures_by_reason": dict(
                            Counter(
                                (r["reason"] or "UNKNOWN")
                                for r in rows
                                if r["outcome"] != "completed"
                            )
                        ),
                    },
                    "injections": {
                        "success": sum(x["success"] for x in injections),
                        "attempts": len(injections),
                        "scenarios": injections,
                    },
                    "parity": evaluation["parity"],
                    "quality": evaluation["quality"],
                    "runtime_policy": evaluation["runtime_policy"][name],
                }
                reports.append(report)
    (out / "report.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "scope": "local/offline, machine-specific",
                "reports": reports,
            },
            indent=2,
        )
        + "\n"
    )
    with (out / "operations.jsonl").open("w") as f:
        for r in reports:
            for t in r["trials"]:
                for row in t["operations"]:
                    f.write(
                        json.dumps(
                            {
                                "suite": r["suite"],
                                "runtime": r["runtime"],
                                "trial": t["index"],
                                **row,
                            }
                        )
                        + "\n"
                    )
    ok = evaluation["success"] and all(
        r["warmup_valid"]
        and all(t["valid"] and not t["harness_errors"] for t in r["trials"])
        and r["injections"]["success"] == r["injections"]["attempts"]
        for r in reports
    )
    print(json.dumps({"report": str(out / "report.json"), "success": ok}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
