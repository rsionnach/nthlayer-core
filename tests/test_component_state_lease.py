"""A component_state save that names a lease is stored only while its holder
has that lease [opensrm-3fw1].

workers-module-leases.md, "Not covered": a workers process frozen for longer
than its module's lease can resume and finish a save it had begun, over the
new holder's state. Each state a lease can be in is made through the lease
calls themselves, or by moving its expiry into the past as time would.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
import structlog
from httpx import ASGITransport, AsyncClient

import nthlayer_core.store as store_module
from nthlayer_core.openapi_spec import OPENAPI
from nthlayer_core.server import app, set_store
from nthlayer_core.store import LeaseNotHeld, Store, utc_key

LEASE = "workers:respond"
MINE = "host-a/1f"
OTHER = "host-b/2e"
URL = "/component-state/respond"
OLD = {"cursor": 1}
NEW = {"cursor": 2}
NAMED = {"lease": LEASE, "holder": MINE}
# What core logs for a save it refuses, beside who holds the lease.
REFUSED = {"event": "component_state_lease_not_held", "log_level": "warning",
           "component": "respond", "lease": LEASE, "holder": MINE}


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


def _expire(store: Store, name: str) -> str:
    past = utc_key((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    store._get_conn().execute("UPDATE leases SET expires_at = ? WHERE name = ?", (past, name))
    return past


def _row(store: Store) -> dict:
    """The stored row whole, so a refused save that touched any column shows."""
    return dict(store._get_conn().execute(
        "SELECT * FROM component_state WHERE component = 'respond'").fetchone())


# -- The states a lease can be in when the save arrives.

def _taken(store):
    store.acquire_named_lease(LEASE, MINE, 30)


def _renewed(store):
    store.acquire_named_lease(LEASE, MINE, 30)
    store.acquire_named_lease(LEASE, MINE, 30)


def _taken_again_after_expiry(store):
    _taken(store)
    _expire(store, LEASE)
    _taken(store)


def _never_taken(store):
    pass


def _released(store):
    _taken(store)
    store.release_named_lease(LEASE, MINE)


def _expired(store):
    _taken(store)
    _expire(store, LEASE)


def _taken_over(store):
    _expired(store)
    store.acquire_named_lease(LEASE, OTHER, 30)


def _taken_over_then_released(store):
    _taken_over(store)
    store.release_named_lease(LEASE, OTHER)


def _taken_over_then_expired(store):
    _taken_over(store)
    _expire(store, LEASE)


def _only_another_lease(store):
    store.acquire_named_lease("workers:learn", MINE, 30)


def _expired_while_another_is_held(store):
    _expired(store)
    _only_another_lease(store)


def _taken_over_while_another_is_held(store):
    _taken_over(store)
    _only_another_lease(store)


HELD = [_taken, _renewed, _taken_again_after_expiry]
HELD_BY_NO_ONE = [_never_taken, _released, _expired, _taken_over_then_released,
                  _taken_over_then_expired, _only_another_lease,
                  _expired_while_another_is_held]


def _name(state) -> str:
    return state.__name__.strip("_")


class TestSave:
    @pytest.mark.parametrize("state", HELD, ids=_name)
    async def test_the_holder_s_save_is_stored(self, client, store, state):
        store.put_component_state("respond", OLD)
        state(store)
        r = await client.put(URL, params=NAMED, json=NEW)
        assert (r.status_code, r.json()) == (200, {"ok": True, "component": "respond"})
        assert store.get_component_state("respond") == {**NEW, "component": "respond"}

    @pytest.mark.parametrize("state", HELD_BY_NO_ONE, ids=_name)
    async def test_a_lease_no_one_holds_is_409_and_nothing_is_written(
            self, client, store, state):
        store.put_component_state("respond", OLD, recorded_by="first")
        before = _row(store)
        state(store)
        with structlog.testing.capture_logs() as logs:
            r = await client.put(URL, params=NAMED, json=NEW)
        assert r.status_code == 409
        assert r.json() == {"error": "lease_not_held", "detail": {
            "name": LEASE, "holder": None, "expires_at": None}}
        assert _row(store) == before
        assert logs == [REFUSED | {"held_by": None}]

    @pytest.mark.parametrize(
        "state", [_taken_over, _taken_over_while_another_is_held], ids=_name)
    async def test_a_lease_another_holds_is_409_naming_them(self, client, store, state):
        store.put_component_state("respond", OLD, recorded_by="first")
        before = _row(store)
        state(store)
        lease = store.get_named_lease(LEASE)
        with structlog.testing.capture_logs() as logs:
            r = await client.put(URL, params=NAMED, json=NEW)
        assert r.status_code == 409
        assert r.json() == {"error": "lease_not_held", "detail": {
            "name": LEASE, "holder": OTHER, "expires_at": lease["expires_at"]}}
        assert _row(store) == before
        assert store.get_named_lease(LEASE) == lease
        assert logs == [REFUSED | {"held_by": OTHER}]

    @pytest.mark.parametrize("holder", ["host-a/2e", "HOST-A/1F", MINE + " ", "host-a"])
    async def test_a_holder_is_the_whole_id_as_sent(self, client, store, holder):
        """workers names itself <instance>/<random>: two processes on one
        host share the first half."""
        _taken(store)
        r = await client.put(URL, params={"lease": LEASE, "holder": holder}, json=NEW)
        assert (r.status_code, r.json()["detail"]["holder"]) == (409, MINE)
        assert store.get_component_state("respond") is None

    @pytest.mark.parametrize("name", [
        LEASE + " ", " " + LEASE, LEASE.upper(), "workers:respond2", "workers:"])
    async def test_a_lease_is_the_whole_name_as_sent(self, client, store, name):
        """POST /leases/{name} keeps each of these apart from LEASE."""
        _taken(store)
        r = await client.put(URL, params={"lease": name, "holder": MINE}, json=NEW)
        assert r.status_code == 409
        assert r.json()["detail"] == {"name": name, "holder": None, "expires_at": None}
        assert store.get_component_state("respond") is None
        store.acquire_named_lease(name, MINE, 30)
        r = await client.put(URL, params={"lease": name, "holder": MINE}, json=NEW)
        assert r.status_code == 200

    async def test_any_component_under_any_lease(self, client, store):
        """Core does not tie a component's name to a lease's."""
        params = {"lease": "nightly", "holder": MINE}
        assert (await client.put("/component-state/x", params=params, json=NEW)).status_code == 409
        assert store.get_component_state("x") is None
        store.acquire_named_lease("nightly", MINE, 30)
        assert (await client.put("/component-state/x", params=params, json=NEW)).status_code == 200
        assert store.get_component_state("x") == {**NEW, "component": "x"}

    async def test_who_saved_is_recorded_as_ever(self, client, store):
        _taken(store)
        assert (await client.put(URL, params=NAMED, json=NEW)).status_code == 200
        assert _row(store)["recorded_by"] == "anonymous"

    async def test_the_new_holder_saves_and_the_old_one_still_cannot(self, client, store):
        _taken_over(store)
        r = await client.put(URL, params={"lease": LEASE, "holder": OTHER}, json=NEW)
        assert r.status_code == 200
        assert (await client.put(URL, params=NAMED, json=OLD)).status_code == 409
        assert store.get_component_state("respond") == {**NEW, "component": "respond"}

    async def test_a_save_does_not_renew_the_lease(self, client, store):
        _taken(store)
        before = store.get_named_lease(LEASE)
        assert (await client.put(URL, params=NAMED, json=NEW)).status_code == 200
        assert store.get_named_lease(LEASE) == before

    @pytest.mark.parametrize("state", [_never_taken, _taken_over], ids=_name)
    async def test_a_save_that_names_no_lease_is_stored_as_before(self, client, store, state):
        """workers before it names one, and an operator's repair by hand."""
        state(store)
        assert (await client.put(URL, json=NEW)).status_code == 200
        assert store.get_component_state("respond") == {**NEW, "component": "respond"}

    async def test_the_state_itself_is_judged_first(self, client, store):
        """A body core could never store is 422 whoever holds the lease."""
        _taken_over(store)
        r = await client.put(URL, params=NAMED, json={"component": "respond"})
        assert (r.status_code, r.json()["error"]) == (422, "reserved_key")


class TestParameters:
    @pytest.mark.parametrize("params, missing", [
        ({"lease": LEASE}, "holder"),
        ({"lease": LEASE, "holder": ""}, "holder"),
        ({"lease": LEASE, "holder": "  "}, "holder"),
        ({"holder": MINE}, "lease"),
        ({"lease": "", "holder": MINE}, "lease"),
        ({"lease": "  ", "holder": MINE}, "lease"),
    ])
    async def test_half_a_claim_is_422_never_an_unchecked_save(
            self, client, store, params, missing):
        _taken(store)
        r = await client.put(URL, params=params, json=NEW)
        assert r.status_code == 422
        assert r.json() == {"error": "missing_fields", "detail": {"fields": [missing]}}
        assert store.get_component_state("respond") is None

    async def test_both_blank_is_422_too(self, client, store):
        r = await client.put(URL, params={"lease": "", "holder": ""}, json=NEW)
        assert (r.status_code, r.json()["error"]) == (422, "missing_fields")
        assert store.get_component_state("respond") is None

    @pytest.mark.parametrize("param", ["lease", "holder"])
    async def test_over_256_characters_is_422(self, client, store, param):
        r = await client.put(URL, params={**NAMED, param: "x" * 257}, json=NEW)
        assert r.status_code == 422
        assert r.json()["error"] == "invalid_parameter"
        assert r.json()["detail"]["param"] == param
        assert store.get_component_state("respond") is None

    async def test_256_characters_is_a_lease(self, client, store):
        name, holder = "n" * 256, "h" * 256
        store.acquire_named_lease(name, holder, 30)
        r = await client.put(URL, params={"lease": name, "holder": holder}, json=NEW)
        assert r.status_code == 200

    def test_the_spec_states_them(self):
        op = OPENAPI["paths"]["/component-state/{component}"]["put"]
        params = {p["name"]: p for p in op["parameters"]}
        for name in ("lease", "holder"):
            assert params[name]["in"] == "query"
            assert params[name]["required"] is False
            assert params[name]["schema"]["maxLength"] == 256
        assert "409" in op["responses"]


class TestDecidedInTheWriteTransaction:
    """The lease and the clock are read under the write lock. Read before it,
    a save that waited for the lock would be judged on a lease since lost."""

    @staticmethod
    def _save_while_locked(store: Store, during) -> list:
        """Start the save while another connection holds the write lock, run
        ``during(conn)`` on that connection, then let the save go on."""
        other = sqlite3.connect(store.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        waiting = threading.Event()
        outcome: list = []

        def save():
            store._get_conn().set_trace_callback(
                lambda sql: waiting.set() if sql.startswith("BEGIN") else None)
            try:
                outcome.append(store.put_component_state(
                    "respond", NEW, lease=(LEASE, MINE)))
            except LeaseNotHeld as e:
                outcome.append(e)

        thread = threading.Thread(target=save)
        thread.start()
        try:
            assert waiting.wait(10)
            during(other)
        finally:
            other.execute("COMMIT")
            other.close()
            thread.join(30)
        assert not thread.is_alive()
        return outcome

    def test_a_takeover_committed_while_it_waited(self, store):
        _taken(store)
        (result,) = self._save_while_locked(store, lambda conn: conn.execute(
            "UPDATE leases SET holder = ? WHERE name = ?", (OTHER, LEASE)))
        assert isinstance(result, LeaseNotHeld)
        assert result.current["holder"] == OTHER
        assert store.get_component_state("respond") is None

    def test_an_expiry_that_passed_while_it_waited(self, store):
        store.acquire_named_lease(LEASE, MINE, 1)
        (result,) = self._save_while_locked(store, lambda _conn: time.sleep(1.2))
        assert isinstance(result, LeaseNotHeld)
        assert result.current is None
        assert store.get_component_state("respond") is None

    def test_and_a_lease_still_held_after_the_wait_is_enough(self, store):
        _taken(store)
        (result,) = self._save_while_locked(store, lambda _conn: None)
        assert result == len(b'{"cursor": 2}')


@pytest.mark.parametrize("ahead, stored", [(0, False), (1, True)])
def test_a_lease_has_lapsed_at_its_expiry_instant(store, monkeypatch, ahead, stored):
    """As for acquire, release and GET /leases: live while expires_at > now."""
    _taken(store)
    expires = datetime.fromisoformat(store.get_named_lease(LEASE)["expires_at"])
    now = utc_key((expires - timedelta(microseconds=ahead)).isoformat())
    monkeypatch.setattr(store_module, "_now_key", lambda: now)
    if stored:
        store.put_component_state("respond", NEW, lease=(LEASE, MINE))
    else:
        with pytest.raises(LeaseNotHeld):
            store.put_component_state("respond", NEW, lease=(LEASE, MINE))
    assert (store.get_component_state("respond") is not None) is stored


@pytest.mark.parametrize("body", [
    json.dumps(NEW), "{}", '{"component": "respond"}', "[]", "null", "{", "",
    '{"cursor": NaN}', '{"cursor": "\\ud800"}', '{"a":' * 513 + "1" + "}" * 513,
], ids=["stored", "empty-state", "reserved-key", "list", "null", "cut-off", "no-body", "nan",
        "surrogate", "too-deep"])
async def test_a_save_under_its_lease_is_otherwise_the_same_save(client, store, body):
    """Same answer, same log, same state stored as the one that names none."""
    _taken(store)
    seen = []
    for params in ({}, NAMED):
        store.put_component_state("respond", OLD)
        with structlog.testing.capture_logs() as logs:
            r = await client.put(URL, params=params, content=body)
        seen.append((r.status_code, r.json(), logs, _row(store)))
    assert seen[0] == seen[1]


@pytest.mark.parametrize("params", [{}, NAMED], ids=["no-lease", "lease"])
@pytest.mark.parametrize("error", [sqlite3.OperationalError, sqlite3.DatabaseError, RuntimeError])
async def test_a_store_failure_is_core_s_own_500(client, store, monkeypatch, error, params):
    def boom(*_args, **_kwargs):
        raise error("UNDISCLOSED")

    monkeypatch.setattr(store, "put_component_state", boom)
    with structlog.testing.capture_logs() as logs:
        r = await client.put(URL, params=params, json=NEW)
    assert [(e["event"], e["handler"], e["component"]) for e in logs] == [
        ("core_store_error", "put_component_state", "respond")]
    assert r.status_code == 500
    assert r.json() == {"error": "internal_error", "detail": {"message": "store operation failed"}}
