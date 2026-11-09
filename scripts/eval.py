#!/usr/bin/env python3
"""Compare the deterministic projections of the two offline CLIs."""

import argparse
import json
import shlex
import subprocess
import tempfile
from pathlib import Path


def read_lines(path):
    return [
        json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()
    ]


def compare(python, rust, cases):
    """Compare projections and summarize policy outcomes."""
    mismatch = next(
        (
            {
                "index": i,
                "python": python[i] if i < len(python) else None,
                "rust": rust[i] if i < len(rust) else None,
            }
            for i in range(max(len(python), len(rust)))
            if i >= len(python) or i >= len(rust) or python[i] != rust[i]
        ),
        None,
    )
    metrics = {}
    for name, rows in [("python", python), ("rust", rust)]:
        results = {
            row["case_id"]: row["policy_result"]
            for row in rows
            if "policy_result" in row
        }
        metrics[name] = {
            case["case_id"]: results.get(case["case_id"], "missing") for case in cases
        }
    quality = (
        {
            name: {
                "pass": sum(v == "pass" for v in values.values()),
                "total": len(values),
            }
            for name, values in metrics.items()
        }
        if mismatch is None
        else "suppressed_due_to_divergence"
    )
    return {
        "parity": {"match": mismatch is None, "first_mismatch": mismatch},
        "runtime_policy": metrics,
        "quality": quality,
    }


def run_eval(cases, fixtures, memory, evals, commands, out):
    """Run both implementations and compare their projections."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    projections = {}
    runs = {}
    for name, command in commands.items():
        output = out / (name + ".jsonl")
        args = shlex.split(command) + [
            "run",
            "--cases",
            str(cases),
            "--fixtures",
            str(fixtures),
            "--memory",
            str(memory),
            "--evals",
            str(evals),
            "--db",
            str(out / (name + ".db")),
            "--output",
            str(output),
        ]
        proc = subprocess.run(args, capture_output=True, text=True)
        normalized = Path(str(output) + ".normalized.jsonl")
        projections[name] = read_lines(normalized) if normalized.exists() else []
        runs[name] = {
            "exit_code": proc.returncode,
            "error": proc.stderr.strip() or None,
        }
    result = compare(projections["python"], projections["rust"], read_lines(cases))
    result["runs"] = runs
    result["success"] = (
        result["parity"]["match"]
        and all(r["exit_code"] == 0 for r in runs.values())
        and all(
            v == "pass"
            for results in result["runtime_policy"].values()
            for v in results.values()
        )
    )
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cases", required=True)
    p.add_argument("--fixtures", required=True)
    p.add_argument("--memory", default="fixtures/memory.jsonl")
    p.add_argument("--evals", default="fixtures/evals.jsonl")
    p.add_argument("--python-command", required=True)
    p.add_argument("--rust-command", required=True)
    p.add_argument("--out", default="benchmark/out/eval")
    a = p.parse_args()
    # A fresh database is necessary even when the report directory is reused.
    with tempfile.TemporaryDirectory() as tmp:
        result = run_eval(
            a.cases,
            a.fixtures,
            a.memory,
            a.evals,
            {"python": a.python_command, "rust": a.rust_command},
            tmp,
        )
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
