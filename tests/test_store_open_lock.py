"""Stores opening one non-WAL database at once all succeed [opensrm-gbuc].

Switching a database that is not yet in WAL mode needs an exclusive lock
(SQLite's journal_mode pragma). When several connections race for it, SQLite
can answer "database is locked" at once, without calling the busy handler,
because waiting could deadlock; so busy_timeout does not help. Measured
before the fix: 8 threads opening a DELETE-mode database failed in 8-10 of 60
rounds whatever the PRAGMA order. A deployed core's database is already WAL
(the mode persists), so this is a new database's, or a restored one's, first
open. ROUNDS makes a single surviving race (about 1 round in 6) all but
certain to show: (5/6)**30 is under 0.5%.
"""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from nthlayer_core import store as store_module
from nthlayer_core.store import Store

THREADS = 8
ROUNDS = 30


def _delete_mode_db(path):
    Store(path).close()
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    finally:
        conn.close()
    return path


def _journal_mode(path) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()


def test_the_fixture_is_not_in_wal_mode(tmp_path):
    assert _journal_mode(_delete_mode_db(tmp_path / "core.db")) == "delete"


def test_stores_opening_a_delete_mode_db_at_once_all_succeed(tmp_path):
    failures = []
    for round_no in range(ROUNDS):
        path = _delete_mode_db(tmp_path / f"core-{round_no}.db")
        barrier = threading.Barrier(THREADS)

        def open_store(_: int, path=path, barrier=barrier) -> str | None:
            barrier.wait(timeout=10)
            try:
                Store(path).close()
            except sqlite3.OperationalError as error:
                return str(error)
            return None

        with ThreadPoolExecutor(max_workers=THREADS) as pool:
            errors = [e for e in pool.map(open_store, range(THREADS)) if e]
        failures.extend((round_no, e) for e in errors)
        assert _journal_mode(path) == "wal"
    assert failures == []


class _AlwaysLocked:
    def __init__(self, message: str):
        self.message = message
        self.calls = 0

    def execute(self, sql: str):
        self.calls += 1
        raise sqlite3.OperationalError(self.message)


def test_a_lock_that_outlasts_the_deadline_is_raised(monkeypatch):
    monkeypatch.setattr(store_module, "WAL_SWITCH_DEADLINE_SECONDS", 0.05)
    conn = _AlwaysLocked("database is locked")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        store_module._switch_to_wal(conn)
    assert conn.calls >= 2


def test_an_error_other_than_locked_is_raised_at_once():
    conn = _AlwaysLocked("disk I/O error")
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        store_module._switch_to_wal(conn)
    assert conn.calls == 1
