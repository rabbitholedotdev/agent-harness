"""Offline harness command line."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
import jsonschema
from .store import Store
from .runtime import execute, resolve

ROOT = Path(__file__).resolve().parents[2]


def pairs(items):
    """Reject duplicate keys while parsing JSON."""
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("INVALID_INPUT")
        result[key] = value
    return result


def read_json(path):
    return json.loads(
        Path(path).read_text(encoding="utf-8"),
        object_pairs_hook=pairs,
        parse_float=lambda _: (_ for _ in ()).throw(ValueError("INVALID_INPUT")),
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("INVALID_INPUT")),
    )


def lines(path):
    """Read JSON records from a JSONL file."""
    return [
        json.loads(
            line,
            object_pairs_hook=pairs,
            parse_float=lambda _: (_ for _ in ()).throw(ValueError("INVALID_INPUT")),
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("INVALID_INPUT")),
        )
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def validate(records, name):
    schema = read_json(ROOT / "schemas" / f"{name}.schema.json")
    validator = jsonschema.Draft202012Validator(schema)
    for record in records:
        if record.get("schema_version") != 1:
            raise ValueError("UNKNOWN_VERSION")
        if not validator.is_valid(record):
            raise ValueError("INVALID_INPUT")
        for key in ("case_id", "session_id", "doc_id"):
            if key in record and len(record[key].encode("utf-8")) > 128:
                raise ValueError("INVALID_INPUT")


def inputs(args):
    """Load and validate all run inputs."""
    cases = lines(args.cases)
    labels = lines(args.evals)
    docs = lines(args.memory)
    fixture = read_json(args.fixtures)
    validate(cases, "workload")
    validate(labels, "eval")
    validate(docs, "memory")
    validate([fixture], "fixture")
    if not cases or len(cases) > 1000:
        raise ValueError("INVALID_INPUT")

    def unique(items):
        if len(items) != len(set(items)):
            raise ValueError("DUPLICATE_ID")

    unique([x["case_id"] for x in cases])
    unique([x["case_id"] for x in labels])
    unique([x["doc_id"] for x in docs])
    unique([(r["method"], r["path"], r["body"]) for r in fixture["routes"]])
    from .policy import path_reason

    if any(
        path_reason(r["path"]) != "OK" or len(r["response_body"].encode()) > 1048576
        for r in fixture["routes"]
    ):
        raise ValueError("INVALID_INPUT")
    case_map = {x["case_id"]: x for x in cases}
    label_map = {x["case_id"]: x for x in labels}
    if set(case_map) != set(label_map):
        raise ValueError("INVALID_INPUT")
    if any(
        d["case_id"] not in case_map
        or d["session_id"] != case_map[d["case_id"]]["session_id"]
        for d in docs
    ):
        raise ValueError("INVALID_INPUT")
    return cases, label_map, docs, fixture


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    for flag in ("cases", "db", "fixtures", "output"):
        p.add_argument("--" + flag, required=True)
    p.add_argument("--memory", default="fixtures/memory.jsonl")
    p.add_argument("--evals", default="fixtures/evals.jsonl")
    for cmd in ("cancel", "resume", "resolve"):
        p = sub.add_parser(cmd)
        p.add_argument("--db", required=True)
        p.add_argument("--run-id", required=True)
        if cmd != "resume":
            p.add_argument("--lease-id", required=True)
        if cmd == "resolve":
            p.add_argument("--step", type=int, required=True)
            p.add_argument(
                "--decision", choices=["record-observation", "abort"], required=True
            )
            p.add_argument("--observation")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            cases, labels, docs, fixture = inputs(args)
            protected = {
                Path(p).resolve()
                for p in (args.db, args.cases, args.evals, args.memory, args.fixtures)
            }
            outputs = {
                Path(args.output).resolve(),
                Path(args.output + ".normalized.jsonl").resolve(),
            }
            if len(outputs) != 2 or outputs & protected:
                raise ValueError("INVALID_INPUT")
            store = Store(args.db)
            Path(args.output).write_text("", encoding="utf-8")
            Path(args.output + ".normalized.jsonl").write_text("", encoding="utf-8")
            results = []
            for case in cases:
                run_id, lease = store.create(
                    case,
                    labels[case["case_id"]],
                    fixture,
                    args.output,
                    [d for d in docs if d["case_id"] == case["case_id"]],
                )
                print(json.dumps({"run_id": run_id, "lease_id": lease}), flush=True)
                results.append(execute(store, run_id, lease))
            return int("fail" in results)
        store = Store(args.db)
        if args.command == "cancel":
            store.cancel(args.run_id, args.lease_id)
        elif args.command == "resume":
            lease = store.resume(args.run_id)
            print(json.dumps({"run_id": args.run_id, "lease_id": lease}), flush=True)
            if store.run(args.run_id)["status"] == "needs_resolution":
                raise ValueError("UNKNOWN_EXTERNAL_EFFECT")
            return int(execute(store, args.run_id, lease) == "fail")
        else:
            if args.decision == "record-observation" and not args.observation:
                raise ValueError("INVALID_INPUT")
            obs = read_json(args.observation) if args.observation else None
            resolve(store, args.run_id, args.lease_id, args.step, args.decision, obs)
            if store.run(args.run_id)["status"] == "running":
                return int(execute(store, args.run_id, args.lease_id) == "fail")
            from .runtime import write_outputs

            write_outputs(store, args.run_id)
        return 0
    except (
        ValueError,
        OSError,
        jsonschema.ValidationError,
        sqlite3.Error,
        UnicodeError,
    ) as exc:
        message = (
            "DB_BUSY"
            if isinstance(exc, sqlite3.OperationalError)
            and ("locked" in str(exc).lower() or "busy" in str(exc).lower())
            else str(exc)
        )
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
