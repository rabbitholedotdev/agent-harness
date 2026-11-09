import socket
import pytest
from agent_harness.mock_http import safe_path, call
from agent_harness.cache import get
from agent_harness.canonical import digest
from agent_harness.store import Store


def test_paths_and_no_network(tmp_path, monkeypatch):
    (tmp_path / "escape").symlink_to("/private/tmp")
    for path in ("../x", "/x", "escape/a"):
        with pytest.raises(ValueError, match="INVALID_PATH"):
            safe_path(tmp_path, path)
    monkeypatch.setattr(
        socket,
        "socket",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")),
    )
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("dns")),
    )
    assert (
        call({"delay_ms": 0, "status": 200, "response_body": "ok"}, 100)["status"]
        == 200
    )


def test_cache_integrity(tmp_path):
    s = Store(tmp_path / "db")
    s.db.execute("insert into cache_entries values (?,?,?,?)", ("x", 1, "{}", "bad"))
    assert get(s.db, "x") == (None, "CACHE_CORRUPT")
    s.db.execute('update cache_entries set schema_version=2 where cache_key="x"')
    assert get(s.db, "x") == (None, "CACHE_VERSION_MISMATCH")
    assert digest({"a": "ab", "b": "c"}) != digest({"a": "a", "b": "bc"})
