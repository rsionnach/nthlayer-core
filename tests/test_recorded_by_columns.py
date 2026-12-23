"""recorded_by on rows with no content body [opensrm-gzbq].

D3 (nthlayer/docs/superpowers/decisions/authentication-and-identity.md §1)
has core record the authenticated principal on what it writes. xgm4 stamped
it into stored bodies; the rows below have none, so schema 1.8.0 gives them
columns: cases (create, lease, resolve), change_freezes (lift), heartbeats,
component_state and suppressions.

The upgrade is tested against tests/fixtures/released-5.0.0.sqlite3, written
by the published 5.0.0 wheel (tests/fixtures/make_released_db.py
--all-tables), never by this checkout, which would already have the columns.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from nthlayer_core.auth import AuthConfig, AuthMode, parse_tokens, set_auth
from nthlayer_core.server import app, set_store
from nthlayer_core.store import SCHEMA_VERSION, Store

_RELEASED = Path(__file__).parent / "fixtures" / "released-5.0.0.sqlite3"

# The columns 1.8.0 adds, written out here rather than read from the module.
NEW_COLUMNS = {
    "cases": ["recorded_by", "lease_recorded_by", "resolution_recorded_by"],
    "change_freezes": ["lifted_recorded_by"],
    "heartbeats": ["recorded_by"],
    "component_state": ["recorded_by"],
    "suppressions": ["recorded_by"],
}

WRITER, OPERATOR = "tok-writer", "tok-operator"


def _entry(token: str, principal: str, roles: list[str]) -> dict:
    return {"sha256": hashlib.sha256(token.encode()).hexdigest(),
            "principal": principal, "roles": roles}


TOKENS_FILE = {"tokens": [_entry(WRITER, "workers", ["writer"]),
                          _entry(OPERATOR, "bench-alice", ["operator"])]}


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _columns(path: Path | str, table: str) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
    finally:
        conn.close()


def _row(path: Path | str, sql: str, params: tuple = ()) -> dict:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(sql, params).fetchone()
    finally:
        conn.close()
    assert row is not None, sql
    return dict(row)


def _in(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


# -- Upgrade from 5.0.0 (schema 1.7.0) --


@pytest.fixture
def released_db(tmp_path) -> Path:
    path = tmp_path / "released.db"
    shutil.copyfile(_RELEASED, path)
    return path


def test_the_fixture_is_a_released_schema_with_rows(released_db):
    """Guards the upgrade tests: they prove nothing against a database that
    already has the columns, or has no rows in the tables."""
    for table, added in NEW_COLUMNS.items():
        assert not set(added) & set(_columns(released_db, table)), table
    conn = sqlite3.connect(released_db)
    try:
        assert conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0] == "1.7.0"
        for table in NEW_COLUMNS:
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] >= 1, table
    finally:
        conn.close()


def test_opening_adds_every_column_and_keeps_the_rest(released_db):
    before = {table: _columns(released_db, table) for table in NEW_COLUMNS}
    Store(released_db).close()
    for table, added in NEW_COLUMNS.items():
        assert _columns(released_db, table) == before[table] + added, table
    assert _row(released_db, "SELECT value FROM schema_meta WHERE key = 'schema_version'") == {
        "value": SCHEMA_VERSION}
    assert SCHEMA_VERSION == "1.11.0"


def test_reopening_an_upgraded_database_changes_nothing(released_db):
    Store(released_db).close()
    after_first = {table: _columns(released_db, table) for table in NEW_COLUMNS}
    Store(released_db).close()
    assert {table: _columns(released_db, table) for table in NEW_COLUMNS} == after_first


# The time columns of each table here that 1.9.0 [opensrm-urxy] and 1.10.0
# [opensrm-s85o: a case lease's expiry] re-key.
_TIME_COLUMNS = {"cases": ("created_at", "lease_expires_at"), "suppressions": ("suppressed_at",)}


def test_rows_written_before_the_upgrade_read_null_and_otherwise_unchanged(released_db):
    conn = sqlite3.connect(released_db)
    conn.row_factory = sqlite3.Row
    try:
        before = {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                  for t in NEW_COLUMNS}
    finally:
        conn.close()
    Store(released_db).close()
    conn = sqlite3.connect(released_db)
    conn.row_factory = sqlite3.Row
    try:
        for table, added in NEW_COLUMNS.items():
            rows = [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            # 1.9.0 and 1.10.0 also re-key time columns as UTC text;
            # the expected value comes from datetime, not from the store.
            expected = []
            for old in before[table]:
                row = {**old, **dict.fromkeys(added)}
                for column in _TIME_COLUMNS.get(table, ()):
                    if old[column] is not None:
                        row[column] = datetime.fromisoformat(old[column]).astimezone(
                            timezone.utc).isoformat(timespec="microseconds")
                expected.append(row)
            assert rows == expected, table
    finally:
        conn.close()


def test_the_released_case_reads_through_the_api_shape(released_db):
    store = Store(released_db)
    try:
        case = store.get_case("case-resolved")
    finally:
        store.close()
    assert case["state"] == "resolved"
    assert (case["recorded_by"], case["lease_recorded_by"], case["resolution_recorded_by"]) == (
        None, None, None)


# -- Writes through the API --


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    set_store(s)
    yield s
    s.close()
    set_store(None)


@pytest.fixture
def token_mode():
    set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens(TOKENS_FILE)))


@pytest.fixture
async def client(store):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _case_body(cid: str = "case-1") -> dict:
    return {"id": cid, "kind": "approval", "priority": "P1",
            "created_at": "2026-12-22T10:00:00+00:00",
            "underlying_verdict": "vrd-1", "service": "checkout"}


@pytest.mark.usefixtures("token_mode")
class TestCases:
    async def test_create_records_the_principal_not_the_body(self, client, store):
        body = {**_case_body(), "recorded_by": "forged"}
        assert (await client.post("/cases", json=body, headers=_bearer(WRITER))).status_code == 201
        resp = await client.get("/cases/case-1", headers=_bearer(OPERATOR))
        assert resp.json()["recorded_by"] == "workers"

    async def test_lease_records_who_took_it_beside_the_holder(self, client, store):
        store.put_case(_case_body())
        resp = await client.put("/cases/case-1/lease", headers=_bearer(OPERATOR),
                                json={"holder": "alice", "expires_at": _in(1)})
        assert resp.status_code == 200
        case = (await client.get("/cases/case-1", headers=_bearer(WRITER))).json()
        assert (case["lease_holder"], case["lease_recorded_by"]) == ("alice", "bench-alice")

    async def test_release_clears_it_with_the_holder(self, client, store):
        store.put_case(_case_body())
        store.acquire_lease("case-1", "alice", _in(1), recorded_by="bench-alice")
        resp = await client.delete("/cases/case-1/lease", headers=_bearer(OPERATOR))
        assert resp.status_code == 200
        case = store.get_case("case-1")
        assert (case["state"], case["lease_holder"], case["lease_recorded_by"]) == (
            "pending", None, None)

    async def test_resolve_records_who_resolved_and_clears_the_lease(self, client, store):
        store.put_case(_case_body())
        store.acquire_lease("case-1", "alice", _in(1), recorded_by="bench-alice")
        resp = await client.put("/cases/case-1/resolve", headers=_bearer(WRITER),
                                json={"resolution_id": "res-1"})
        assert resp.status_code == 200
        case = store.get_case("case-1")
        assert (case["state"], case["resolution_recorded_by"], case["lease_recorded_by"]) == (
            "resolved", "workers", None)

    async def test_case_list_serves_the_columns(self, client, store):
        await client.post("/cases", json=_case_body(), headers=_bearer(WRITER))
        [case] = (await client.get("/cases", headers=_bearer(WRITER))).json()
        assert case["recorded_by"] == "workers"


def test_an_expired_lease_reads_without_who_took_it(tmp_path):
    """The read reverts an expired lease to pending; the principal goes with
    the holder, as it does on release."""
    store = Store(tmp_path / "t.db")
    try:
        store.put_case(_case_body())
        store.acquire_lease("case-1", "alice", _in(1), recorded_by="bench-alice")
        conn = sqlite3.connect(store.path)
        conn.execute("UPDATE cases SET lease_expires_at = ? WHERE id = 'case-1'", (_in(-1),))
        conn.commit()
        conn.close()
        case = store.get_case("case-1")
        assert (case["state"], case["lease_holder"], case["lease_recorded_by"]) == (
            "pending", None, None)
    finally:
        store.close()


@pytest.mark.usefixtures("token_mode")
class TestOtherRows:
    async def test_freeze_lift_records_the_principal_beside_lifted_by(self, client, store):
        store.put_change_freeze({"name": "f1", "declared_by": "release-manager",
                                 "declared_at": "2026-12-22T10:00:00+00:00",
                                 "active_from": _in(-1), "active_until": _in(1)})
        resp = await client.put("/change-freezes/f1/lift", headers=_bearer(OPERATOR),
                                json={"lifted_by": "release-manager"})
        assert resp.status_code == 200
        row = _row(store.path, "SELECT lifted_by, lifted_recorded_by FROM change_freezes "
                               "WHERE name = 'f1'")
        assert row == {"lifted_by": "release-manager", "lifted_recorded_by": "bench-alice"}

    async def test_heartbeat_is_recorded_and_served(self, client, store):
        resp = await client.post("/heartbeats", headers=_bearer(WRITER),
                                 json={"component": "workers", "instance_id": "i-1"})
        assert resp.status_code in (200, 201)
        [beat] = (await client.get("/heartbeats", headers=_bearer(WRITER))).json()
        assert (beat["component"], beat["recorded_by"]) == ("workers", "workers")

    async def test_component_state_column_is_set_and_the_body_comes_back_as_sent(
        self, client, store
    ):
        body = {"slo_status": {"checkout:availability": "breach"}}
        resp = await client.put("/component-state/measure", headers=_bearer(WRITER), json=body)
        assert resp.status_code == 200
        row = _row(store.path, "SELECT recorded_by FROM component_state WHERE component = 'measure'")
        assert row == {"recorded_by": "workers"}
        read = await client.get("/component-state/measure", headers=_bearer(WRITER))
        assert read.json() == {**body, "component": "measure"}

    async def test_suppression_is_recorded_and_served(self, client, store):
        resp = await client.post("/suppressions", headers=_bearer(WRITER), json={
            "component": "correlate", "reason": "duplicate", "suppressed_verdict_id": "vrd-1"})
        assert resp.status_code == 201
        [row] = (await client.get("/suppressions", headers=_bearer(WRITER))).json()
        assert (row["suppressed_verdict_id"], row["recorded_by"]) == ("vrd-1", "workers")


class TestOpenMode:
    async def test_rows_are_recorded_anonymous(self, client, store):
        await client.post("/cases", json=_case_body())
        await client.post("/heartbeats", json={"component": "workers", "instance_id": "i-1"})
        assert store.get_case("case-1")["recorded_by"] == "anonymous"
        assert store.get_heartbeats()[0]["recorded_by"] == "anonymous"


def test_a_direct_store_caller_records_none(tmp_path):
    store = Store(tmp_path / "t.db")
    try:
        store.put_case(_case_body())
        store.put_heartbeat("workers", "i-1")
        store.put_suppression("correlate", "duplicate", "vrd-1")
        assert store.get_case("case-1")["recorded_by"] is None
        assert store.get_heartbeats()[0]["recorded_by"] is None
        assert store.query_suppressions()[0]["recorded_by"] is None
    finally:
        store.close()


@pytest.mark.usefixtures("token_mode")
async def test_a_named_lease_records_the_principal(client, store):
    """Core stamps who took a named lease, not the holder the body names
    [opensrm-s85o]."""
    resp = await client.post("/leases/respond", json={"holder": "w1", "ttl_seconds": 30},
                             headers=_bearer(WRITER))
    assert resp.status_code == 200
    assert store.get_named_lease("respond")["recorded_by"] == "workers"
