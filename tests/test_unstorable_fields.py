"""A verdict field its row cannot take is refused, by name [opensrm-jm60b].

POST /verdicts copies ``service``, ``pipeline_latency_ms`` and ``chain_depth``
into columns and indexes ``parent_ids``; POST /verdicts/{id}/outcome takes an
``id`` and a ``pipeline_latency_ms`` for the child. SQLite holds no object, no
array and no integer past 64 bits, so each was a 500. Types come from the
OpenAPI contract (_openapi/paths_verdicts.py); the bounds are SQLite's own
(https://www.sqlite.org/datatype3.html, INTEGER up to 8 bytes, signed).
"""

import sqlite3
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient

from nthlayer_core.server import app, set_store
from nthlayer_core.store import Store

INT_MIN, INT_MAX = -(2**63), 2**63 - 1

STRUCTURES = [[], [1], {}, {"ms": 5}]
TOO_BIG = [INT_MAX + 1, INT_MIN - 1, 10**30]
COLUMNS = ["service", "pipeline_latency_ms", "chain_depth"]
UNSTORABLE = ([(v, "must not be an object or array") for v in STRUCTURES]
              + [(v, "is an integer beyond 64 bits") for v in TOO_BIG])
assert STRUCTURES
assert TOO_BIG
assert UNSTORABLE


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    set_store(s)
    yield s
    s.close()
    set_store(None)


@pytest.fixture
async def client(store):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _verdict(verdict_id="v1", **fields):
    return {"id": verdict_id, "type": "evaluation", "service": "checkout",
            "created_at": datetime.now(timezone.utc).isoformat(), **fields}


def _envelope(record):
    return {"specversion": "1.0", "id": "e1", "source": "nthlayer-measure",
            "type": "nthlayer.verdict", "data": record}


class TestPostVerdict:
    @pytest.mark.parametrize("field", COLUMNS)
    @pytest.mark.parametrize("value", STRUCTURES)
    async def test_a_structure_is_refused(self, client, store, field, value):
        resp = await client.post("/verdicts", json=_verdict(**{field: value}))
        assert (resp.status_code, resp.json()) == (422, {
            "error": "verdict_invalid",
            "detail": {"fields": [field], "message": f"{field} must not be an object or array"},
            "envelope_version": None})
        assert store.last_seq() == 0

    @pytest.mark.parametrize("field", COLUMNS)
    @pytest.mark.parametrize("value", TOO_BIG)
    async def test_an_integer_past_64_bits_is_refused(self, client, store, field, value):
        resp = await client.post("/verdicts", json=_verdict(**{field: value}))
        assert (resp.status_code, resp.json()) == (422, {
            "error": "verdict_invalid",
            "detail": {"fields": [field], "message": f"{field} is an integer beyond 64 bits"},
            "envelope_version": None})
        assert store.last_seq() == 0

    @pytest.mark.parametrize("field", COLUMNS)
    @pytest.mark.parametrize("value", [INT_MIN, INT_MAX, 5.5, 1e300, "text", None])
    async def test_what_a_column_takes_is_kept_as_sent(self, client, field, value):
        """Whether it is the right type is opensrm-8qnc's to enforce."""
        assert (await client.post("/verdicts", json=_verdict(**{field: value}))).status_code == 201
        assert (await client.get("/verdicts/v1")).json()[field] == value

    @pytest.mark.parametrize("value", ["v0", "", {}, {"v0": 1}, 7, True])
    async def test_parent_ids_that_are_not_a_list_are_refused(self, client, store, value):
        """A string or object was indexed letter by letter, or key by key."""
        resp = await client.post("/verdicts", json=_verdict(parent_ids=value))
        assert (resp.status_code, resp.json()) == (422, {
            "error": "verdict_invalid",
            "detail": {"fields": ["parent_ids"], "message": "parent_ids must be a list"},
            "envelope_version": None})
        assert store.last_seq() == 0

    @pytest.mark.parametrize(("entry", "why"), [
        (None, "must not be null"),
        (["v0"], "must not be an object or array"),
        ({}, "must not be an object or array"),
        (INT_MAX + 1, "is an integer beyond 64 bits"),
    ])
    async def test_a_parent_id_the_index_cannot_hold_is_refused(self, client, store, entry, why):
        for index, parent_ids in enumerate(([entry, "v0", "v2"], ["v0", entry, "v2"], ["v0", "v2", entry])):
            resp = await client.post("/verdicts", json=_verdict(parent_ids=parent_ids))
            assert (resp.status_code, resp.json()) == (422, {
                "error": "verdict_invalid",
                "detail": {"fields": ["parent_ids"], "message": f"parent_ids[{index}] {why}"},
                "envelope_version": None})
            assert store.last_seq() == 0

    async def test_null_parent_ids_is_a_root(self, client):
        """The contract: "null/absent on roots"."""
        assert (await client.post("/verdicts", json=_verdict(parent_ids=None))).status_code == 201
        assert (await client.get("/verdicts/v1")).json()["parent_ids"] is None
        assert (await client.get("/verdicts/v1/ancestors")).json() == []

    async def test_a_list_of_parents_is_indexed(self, client):
        for verdict in (_verdict("a"), _verdict("b"), _verdict(parent_ids=["a", "b"])):
            assert (await client.post("/verdicts", json=verdict)).status_code == 201
        ancestors = (await client.get("/verdicts/v1/ancestors")).json()
        assert {v["id"] for v in ancestors} == {"a", "b"}

    @pytest.mark.parametrize(("sent", "row"), [
        ({"pipeline_latency_ms": 7, "chain_depth": 3, "parent_ids": ["a", "b"]},
         ("checkout", 7, 3, '["a", "b"]')),
        ({"service": None, "parent_ids": None}, (None, None, 0, "[]")),
        ({"parent_ids": []}, ("checkout", None, 0, "[]")),
    ])
    async def test_the_row_holds_what_was_sent(self, client, store, sent, row):
        assert (await client.post("/verdicts", json=_verdict(**sent))).status_code == 201
        with store.write_transaction() as conn:
            assert tuple(conn.execute(
                "SELECT service, pipeline_latency_ms, chain_depth, parent_ids "
                "FROM verdicts WHERE id = 'v1'").fetchone()) == row

    async def test_an_envelope_says_it_was_one(self, client):
        resp = await client.post("/verdicts", json=_envelope(_verdict(chain_depth=[])))
        assert resp.status_code == 422
        assert resp.json()["envelope_version"] == "1.0"


class TestPostOutcome:
    @pytest.mark.parametrize("value", [*STRUCTURES, "5", "", True, False])
    async def test_a_latency_that_is_not_a_number_is_refused(self, client, store, value):
        store.put_verdict(_verdict())
        resp = await client.post("/verdicts/v1/outcome", json={"pipeline_latency_ms": value})
        assert (resp.status_code, resp.json()) == (422, {
            "error": "invalid_json", "detail": {
                "fields": ["pipeline_latency_ms"],
                "message": "pipeline_latency_ms must be a number"}})
        assert store.last_seq() == 1

    @pytest.mark.parametrize("value", TOO_BIG)
    async def test_a_latency_past_64_bits_is_refused(self, client, store, value):
        store.put_verdict(_verdict())
        resp = await client.post("/verdicts/v1/outcome", json={"pipeline_latency_ms": value})
        assert (resp.status_code, resp.json()) == (422, {
            "error": "invalid_json", "detail": {
                "fields": ["pipeline_latency_ms"],
                "message": "pipeline_latency_ms is an integer beyond 64 bits"}})
        assert store.last_seq() == 1

    @pytest.mark.parametrize("value", [0, 5, 5.5, INT_MAX, None])
    async def test_a_number_or_null_is_kept(self, client, store, value):
        store.put_verdict(_verdict())
        resp = await client.post("/verdicts/v1/outcome", json={"pipeline_latency_ms": value})
        assert resp.status_code == 201
        assert (await client.get("/verdicts/out-v1")).json()["pipeline_latency_ms"] == value

    @pytest.mark.parametrize(("value", "why"), UNSTORABLE)
    async def test_an_id_the_row_cannot_take_is_refused(self, client, store, value, why):
        store.put_verdict(_verdict())
        resp = await client.post("/verdicts/v1/outcome", json={"id": value})
        assert (resp.status_code, resp.json()) == (422, {
            "error": "invalid_json",
            "detail": {"fields": ["id"], "message": f"id {why}"}})
        assert store.last_seq() == 1

    @pytest.mark.parametrize("value", [None, "", "  "])
    async def test_a_null_or_blank_id_is_one_not_sent(self, client, store, value):
        """Null was 409 duplicate, which learn and respond read as already
        written, with nothing written; blank stored a child no path can
        address."""
        store.put_verdict(_verdict())
        resp = await client.post("/verdicts/v1/outcome", json={"id": value})
        assert (resp.status_code, resp.json()) == (201, {"id": "out-v1"})
        assert (await client.get("/verdicts/out-v1")).json()["id"] == "out-v1"

    @pytest.mark.parametrize("value", ["mine", " mine ", 0, 7, False])
    async def test_any_other_id_is_kept_as_sent(self, client, store, value):
        store.put_verdict(_verdict())
        resp = await client.post("/verdicts/v1/outcome", json={"id": value})
        assert (resp.status_code, resp.json()) == (201, {"id": value})

    async def test_an_unknown_verdict_is_404_whatever_the_body(self, client):
        resp = await client.post("/verdicts/nope/outcome", content=b"not json")
        assert (resp.status_code, resp.json()) == (
            404, {"error": "not_found", "detail": {"id": "nope"}})

    async def test_a_failed_write_is_a_500_that_says_nothing_of_the_store(
            self, client, store, monkeypatch):
        def fail(*args):
            raise sqlite3.OperationalError("disk I/O error")
        store.put_verdict(_verdict())
        monkeypatch.setattr(store, "record_outcome", fail)
        resp = await client.post("/verdicts/v1/outcome", json={})
        assert (resp.status_code, resp.json()) == (500, {
            "error": "internal_error", "detail": {"message": "store operation failed"}})


class TestChildDepth:
    """A stored depth that is no depth must not stop the verdict's outcome."""

    @pytest.mark.parametrize(("stored", "child"), [
        (0, 1), (2, 3), (None, 1), (INT_MAX - 1, INT_MAX),
        (INT_MAX, 1), (-1, 1), ("2", 1), (2.5, 1), (True, 1),
    ])
    @pytest.mark.parametrize("route", ["outcome", "override"])
    async def test_depth_of_a_child(self, client, store, stored, child, route):
        assert (await client.post("/verdicts", json=_verdict(chain_depth=stored))).status_code == 201
        body, child_id, status = {
            "outcome": ({}, "out-v1", 201),
            "override": ({"decision_id": "v1", "service": "checkout", "corrected_action": "reject",
                          "reviewer": "r", "timestamp": "2026-12-30T10:00:00+00:00",
                          "source_system": "s"}, "override-v1", 200),
        }[route]
        resp = await client.post(f"/verdicts/v1/{route}", json=body)
        assert resp.status_code == status, resp.json()
        assert (await client.get(f"/verdicts/{child_id}")).json()["chain_depth"] == child
