"""Named leases and the case lease's clock [opensrm-s85o, schema 1.10.0].

Decision workers-event-triggered-reconcilers.md item 3: generalise the case
lease to named leases (``POST /leases/{name}`` acquire or renew, ``DELETE``
release), atomic under ``BEGIN IMMEDIATE``, with expiry; first fix how the
case lease compares time: its expiry was stored as sent and compared as
text, so a non-UTC offset granted a lease twice.
"""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

import nthlayer_core.store as store_module
from httpx import ASGITransport, AsyncClient

from nthlayer_core.server import app, set_store
from nthlayer_core.store import (
    LEASE_GRANTED,
    LEASE_HELD,
    LEASE_NOT_FOUND,
    LEASE_RELEASED,
    LEASE_RENEWED,
    Store,
    _predates,
    utc_key,
)

RACE_ROUNDS = 30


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


def _expire(store: Store, name: str) -> None:
    """Move a lease's expiry into the past, as time passing would."""
    conn = sqlite3.connect(store.path)
    past = utc_key((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    conn.execute("UPDATE leases SET expires_at = ? WHERE name = ?", (past, name))
    conn.commit()
    conn.close()


class TestStore:
    def test_grant_then_renew_keeps_acquired_at(self, store):
        result, first = store.acquire_named_lease("respond", "w1", 30)
        assert result == LEASE_GRANTED
        result, again = store.acquire_named_lease("respond", "w1", 600)
        assert result == LEASE_RENEWED
        assert again["acquired_at"] == first["acquired_at"]
        assert again["expires_at"] > first["expires_at"]

    def test_another_holder_is_refused_and_nothing_changes(self, store):
        _, first = store.acquire_named_lease("respond", "w1", 30)
        result, row = store.acquire_named_lease("respond", "w2", 30)
        assert (result, row) == (LEASE_HELD, first)
        assert store.get_named_lease("respond") == first

    def test_an_expired_lease_is_granted_afresh(self, store):
        store.acquire_named_lease("respond", "w1", 30)
        _expire(store, "respond")
        assert store.get_named_lease("respond") is None
        result, row = store.acquire_named_lease("respond", "w2", 30)
        assert (result, row["holder"]) == (LEASE_GRANTED, "w2")

    def test_the_holder_renewing_after_expiry_is_granted_afresh(self, store):
        _, first = store.acquire_named_lease("respond", "w1", 30)
        _expire(store, "respond")
        result, row = store.acquire_named_lease("respond", "w1", 30)
        assert result == LEASE_GRANTED
        assert row["acquired_at"] >= first["acquired_at"]

    def test_expiry_is_the_servers_clock_plus_the_ttl(self, store):
        before = datetime.now(timezone.utc)
        _, row = store.acquire_named_lease("respond", "w1", 90)
        after = datetime.now(timezone.utc)
        assert row["expires_at"] == utc_key(row["expires_at"])
        assert utc_key((before + timedelta(seconds=90)).isoformat()) <= row["expires_at"]
        assert row["expires_at"] <= utc_key((after + timedelta(seconds=90)).isoformat())

    def test_release(self, store):
        assert store.release_named_lease("respond", "w1") == (LEASE_NOT_FOUND, None)
        _, row = store.acquire_named_lease("respond", "w1", 30)
        assert store.release_named_lease("respond", "w2") == (LEASE_HELD, row)
        assert store.release_named_lease("respond", "w1") == (LEASE_RELEASED, None)
        assert store.get_named_lease("respond") is None
        store.acquire_named_lease("learn", "w1", 30)
        _expire(store, "learn")
        assert store.release_named_lease("learn", "w1") == (LEASE_NOT_FOUND, None)

    def test_leases_are_independent_by_name(self, store):
        assert store.acquire_named_lease("respond", "w1", 30)[0] == LEASE_GRANTED
        assert store.acquire_named_lease("learn", "w2", 30)[0] == LEASE_GRANTED

    def test_two_holders_racing_one_wins(self, tmp_path):
        """The read and the write are one transaction: of two processes
        asking at once, one holds it, every round. A raise fails the test
        through ``result()``."""
        for round_no in range(RACE_ROUNDS):
            store = Store(tmp_path / f"race-{round_no}.db")
            try:
                barrier = threading.Barrier(2)

                def take(holder: str, store=store, barrier=barrier) -> str:
                    barrier.wait(timeout=10)
                    return store.acquire_named_lease("respond", holder, 30)[0]

                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = sorted(f.result() for f in [pool.submit(take, h) for h in ("w1", "w2")])
                assert results == sorted([LEASE_GRANTED, LEASE_HELD]), round_no
            finally:
                store.close()


class TestRoutes:
    async def test_grant_renew_and_held(self, client):
        granted = await client.post("/leases/respond", json={"holder": "w1", "ttl_seconds": 30})
        assert granted.status_code == 200
        body = granted.json()
        assert set(body) == {"name", "holder", "acquired_at", "renewed_at", "expires_at", "status"}
        assert (body["name"], body["holder"], body["status"]) == ("respond", "w1", "granted")
        renewed = await client.post("/leases/respond", json={"holder": "w1", "ttl_seconds": 30})
        assert (renewed.status_code, renewed.json()["status"]) == (200, "renewed")
        held = await client.post("/leases/respond", json={"holder": "w2", "ttl_seconds": 30})
        assert held.status_code == 409
        assert held.json() == {"error": "lease_held", "detail": {
            "name": "respond", "holder": "w1", "expires_at": renewed.json()["expires_at"]}}

    async def test_get(self, client):
        assert (await client.get("/leases/respond")).json() == {
            "error": "not_found", "detail": {"name": "respond"}}
        taken = (await client.post("/leases/respond", json={"holder": "w1", "ttl_seconds": 30})).json()
        got = await client.get("/leases/respond")
        assert got.status_code == 200
        assert got.json() == {k: v for k, v in taken.items() if k != "status"}

    async def test_release(self, client):
        assert (await client.delete("/leases/respond", params={"holder": "w1"})).status_code == 404
        await client.post("/leases/respond", json={"holder": "w1", "ttl_seconds": 30})
        other = await client.delete("/leases/respond", params={"holder": "w2"})
        assert (other.status_code, other.json()["error"]) == (409, "lease_held")
        mine = await client.delete("/leases/respond", params={"holder": "w1"})
        assert (mine.status_code, mine.json()) == (200, {"released": True, "name": "respond"})
        assert (await client.get("/leases/respond")).status_code == 404

    async def test_release_without_a_holder_is_422(self, client):
        resp = await client.delete("/leases/respond")
        assert (resp.status_code, resp.json()["error"]) == (422, "missing_fields")


# Each malformed body, and the error it gets; the guard keeps the list whole.
BAD_BODIES = [
    ({"ttl_seconds": 30}, "missing_fields"),
    ({"holder": "", "ttl_seconds": 30}, "missing_fields"),
    ({"holder": "   ", "ttl_seconds": 30}, "missing_fields"),
    ({"holder": 7, "ttl_seconds": 30}, "missing_fields"),
    ({"holder": "w" * 257, "ttl_seconds": 30}, "invalid_parameter"),
    ({"holder": "w1"}, "missing_fields"),
    ({"holder": "w1", "ttl_seconds": 0}, "invalid_parameter"),
    ({"holder": "w1", "ttl_seconds": 3601}, "invalid_parameter"),
    ({"holder": "w1", "ttl_seconds": "30"}, "invalid_parameter"),
    ({"holder": "w1", "ttl_seconds": True}, "invalid_parameter"),
    ({"holder": "w1", "ttl_seconds": 1.5}, "invalid_parameter"),
]
assert len(BAD_BODIES) == 11


@pytest.mark.parametrize("body, error", BAD_BODIES)
async def test_a_malformed_body_is_422_and_takes_nothing(client, store, body, error):
    resp = await client.post("/leases/respond", json=body)
    assert (resp.status_code, resp.json()["error"]) == (422, error)
    assert store.get_named_lease("respond") is None


async def test_the_boundaries_are_accepted(client):
    for ttl in (1, 3600):
        resp = await client.post(f"/leases/l{ttl}", json={"holder": "w" * 256, "ttl_seconds": ttl})
        assert resp.status_code == 200, ttl


class TestCaseLeaseClock:
    """A case lease's expiry is stored and compared as UTC text."""

    @staticmethod
    def _case(store: Store) -> None:
        store.put_case({"id": "c1", "kind": "approval_required", "priority": "P2",
                        "created_at": "2026-12-22T10:00:00+00:00", "underlying_verdict": "v1"})

    @staticmethod
    def _in_an_hour_at(offset_hours: int) -> str:
        zone = timezone(timedelta(hours=offset_hours))
        return (datetime.now(timezone.utc) + timedelta(hours=1)).astimezone(zone).isoformat()

    def test_a_west_of_utc_expiry_is_not_granted_twice(self, store):
        """An hour ahead, spelled at -05:00, read as text sorts before now
        in UTC: it was treated as expired and granted again."""
        self._case(store)
        expires = self._in_an_hour_at(-5)
        assert store.acquire_lease("c1", "alice", expires)
        assert not store.acquire_lease("c1", "bob", expires)
        case = store.get_case("c1")
        assert (case["state"], case["lease_holder"]) == ("leased", "alice")
        assert case["lease_expires_at"] == utc_key(expires)

    def test_an_east_of_utc_past_expiry_lapses(self, store):
        """An hour ago, spelled at +09:00, read as text sorts after now."""
        self._case(store)
        zone = timezone(timedelta(hours=9))
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).astimezone(zone).isoformat()
        conn = sqlite3.connect(store.path)
        conn.execute("UPDATE cases SET state = 'leased', lease_holder = 'alice',"
                     " lease_expires_at = ? WHERE id = 'c1'", (utc_key(past),))
        conn.commit()
        conn.close()
        assert store.get_case("c1")["state"] == "pending"
        assert store.acquire_lease("c1", "bob", self._in_an_hour_at(0))

    def test_a_pre_1_10_raw_expiry_is_rekeyed(self, tmp_path):
        path = tmp_path / "old.db"
        old = Store(path)
        self._case(old)
        old.close()
        raw = self._in_an_hour_at(-5)
        conn = sqlite3.connect(path)
        conn.execute("UPDATE cases SET state = 'leased', lease_holder = 'alice',"
                     " lease_expires_at = ? WHERE id = 'c1'", (raw,))
        conn.execute("UPDATE schema_meta SET value = '1.9.0' WHERE key = 'schema_version'")
        conn.commit()
        conn.close()
        reopened = Store(path)
        try:
            assert reopened.get_case("c1")["lease_expires_at"] == utc_key(raw)
            assert not reopened.acquire_lease("c1", "bob", self._in_an_hour_at(0))
        finally:
            reopened.close()

    async def test_the_route_refuses_the_second_holder(self, client, store):
        self._case(store)
        expires = self._in_an_hour_at(-5)
        first = await client.put("/cases/c1/lease", json={"holder": "alice", "expires_at": expires})
        second = await client.put("/cases/c1/lease", json={"holder": "bob", "expires_at": expires})
        assert (first.status_code, second.status_code) == (200, 409)

    def test_an_expiry_equal_to_now_has_lapsed_on_a_whole_second(self, store, monkeypatch):
        """now is keyed as the column is. A bare isoformat() drops the
        microseconds on a whole second, and "...00+00:00" sorts before
        "...00.000000+00:00", so a lease expiring this instant would hold."""
        frozen = datetime(2030, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return frozen

        self._case(store)
        conn = sqlite3.connect(store.path)
        conn.execute("UPDATE cases SET state = 'leased', lease_holder = 'alice',"
                     " lease_expires_at = ? WHERE id = 'c1'", (utc_key(frozen.isoformat()),))
        conn.commit()
        conn.close()
        monkeypatch.setattr(store_module, "datetime", Frozen)
        assert store.get_case("c1")["state"] == "pending"
        assert store.acquire_lease("c1", "bob", (frozen + timedelta(hours=1)).isoformat())


def test_predates_is_strict_at_its_floor():
    assert _predates("1.10.0", (1, 10, 0)) is False
    assert _predates("1.9.9", (1, 10, 0)) is True
    assert _predates("1.10.1", (1, 10, 0)) is False


# -- opensrm-s11x / opensrm-lvbw: the name's contract --


class TestLeaseName:
    """A lease name is at most 256 characters, as a holder is [opensrm-s11x],
    and has no "/" [opensrm-lvbw]: Starlette decodes %2F before routing, so
    /leases/a%2Fb reaches no route. common's client refuses such a name
    without a request (api_client.py INVALID_LEASE_NAME)."""

    @pytest.mark.parametrize("method", ["post", "get", "delete"])
    async def test_a_name_over_the_cap_is_422_on_every_route(self, client, store, method):
        name = "n" * 257
        kwargs = {"post": {"json": {"holder": "w1", "ttl_seconds": 30}},
                  "get": {}, "delete": {"params": {"holder": "w1"}}}[method]
        resp = await getattr(client, method)(f"/leases/{name}", **kwargs)
        assert resp.status_code == 422
        assert resp.json() == {"error": "invalid_parameter", "detail": {
            "param": "name", "message": "at most 256 characters"}}
        assert store.get_named_lease(name) is None

    async def test_a_name_at_the_cap_is_a_lease(self, client):
        name = "n" * 256
        resp = await client.post(f"/leases/{name}", json={"holder": "w1", "ttl_seconds": 30})
        assert (resp.status_code, resp.json()["name"]) == (200, name)

    async def test_a_name_with_a_slash_reaches_no_route(self, client):
        # What the spec's pattern states: the router's own 404, not not_found.
        resp = await client.post("/leases/a%2Fb", json={"holder": "w1", "ttl_seconds": 30})
        assert resp.status_code == 404
        assert resp.headers["content-type"].startswith("text/plain")

    def test_the_spec_states_both(self):
        from jsonschema import Draft202012Validator

        from nthlayer_core.openapi_spec import OPENAPI

        for method in ("post", "get", "delete"):
            (param,) = [p for p in OPENAPI["paths"]["/leases/{name}"][method]["parameters"]
                        if p["name"] == "name"]
            check = Draft202012Validator(param["schema"])
            assert check.is_valid("respond") and check.is_valid("n" * 256)
            assert not check.is_valid("a/b")
            assert not check.is_valid("n" * 257)
            assert not check.is_valid("")
