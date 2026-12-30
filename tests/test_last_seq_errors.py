"""A database error is never read as an empty feed [opensrm-ja4ai].

``last_seq`` 0 tells a follower its store was replaced (common's iter_events
raises cursor_ahead, workers read the whole feed again), so core answers it
only when nothing was ever written.

The failure is SQLite's own: a progress handler that interrupts makes the
statement raise ``sqlite3.OperationalError``, the class of "database is locked"
and "disk I/O error" (https://docs.python.org/3/library/sqlite3.html,
Connection.set_progress_handler). A trace callback limits it to the read of
sqlite_sequence, so every other statement still works.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

import pytest
from httpx import ASGITransport, AsyncClient

from nthlayer_core.server import app, set_store
from nthlayer_core.store import Store

ASSESSMENT = {"id": "a1", "service": "checkout", "kind": "correlation_snapshot",
              "created_at": "2026-12-30T10:00:00+00:00", "data": {}}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "core.db")
    yield s
    s.close()


@pytest.fixture
async def client(store):
    set_store(store)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    set_store(None)


@contextmanager
def _seq_read_fails(store: Store):
    conn = store._get_conn()
    reading_seq = False

    def trace(sql: str) -> None:
        nonlocal reading_seq
        reading_seq = "sqlite_sequence" in sql

    conn.set_trace_callback(trace)
    conn.set_progress_handler(lambda: int(reading_seq), 1)
    try:
        yield
    finally:
        conn.set_progress_handler(None, 0)
        conn.set_trace_callback(None)


def test_the_error_is_sqlites_operational_error(store):
    with _seq_read_fails(store), pytest.raises(sqlite3.OperationalError, match="interrupted"):
        store._get_conn().execute("SELECT seq FROM sqlite_sequence").fetchall()


def test_last_seq_raises_it(store):
    store.put_assessment(ASSESSMENT)
    with _seq_read_fails(store), pytest.raises(sqlite3.OperationalError):
        store.last_seq()
    assert store.last_seq() == 1


@pytest.mark.parametrize("query", ["after=0", "after=1", "after=1&wait=1"])
async def test_get_events_answers_500_not_last_seq_0(client, store, query):
    store.put_assessment(ASSESSMENT)
    with _seq_read_fails(store):
        resp = await client.get(f"/events?{query}")
    assert (resp.status_code, resp.json()["error"]) == (500, "internal_error")
    assert (await client.get(f"/events?{query}")).json()["last_seq"] == 1


async def test_a_write_that_cannot_read_it_is_undone_and_says_so(client, store):
    """write_transaction reads it before COMMIT, to wake the long-polls."""
    with _seq_read_fails(store):
        resp = await client.post("/assessments", json=ASSESSMENT)
    assert (resp.status_code, resp.json()["error"]) == (500, "internal_error")
    assert store.get_assessment("a1") is None
    assert (await client.post("/assessments", json=ASSESSMENT)).status_code == 201


def test_a_database_with_no_sequence_table_reads_0():
    conn = sqlite3.connect(":memory:")
    try:
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            conn.execute("SELECT seq FROM sqlite_sequence")
        assert Store._last_seq(conn) == 0
    finally:
        conn.close()


def test_an_empty_feed_reads_0(store):
    assert store.last_seq() == 0
