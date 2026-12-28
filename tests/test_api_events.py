"""GET /events, the change feed's route [opensrm-8fn6].

Decision workers-event-triggered-reconcilers.md item 1:
``GET /events?after=<seq>&kinds=<...>&wait=<s>`` returns the rows after
``seq`` in order, long-polling up to ``wait`` seconds when there are none.
These pin the cursor (``next``), the filters, the 422s, and that a long-poll
answers as soon as a write lands rather than at its deadline. Also
``include=record`` and GET /assessments/{id}, the ways to read what an
assessment row names [opensrm-ppv4y].
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import Judgment, Outcome, Producer, Subject, Verdict
from nthlayer_common.verdicts.serialise import to_dict
from structlog.testing import capture_logs

import nthlayer_core.server as server
from nthlayer_core.server import LIMIT_CAP, app, set_store
from nthlayer_core.store import Store

T0 = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)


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


def _verdict(vid: str) -> dict:
    return to_dict(Verdict(
        id=vid, version=1, timestamp=T0,
        producer=Producer(system="respond"),
        subject=Subject(type="triage", ref="checkout", summary="error rate up", service="checkout"),
        judgment=Judgment(action="flag", confidence=0.9),
        outcome=Outcome(status="pending"),
        verdict_type="triage",
        service="checkout",
    ))


def _snapshot(aid: str) -> dict:
    return {"id": aid, "service": "checkout", "kind": "correlation_snapshot",
            "created_at": T0.isoformat(), "data": {"parent_ids": []}}


def _case(cid: str) -> dict:
    return {"id": cid, "kind": "approval_required", "priority": "P2",
            "created_at": T0.isoformat(), "underlying_verdict": "v1"}


def _ids(body: dict) -> list[str]:
    return [e["id"] for e in body["events"]]


class TestReading:
    async def test_rows_after_the_cursor_and_next(self, client, store):
        store.put_verdict(_verdict("v1"))
        store.put_assessment(_snapshot("a1"))
        store.put_case(_case("c1"))
        body = (await client.get("/events")).json()
        assert _ids(body) == ["v1", "a1", "c1"]
        assert body["next"] == 3
        assert body["events"][0] == {**body["events"][0], "seq": 1, "kind": "verdict", "op": "created"}
        again = (await client.get("/events", params={"after": 1})).json()
        assert (_ids(again), again["next"]) == (["a1", "c1"], 3)

    async def test_no_rows_keeps_the_cursor(self, client, store):
        store.put_verdict(_verdict("v1"))
        assert (await client.get("/events", params={"after": 1})).json() == {
            "events": [], "next": 1, "last_seq": 1}
        assert (await client.get("/events", params={"after": 9})).json() == {
            "events": [], "next": 9, "last_seq": 1}

    async def test_kinds_repeated_or_comma_separated(self, client, store):
        store.put_verdict(_verdict("v1"))
        store.put_assessment(_snapshot("a1"))
        store.put_case(_case("c1"))
        comma = (await client.get("/events", params={"kinds": "case,verdict"})).json()
        repeated = (await client.get("/events", params=[("kinds", "case"), ("kinds", "verdict")])).json()
        assert _ids(comma) == _ids(repeated) == ["v1", "c1"]

    async def test_limit_pages_by_next(self, client, store):
        for i in range(5):
            store.put_verdict(_verdict(f"v{i}"))
        first = (await client.get("/events", params={"limit": 2})).json()
        second = (await client.get("/events", params={"limit": 2, "after": first["next"]})).json()
        assert (_ids(first), _ids(second)) == (["v0", "v1"], ["v2", "v3"])

    async def test_a_case_lease_is_an_updated_row(self, client, store):
        assert (await client.post("/cases", json=_case("c1"))).status_code == 201
        lease = {"holder": "alice", "expires_at": "2999-01-01T00:00:00+00:00"}
        assert (await client.put("/cases/c1/lease", json=lease)).status_code == 200
        body = (await client.get("/events")).json()
        assert [(e["id"], e["op"]) for e in body["events"]] == [("c1", "created"), ("c1", "updated")]


# Each malformed parameter, by name; the guard keeps the list from going empty.
INVALID = [
    ({"after": "-1"}, "after"),
    ({"after": "x"}, "after"),
    ({"after": str(2**63)}, "after"),
    ({"limit": "0"}, "limit"),
    ({"limit": "x"}, "limit"),
    ({"wait": "-1"}, "wait"),
    ({"wait": "x"}, "wait"),
    ({"kinds": "change"}, "kinds"),
    ({"kinds": ","}, "kinds"),
    ({"include": "records"}, "include"),
    ({"include": ""}, "include"),
    ({"include": "record,case"}, "include"),
]
assert len(INVALID) == 12


@pytest.mark.parametrize("params, param", INVALID)
async def test_a_malformed_parameter_is_422(client, params, param):
    resp = await client.get("/events", params=params)
    assert resp.status_code == 422
    assert resp.json()["error"] == "invalid_parameter"
    assert resp.json()["detail"]["param"] == param


class TestLongPoll:
    async def test_answers_at_once_when_rows_exist(self, client, store):
        store.put_verdict(_verdict("v1"))
        started = time.monotonic()
        body = (await client.get("/events", params={"wait": 30})).json()
        assert _ids(body) == ["v1"]
        assert time.monotonic() - started < 1

    async def test_a_write_wakes_a_waiting_call(self, client, store, monkeypatch):
        # A poll interval longer than the test, so only the waker can answer it.
        monkeypatch.setattr(server, "EVENTS_POLL_SECONDS", 30.0)

        async def write_soon():
            await asyncio.sleep(0.2)
            store.put_verdict(_verdict("v1"))

        started = time.monotonic()
        resp, _ = await asyncio.gather(client.get("/events", params={"wait": 10}), write_soon())
        assert _ids(resp.json()) == ["v1"]
        assert time.monotonic() - started < 5

    async def test_a_write_of_another_kind_does_not_answer_a_filtered_wait(self, client, store):
        async def write_soon():
            await asyncio.sleep(0.1)
            store.put_assessment(_snapshot("a1"))
            await asyncio.sleep(0.3)
            store.put_verdict(_verdict("v1"))

        resp, _ = await asyncio.gather(
            client.get("/events", params={"wait": 10, "kinds": "verdict"}), write_soon())
        assert (_ids(resp.json()), resp.json()["next"]) == (["v1"], 2)

    async def test_the_wait_runs_out_empty(self, client, store):
        store.put_verdict(_verdict("v1"))
        started = time.monotonic()
        body = (await client.get("/events", params={"after": 1, "wait": 1})).json()
        assert body == {"events": [], "next": 1, "last_seq": 1}
        assert 0.9 <= time.monotonic() - started < 5

    async def test_a_write_by_another_store_is_seen_by_polling(self, client, store, monkeypatch):
        """The waker hears this process's Store only; a write by another
        connection to the file is picked up by the poll."""
        monkeypatch.setattr(server, "EVENTS_POLL_SECONDS", 0.1)
        other = Store(store.path)

        async def write_soon():
            await asyncio.sleep(0.2)
            other.put_verdict(_verdict("v1"))

        try:
            started = time.monotonic()
            resp, _ = await asyncio.gather(client.get("/events", params={"wait": 10}), write_soon())
            assert _ids(resp.json()) == ["v1"]
            assert time.monotonic() - started < 5
        finally:
            other.close()

    async def test_wait_above_the_cap_is_clamped(self, client, store, monkeypatch):
        monkeypatch.setattr(server, "EVENTS_WAIT_CAP", 1)
        store.put_verdict(_verdict("v1"))
        # Bounded, so an unclamped wait fails here rather than hanging.
        resp = await asyncio.wait_for(
            client.get("/events", params={"after": 1, "wait": 999}), timeout=5)
        assert resp.json() == {"events": [], "next": 1, "last_seq": 1}


async def test_long_polls_attach_one_listener_per_store(client, store):
    """Every waiting call goes through attach; the store keeps one listener."""
    before = len(store._event_listeners)
    for _ in range(3):
        await client.get("/events", params={"wait": 1, "after": 0})
    assert len(store._event_listeners) == before + 1


async def test_limit_above_the_cap_is_clamped(client, store):
    conn = store._get_conn()
    conn.executemany(
        "INSERT INTO events (kind, record_id, op, at) VALUES ('verdict', ?, 'created', ?)",
        [(f"v{i}", T0.isoformat()) for i in range(server.LIMIT_CAP + 1)],
    )
    body = (await client.get("/events", params={"limit": 5000})).json()
    assert len(body["events"]) == server.LIMIT_CAP == 1000
    assert body["next"] == 1000


def test_a_waiter_on_a_closed_loop_does_not_break_notify():
    waiters = server._FeedWaiters()
    closed = asyncio.new_event_loop()
    closed.close()
    waiters._waiters.add((closed, asyncio.Event()))
    waiters.notify()  # raises RuntimeError without the guard


# -- opensrm-s11x: a cursor ahead of the feed --


class TestLastSeq:
    """Every answer carries ``last_seq``, the newest seq assigned, so a
    consumer whose cursor is past it (a store restored from a backup) can
    tell that from being caught up [opensrm-s11x]."""

    async def test_it_is_the_newest_seq_of_any_kind(self, client, store):
        store.put_verdict(_verdict("v1"))
        store.put_case(_case("c1"))
        body = (await client.get("/events", params={"kinds": "verdict"})).json()
        assert (_ids(body), body["next"], body["last_seq"]) == (["v1"], 1, 2)

    async def test_an_empty_feed_is_zero(self, client):
        assert (await client.get("/events")).json() == {"events": [], "next": 0, "last_seq": 0}

    async def test_a_cursor_ahead_does_not_wait(self, client, store):
        store.put_verdict(_verdict("v1"))
        started = time.monotonic()
        body = (await client.get("/events", params={"after": 5, "wait": 10})).json()
        assert body == {"events": [], "next": 5, "last_seq": 1}
        assert time.monotonic() - started < 2

    async def test_a_cursor_at_the_end_still_waits(self, client, store):
        store.put_verdict(_verdict("v1"))
        started = time.monotonic()
        body = (await client.get("/events", params={"after": 1, "wait": 1})).json()
        assert body["last_seq"] == 1
        assert time.monotonic() - started >= 0.9


class TestRecords:
    """``include=record`` [opensrm-ppv4y]."""

    async def _events(self, client, **params) -> list[dict]:
        resp = await client.get("/events", params={"include": "record", **params})
        assert resp.status_code == 200
        return resp.json()["events"]

    async def test_each_row_has_what_its_own_route_returns(self, client):
        """In feed order, whatever the order of the kinds, and a verdict with
        the outcome in effect."""
        for path, body in (("/cases", _case("c1")), ("/verdicts", _verdict("v1")),
                           ("/assessments", _snapshot("a2")), ("/verdicts", _verdict("v2")),
                           ("/assessments", _snapshot("a1"))):
            assert (await client.post(path, json=body)).status_code == 201
        outcome = {"outcome_status": "confirmed"}
        assert (await client.post("/verdicts/v1/outcome", json=outcome)).status_code < 300

        rows = await self._events(client)
        assert [r["id"] for r in rows[:5]] == ["c1", "v1", "a2", "v2", "a1"]
        assert len(rows) == 6  # and the outcome's own verdict
        paths = {"verdict": "verdicts", "assessment": "assessments", "case": "cases"}
        for row in rows:
            own = await client.get(f"/{paths[row['kind']]}/{row['id']}")
            assert own.status_code == 200
            assert row["record"] == own.json()
        assert rows[1]["record"]["outcome"]["status"] == "confirmed"

    async def test_every_row_of_one_record_has_it_as_it_is_now(self, client):
        assert (await client.post("/cases", json=_case("c1"))).status_code == 201
        lease = {"holder": "alice", "expires_at": "2999-01-01T00:00:00+00:00"}
        assert (await client.put("/cases/c1/lease", json=lease)).status_code == 200
        now = (await client.get("/cases/c1")).json()
        assert now["lease_holder"] == "alice"
        rows = await self._events(client)
        assert [(r["op"], r["record"]) for r in rows] == [("created", now), ("updated", now)]

    async def test_an_expired_lease_is_not_shown_as_held(self, client, store):
        store.put_case(_case("c1"))
        with store.write_transaction() as conn:
            conn.execute("UPDATE cases SET state = 'leased', lease_holder = 'alice', "
                         "lease_expires_at = '2020-01-01T00:00:00.000000+00:00'")
        (row,) = await self._events(client)
        assert (row["record"]["state"], row["record"]["lease_holder"]) == ("pending", None)

    async def test_only_when_asked(self, client, store):
        store.put_assessment(_snapshot("a1"))
        (row,) = (await client.get("/events")).json()["events"]
        assert set(row) == {"seq", "kind", "id", "op", "at"}

    async def test_the_same_id_in_two_kinds(self, client, store):
        store.put_verdict(_verdict("x"))
        store.put_assessment(_snapshot("x"))
        rows = await self._events(client)
        assert [r["record"].get("kind") for r in rows] == [None, "correlation_snapshot"]

    async def test_a_record_that_is_gone_is_null(self, client, store):
        store.put_assessment(_snapshot("a1"))
        store.put_assessment(_snapshot("a2"))
        with store.write_transaction() as conn:
            conn.execute("DELETE FROM assessments WHERE id = 'a1'")
        rows = await self._events(client)
        assert [(r["id"], r["record"] and r["record"]["id"]) for r in rows] == [
            ("a1", None), ("a2", "a2")]

    async def test_one_that_json_cannot_carry_costs_no_other(self, client, store):
        """Core stores both today (opensrm-68mwp); a page they are on must
        still be readable, or its reader never gets past them."""
        for i, bad in enumerate(("\ud800", float("nan"))):
            store.put_assessment({**_snapshot(f"bad{i}"), "data": {"x": bad}})
        store.put_assessment(_snapshot("good"))
        with capture_logs() as logs:
            rows = await self._events(client)
        assert [r["record"] and r["record"]["id"] for r in rows] == [None, None, "good"]
        assert [(e["seq"], e["kind"], e["id"]) for e in logs
                if e["event"] == "core_feed_record_unsendable"] == [
            (1, "assessment", "bad0"), (2, "assessment", "bad1")]

    async def test_a_kind_this_core_does_not_know_is_null(self, client, store):
        """Written by a newer core, before a rollback."""
        with store.write_transaction() as conn:
            conn.execute("INSERT INTO events (kind, record_id, op, at) "
                         "VALUES ('change', 'a1', 'created', ?)", (T0.isoformat(),))
        store.put_assessment(_snapshot("a1"))
        rows = await self._events(client)
        assert [(r["kind"], r["record"] and r["record"]["id"]) for r in rows] == [
            ("change", None), ("assessment", "a1")]

    async def test_a_waiting_call_gets_the_record_too(self, client, store):
        waiting = asyncio.create_task(self._events(client, wait=10))
        await asyncio.sleep(0.05)
        store.put_assessment(_snapshot("a1"))
        (row,) = await asyncio.wait_for(waiting, 5)
        assert row["record"] == _snapshot("a1")

    async def test_a_full_page(self, client, store):
        for i in range(LIMIT_CAP):
            store.put_assessment(_snapshot(f"a{i}"))
        rows = await self._events(client, limit=LIMIT_CAP)
        assert [r["record"]["id"] for r in rows] == [f"a{i}" for i in range(LIMIT_CAP)]


class TestAssessmentById:
    async def test_it_is_the_stored_assessment(self, client, store):
        store.put_assessment(_snapshot("a1"))
        store.put_assessment(_snapshot("a2"))
        resp = await client.get("/assessments/a1")
        assert (resp.status_code, resp.json()) == (200, _snapshot("a1"))

    async def test_an_unknown_id_is_404(self, client):
        resp = await client.get("/assessments/nope")
        assert (resp.status_code, resp.json()) == (
            404, {"error": "not_found", "detail": {"id": "nope"}})

    async def test_one_that_cannot_be_sent_is_core_s_own_error(self, client, store):
        store.put_assessment({**_snapshot("a1"), "data": {"x": float("nan")}})
        with capture_logs() as logs:
            resp = await client.get("/assessments/a1")
        assert (resp.status_code, resp.json()["error"]) == (500, "internal_error")
        assert [(e["handler"], e["assessment_id"]) for e in logs
                if e["event"] == "core_store_error"] == [("get_assessment", "a1")]
