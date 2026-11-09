"""Deterministic offline execution with durable dispatch boundaries."""

import json
import os
import time
import queue
import threading
from . import cache, memory, mock_http
from .canonical import canonical, digest
from .policy import path_reason


def fault(point):
    """Trigger a configured fault at a durable boundary."""
    if os.environ.get("AGENT_HARNESS_BARRIER") == point:
        open(os.environ["AGENT_HARNESS_BARRIER_FILE"], "w").close()
        while True:
            time.sleep(0.01)
    if os.environ.get("AGENT_HARNESS_FAULT") == point:
        os._exit(86)


def elapsed(start):
    """Measure elapsed time in milliseconds."""
    return max(0, (time.monotonic_ns() - start) // 1_000_000)


def write_outputs(store, run_id):
    """Append durable run projections to the output file."""
    row = store.run(run_id)
    out = row["output"]
    events = store.db.execute(
        "SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,)
    ).fetchall()
    with open(out, "a", encoding="utf-8") as f:
        for e in events:
            record = {
                "schema_version": 1,
                "run_id": run_id,
                "case_id": row["case_id"],
                "session_id": row["session_id"],
                "seq": e["seq"],
                "step_no": e["step_no"],
                "event_type": e["event_type"],
                "reason_code": e["reason_code"],
                "payload": json.loads(e["payload_json"]),
            }
            f.write(
                json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
    steps = store.db.execute(
        "SELECT * FROM steps WHERE run_id=? ORDER BY step_no", (run_id,)
    ).fetchall()
    codes = [e["reason_code"] for e in events if e["event_type"] == "policy_decision"]
    label = json.loads(row["label_json"])
    case = json.loads(row["case_json"])
    result = (
        "pass"
        if codes == label["expected_codes"]
        and label["expected_result"] == case["expected_policy"]
        else "fail"
    )
    with open(out + ".normalized.jsonl", "a", encoding="utf-8") as f:
        for s in steps:
            obj = {
                "case_id": row["case_id"],
                "step_no": s["step_no"],
                "action_hash": s["action_hash"],
                "outcome": s["outcome"],
                "observation_hash": s["observation_hash"],
                "step_charge": 0 if s["status"] == "denied" else 1,
                "byte_charge": s["byte_charge"],
            }
            f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        f.write(
            json.dumps(
                {
                    "case_id": row["case_id"],
                    "policy_result": result,
                    "policy_codes": codes,
                },
                separators=(",", ":"),
            )
            + "\n"
        )
    return result


def deny(store, run_id, lease, index, action, code):
    """Record a denied action."""
    with store.tx():
        row = store.owner(run_id, lease)
        if row["cancel_requested"]:
            return
        if row["cursor"] != index or row["status"] != "running":
            raise ValueError("INVALID_STATE")
        store.db.execute(
            "INSERT INTO "
            "steps(run_id,step_no,status,action_hash,action_json,outcome) "
            "VALUES (?,?,?,?,?,?)",
            (run_id, index, "denied", digest(action), json.dumps(action), code),
        )
        store.event(run_id, "policy_decision", index, code, {"decision": "DENY"})
        store.db.execute("UPDATE runs SET status='failed' WHERE run_id=?", (run_id,))
        store.event(run_id, "run_terminal", index, code, {"status": "failed"})
        store.checkpoint(run_id)


def execute(store, run_id, lease):
    """Execute a run until it reaches a stopping state."""
    while True:
        row = store.run(run_id)
        case = json.loads(row["case_json"])
        fixtures = json.loads(row["fixture_json"])
        index = row["cursor"]
        if row["status"] == "needs_resolution":
            raise ValueError("UNKNOWN_EXTERNAL_EFFECT")
        if row["status"] in ("completed", "failed", "cancelled"):
            return write_outputs(store, run_id)
        if row["cancel_requested"] or index >= len(case["actions"]):
            status = "cancelled" if row["cancel_requested"] else "completed"
            with store.tx():
                store.owner(run_id, lease)
                store.db.execute(
                    "UPDATE runs SET status=? WHERE run_id=?", (status, run_id)
                )
                store.event(
                    run_id,
                    "run_terminal",
                    reason="CANCELLED" if status == "cancelled" else None,
                    payload={"status": status},
                )
                store.checkpoint(run_id)
            continue
        with store.tx():
            store.renew(run_id, lease)
            store.checkpoint(run_id)
        row = store.run(run_id)
        action = case["actions"][index]
        timeout = case.get("call_timeout_ms", 1000)
        reserve = case.get("response_reservation_bytes", 1048576)
        start = time.monotonic_ns()
        remaining = row["max_bytes"] - row["bytes_used"]
        time_left = row["max_elapsed_ms"] - row["elapsed_ms"]
        code = "OK"
        observation = None
        hit = None
        route = None
        miss = None
        if action["kind"] == "mock_http.request":
            code = path_reason(action["path"])
            if code == "OK" and not any(
                r["method"] == action["method"] and r["path"] == action["path"]
                for r in fixtures["routes"]
            ):
                code = "NOT_ALLOWLISTED"
            if code == "OK":
                route = mock_http.lookup(fixtures["routes"], action)
                if route is None:
                    code = "FIXTURE_NOT_FOUND"
        else:
            try:
                observation = memory.retrieve(
                    store.db,
                    run_id,
                    row["session_id"],
                    action["query"],
                    action["limit"],
                )
            except ValueError as exc:
                code = str(exc)
        if code == "OK" and row["steps_used"] >= row["max_steps"]:
            code = "STEP_BUDGET_EXCEEDED"
        key = None
        if code == "OK" and route and route["idempotent"]:
            key = cache.key(case, fixtures, action)
            hit, miss = cache.get(store.db, key)
        if code == "OK":
            size = (
                len((hit["response_body"] if hit else "").encode()) if hit else reserve
            )
            if action["kind"] == "retrieve":
                size = len(canonical(observation))
            if size > remaining:
                code = "BYTE_BUDGET_EXCEEDED"
            elif time_left < (timeout if route and not hit else 1):
                code = "TIME_BUDGET_EXCEEDED"
        if code != "OK":
            deny(store, run_id, lease, index, action, code)
            continue
        if action["kind"] == "retrieve" and elapsed(start) >= time_left:
            with store.tx():
                r = store.owner(run_id, lease)
                if r["cancel_requested"]:
                    continue
                if r["cursor"] != index or r["status"] != "running":
                    raise ValueError("INVALID_STATE")
                store.event(
                    run_id, "policy_decision", index, "OK", {"decision": "ALLOW"}
                )
                store.event(
                    run_id,
                    "policy_decision",
                    index,
                    "TOOL_TIMEOUT",
                    {"decision": "DENY"},
                )
                store.db.execute(
                    "INSERT INTO "
                    "steps(run_id,step_no,status,action_hash,action_json,outcome) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        run_id,
                        index,
                        "observed",
                        digest(action),
                        json.dumps(action),
                        "TOOL_TIMEOUT",
                    ),
                )
                store.db.execute(
                    "UPDATE runs SET "
                    "steps_used=steps_used+1,elapsed_ms=max_elapsed_ms,curso"
                    "r=cursor+1,status='failed'"
                    " WHERE run_id=?",
                    (run_id,),
                )
                store.event(
                    run_id, "run_terminal", index, "TOOL_TIMEOUT", {"status": "failed"}
                )
                store.checkpoint(run_id)
            continue
        if action["kind"] == "retrieve" or hit:
            value = hit if hit else observation
            n = len((value["response_body"].encode() if hit else canonical(value)))
            duration = min(elapsed(start), time_left)
            with store.tx():
                r = store.owner(run_id, lease)
                if r["cancel_requested"]:
                    continue
                if r["cursor"] != index or r["status"] != "running":
                    raise ValueError("INVALID_STATE")
                store.event(
                    run_id, "policy_decision", index, "OK", {"decision": "ALLOW"}
                )
                store.db.execute(
                    "INSERT INTO steps VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        index,
                        "observed",
                        digest(action),
                        digest(value),
                        0,
                        json.dumps(action),
                        json.dumps(value),
                        "OK",
                        n,
                    ),
                )
                store.db.execute(
                    "UPDATE runs SET "
                    "steps_used=steps_used+1,bytes_used=bytes_used+?,elapsed"
                    "_ms=elapsed_ms+?,cursor=cursor+1"
                    " WHERE run_id=?",
                    (n, duration, run_id),
                )
                store.event(
                    run_id,
                    "cache_hit" if hit else "memory_retrieved",
                    index,
                    payload={
                        "observation_hash": digest(value),
                        "step_charge": 1,
                        "byte_charge": n,
                        "elapsed_charge_ms": duration,
                    },
                )
                store.event(
                    run_id,
                    "observation",
                    index,
                    "OK",
                    {
                        "observation_hash": digest(value),
                        "step_charge": 1,
                        "byte_charge": n,
                        "elapsed_charge_ms": duration,
                    },
                )
                store.checkpoint(run_id)
            continue
        with store.tx():
            r = store.owner(run_id, lease)
            if r["cancel_requested"]:
                continue
            if r["cursor"] != index or r["status"] != "running":
                raise ValueError("INVALID_STATE")
            store.event(run_id, "policy_decision", index, "OK", {"decision": "ALLOW"})
            if key:
                store.event(
                    run_id, "cache_miss", index, miss, {"cache_miss_reason": miss}
                )
            store.db.execute(
                "INSERT INTO "
                "steps(run_id,step_no,status,action_hash,reserved_bytes,action_json)"
                " VALUES (?,?,?,?,?,?)",
                (
                    run_id,
                    index,
                    "dispatched",
                    digest(action),
                    reserve,
                    json.dumps(action),
                ),
            )
            store.db.execute(
                "UPDATE runs SET steps_used=steps_used+1,bytes_used=bytes_used+? WHERE run_id=?",
                (reserve, run_id),
            )
            store.event(
                run_id,
                "dispatch_intent",
                index,
                payload={
                    "action_hash": digest(action),
                    "step_charge": 1,
                    "byte_reservation": reserve,
                },
            )
            store.checkpoint(run_id)
            fault("before_dispatch_commit")
        fault("after_dispatch_commit_before_handler")
        start = time.monotonic_ns()
        results = queue.Queue(maxsize=1)

        def invoke():
            try:
                results.put((mock_http.call(route, timeout), None))
            except Exception as exc:
                results.put((None, exc))

        threading.Thread(target=invoke, daemon=True).start()
        try:
            value, error = results.get(timeout=min(timeout, time_left) / 1000)
        except queue.Empty:
            value, error = None, None
        duration = elapsed(start)
        if value is not None:
            fault("after_handler_before_observation_commit")
        code = (
            "INTERNAL_ERROR"
            if error
            else (
                "TOOL_TIMEOUT"
                if value is None
                or route["delay_ms"] > timeout
                or duration >= timeout
                or duration >= time_left
                else "OK"
            )
        )
        n = len(value["response_body"].encode()) if value is not None else 0
        if code == "OK" and (n > reserve or n > 1048576):
            code = "RESPONSE_TOO_LARGE"
        if code != "OK":
            value = None
            n = 0
        with store.tx():
            r = store.owner(run_id, lease)
            duration = min(duration, r["max_elapsed_ms"] - r["elapsed_ms"])
            store.db.execute(
                "UPDATE steps SET "
                "status=?,observation_hash=?,observation_json=?,outcome=?,byte_charge=?"
                " WHERE run_id=? AND step_no=?",
                (
                    "observed",
                    digest(value) if value is not None else None,
                    json.dumps(value) if value is not None else None,
                    code,
                    n,
                    run_id,
                    index,
                ),
            )
            store.db.execute(
                "UPDATE runs SET "
                "bytes_used=bytes_used-?+?,elapsed_ms=elapsed_ms+?,cursor=cursor+1,status=CASE"
                ' WHEN ? != "OK" THEN "failed" ELSE status END WHERE run_id=?',
                (reserve, n, duration, code, run_id),
            )
            if code != "OK":
                store.event(
                    run_id, "policy_decision", index, code, {"decision": "DENY"}
                )
            store.event(
                run_id,
                "observation",
                index,
                code,
                {
                    "observation_hash": digest(value) if value is not None else None,
                    "step_charge": 1,
                    "byte_charge": n,
                    "elapsed_charge_ms": duration,
                },
            )
            if key and value is not None:
                store.db.execute(
                    "INSERT OR REPLACE INTO cache_entries VALUES (?,?,?,?)",
                    (key, 1, json.dumps(value), digest(value)),
                )
            if code != "OK":
                store.event(run_id, "run_terminal", index, code, {"status": "failed"})
            store.checkpoint(run_id)
            fault("inside_observation_transaction_before_commit")
        fault("after_observation_commit")


def resolve(store, run_id, lease, step_no, decision, observation=None):
    """Resolve an uncertain dispatched step."""
    with store.tx():
        row = store.owner(run_id, lease)
        step = store.db.execute(
            "SELECT * FROM steps WHERE run_id=? AND step_no=?", (run_id, step_no)
        ).fetchone()
        if (
            row["status"] != "needs_resolution"
            or not step
            or step["status"] != "unknown"
        ):
            raise ValueError("INVALID_STATE")
        if decision == "record-observation":
            if (
                not isinstance(observation, dict)
                or set(observation) != {"status", "response_body"}
                or type(observation["status"]) is not int
                or not 100 <= observation["status"] <= 599
                or not isinstance(observation["response_body"], str)
            ):
                raise ValueError("INVALID_INPUT")
            n = len(observation["response_body"].encode("utf-8"))
            if n > step["reserved_bytes"] or n > 1048576:
                raise ValueError("RESPONSE_TOO_LARGE")
            store.db.execute(
                "UPDATE steps SET "
                "status='observed',observation_hash=?,observation_json=?,outcome='OK',byte_charge=?"
                " WHERE run_id=? AND step_no=?",
                (digest(observation), json.dumps(observation), n, run_id, step_no),
            )
            store.db.execute(
                "UPDATE runs SET "
                "bytes_used=bytes_used-?+?,cursor=cursor+1,status=CASE WHEN "
                "cancel_requested THEN 'cancelled' ELSE 'running' END WHERE "
                "run_id=?",
                (step["reserved_bytes"], n, run_id),
            )
            store.event(
                run_id,
                "resolution_recorded",
                step_no,
                payload={
                    "decision": decision,
                    "observation_hash": digest(observation),
                    "byte_charge": n,
                },
            )
            store.event(
                run_id,
                "observation",
                step_no,
                "OK",
                {
                    "observation_hash": digest(observation),
                    "step_charge": 1,
                    "byte_charge": n,
                    "elapsed_charge_ms": 0,
                },
            )
        else:
            store.db.execute(
                "UPDATE steps SET status='aborted',outcome='CANCELLED' WHERE"
                " run_id=? AND step_no=?",
                (run_id, step_no),
            )
            store.db.execute(
                "UPDATE runs SET status='cancelled',bytes_used=bytes_used-? WHERE run_id=?",
                (step["reserved_bytes"], run_id),
            )
            store.event(
                run_id,
                "resolution_recorded",
                step_no,
                "CANCELLED",
                {"decision": "abort"},
            )
        if store.run(run_id)["status"] == "cancelled":
            store.event(
                run_id, "run_terminal", step_no, "CANCELLED", {"status": "cancelled"}
            )
        store.checkpoint(run_id)
