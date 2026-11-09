import time
import pytest
from agent_harness.store import Store
from agent_harness.runtime import resolve


def setup_store(tmp_path):
    s = Store(tmp_path / "db")
    case = {
        "case_id": "c",
        "session_id": "s",
        "budgets": {"max_steps": 2, "max_bytes": 100, "max_elapsed_ms": 100},
        "actions": [],
    }
    run, lease = s.create(case, {}, {"routes": []}, tmp_path / "out", [])
    return s, run, lease


def test_lease_and_cancel(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HARNESS_LEASE_TTL_MS", "50")
    s, run, lease = setup_store(tmp_path)
    with pytest.raises(ValueError, match="RUN_LEASE_HELD"):
        s.resume(run)
    s.cancel(run, lease)
    s.cancel(run, lease)
    assert (
        s.db.execute(
            "select count(*) from events where event_type='cancel_requested'"
        ).fetchone()[0]
        == 1
    )
    time.sleep(0.08)
    new = s.resume(run)
    with pytest.raises(ValueError, match="RUN_LEASE_HELD"):
        s.cancel(run, lease)
    assert (
        new != lease
        and s.db.execute(
            "select count(*) from events where event_type='lease_stolen'"
        ).fetchone()[0]
        == 1
    )


def test_rollback(tmp_path):
    s, run, lease = setup_store(tmp_path)
    with pytest.raises(RuntimeError):
        with s.tx():
            s.db.execute("update runs set steps_used=1 where run_id=?", (run,))
            s.event(run, "dispatch_intent")
            raise RuntimeError()
    assert s.run(run)["steps_used"] == 0
    assert not s.db.execute(
        "select 1 from events where event_type='dispatch_intent'"
    ).fetchone()


def test_resolution_rejects_non_unknown(tmp_path):
    s, run, lease = setup_store(tmp_path)
    with pytest.raises(ValueError, match="INVALID_STATE"):
        resolve(s, run, lease, 0, "abort")


def test_competing_resumes(tmp_path, monkeypatch):
    import concurrent.futures

    monkeypatch.setenv("AGENT_HARNESS_LEASE_TTL_MS", "30")
    s, run, lease = setup_store(tmp_path)
    time.sleep(0.05)

    def resume():
        try:
            return Store(tmp_path / "db").resume(run)
        except ValueError as e:
            return str(e)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: resume(), range(2)))
    assert results.count("RUN_LEASE_HELD") == 1
    assert (
        s.db.execute(
            "select count(*) from events where event_type='lease_stolen'"
        ).fetchone()[0]
        == 1
    )


def test_memory_scoped_and_invalid_query(tmp_path):
    from agent_harness.memory import retrieve

    s, run, lease = setup_store(tmp_path)
    s.db.execute(
        "insert into memory_fts values (?,?,?,?)", ("a", run, "s", "alpha one")
    )
    s.db.execute(
        "insert into memory_fts values (?,?,?,?)", ("b", run, "other", "alpha secret")
    )
    assert retrieve(s.db, run, "s", "alpha", 20) == ["alpha one"]
    assert retrieve(s.db, run, "s", "absent", 20) == []
    with pytest.raises(ValueError, match="FTS_QUERY_INVALID"):
        retrieve(s.db, run, "s", '"', 20)


def test_busy_timeout(tmp_path):
    import sqlite3

    s, run, lease = setup_store(tmp_path)
    other = Store(tmp_path / "db")
    other.db.execute("PRAGMA busy_timeout=25")
    with s.tx():
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            with other.tx():
                pass
    assert s.db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
