"""A repeated put of the same id and content succeeds [opensrm-rmf9].

The reconciler decision (nthlayer workers-event-triggered-reconcilers.md,
item 4) derives incident, snapshot and child-verdict ids from their inputs,
so a retry, a takeover mid-cycle or a resync posts the same record again.
Core answers that repeat 200 ``{"id", "duplicate": true}``, as POST /changes
does, and writes nothing. The same id with different content stays 409
``duplicate``, the answer learn and respond already read as "already written".

Fixtures are the shapes producers send: a verdict built by common's
``to_dict`` (the one wire shape, verdict-wire-shape.md decision 1), the
correlation snapshot assessment correlate posts, and a case body with
POST /cases' required fields.
"""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
import structlog
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import Judgment, Outcome, Producer, Subject, Verdict
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_core.server import app, set_store
from nthlayer_core.store import (
    _CASE_CREATION_FIELDS,
    PUT_CREATED,
    PUT_DUPLICATE,
    RecordConflict,
    Store,
)

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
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


def _verdict(vid: str = "v1", *, confidence: float = 0.9) -> dict:
    return to_dict(Verdict(
        id=vid, version=1, timestamp=T0,
        producer=Producer(system="respond"),
        subject=Subject(type="triage", ref="checkout", summary="error rate up", service="checkout"),
        judgment=Judgment(action="flag", confidence=confidence),
        outcome=Outcome(status="pending"),
        verdict_type="triage",
        service="checkout",
    ))


def _snapshot(aid: str = "snap-1", *, parent_ids=None) -> dict:
    """A correlation_snapshot, the shape correlate posts."""
    return {"id": aid, "service": "checkout", "kind": "correlation_snapshot",
            "created_at": T0.isoformat(), "data": {"parent_ids": parent_ids or []}}


def _case(cid: str = "case-1", **changes) -> dict:
    body = {"id": cid, "kind": "approval_required", "created_at": T0.isoformat(),
            "underlying_verdict": "v1", "service": "checkout", "briefing": "restart checkout"}
    body.update(changes)
    return body


def _count(store: Store, table: str) -> int:
    conn = sqlite3.connect(store.path)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


class TestVerdicts:
    async def test_an_identical_repeat_is_200_duplicate(self, client, store):
        assert (await client.post("/verdicts", json=_verdict())).status_code == 201
        again = await client.post("/verdicts", json=_verdict())
        assert again.status_code == 200
        assert again.json() == {"id": "v1", "duplicate": True}
        assert _count(store, "verdicts") == 1

    async def test_an_enveloped_repeat_is_200_duplicate(self, client, store):
        envelope = {"specversion": "1.0", "id": "evt-1", "source": "respond",
                    "type": "nthlayer.verdict", "data": _verdict()}
        assert (await client.post("/verdicts", json=envelope)).status_code == 201
        assert (await client.post("/verdicts", json=envelope)).status_code == 200

    async def test_different_content_is_409_and_the_first_stays(self, client, store):
        await client.post("/verdicts", json=_verdict(confidence=0.9))
        resp = await client.post("/verdicts", json=_verdict(confidence=0.4))
        assert resp.status_code == 409
        assert resp.json() == {"error": "duplicate", "detail": {"id": "v1"}}
        assert store.get_verdict("v1")["judgment"]["confidence"] == 0.9

    def test_a_repeat_from_another_principal_is_a_duplicate(self, store):
        """recorded_by is core's stamp, not the sender's content."""
        assert store.put_verdict_once({**_verdict(), "recorded_by": "workers"}) == PUT_CREATED
        assert store.put_verdict_once({**_verdict(), "recorded_by": "bench"}) == PUT_DUPLICATE
        assert store.get_verdict("v1")["recorded_by"] == "workers"

    def test_store_conflict_names_the_record(self, store):
        store.put_verdict_once(_verdict(confidence=0.9))
        with pytest.raises(RecordConflict) as caught:
            store.put_verdict_once(_verdict(confidence=0.4))
        assert (caught.value.kind, caught.value.record_id) == ("verdict", "v1")


class TestAssessments:
    async def test_an_identical_repeat_is_200_duplicate(self, client, store):
        assert (await client.post("/assessments", json=_snapshot())).status_code == 201
        again = await client.post("/assessments", json=_snapshot())
        assert again.status_code == 200
        assert again.json() == {"id": "snap-1", "duplicate": True}
        assert _count(store, "assessments") == 1

    async def test_different_content_is_409(self, client, store):
        await client.post("/assessments", json=_snapshot(parent_ids=["a"]))
        resp = await client.post("/assessments", json=_snapshot(parent_ids=["b"]))
        assert resp.status_code == 409
        assert resp.json() == {"error": "duplicate", "detail": {"id": "snap-1"}}
        assert store.get_assessment("snap-1")["data"]["parent_ids"] == ["a"]


# One change per creation field POST /cases takes (its required fields and
# the optional ones put_case stores); the guard keeps it in step with the store.
CASE_CHANGES = [
    ("kind", "investigation"),
    ("priority", "P0"),
    ("created_at", (T0 + timedelta(seconds=1)).isoformat()),
    ("underlying_verdict", "v2"),
    ("service", "payments"),
    ("briefing", "something else"),
]
assert {field for field, _ in CASE_CHANGES} == set(_CASE_CREATION_FIELDS)
assert len(CASE_CHANGES) == 6


class TestCases:
    async def test_an_identical_repeat_is_200_duplicate(self, client, store):
        first = await client.post("/cases", json=_case())
        assert first.status_code == 201
        again = await client.post("/cases", json=_case())
        assert again.status_code == 200
        assert again.json() == {"id": "case-1", "priority": first.json()["priority"],
                                "duplicate": True}
        assert _count(store, "cases") == 1

    async def test_a_repeat_after_the_case_was_leased_is_still_a_duplicate(self, client, store):
        """Lifecycle is not creation content: the create happened."""
        await client.post("/cases", json=_case())
        expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        assert store.acquire_lease("case-1", "bench-alice", expires)
        resp = await client.post("/cases", json=_case())
        assert resp.status_code == 200
        assert store.get_case("case-1")["state"] == "leased"

    async def test_the_same_instant_spelled_another_way_is_a_duplicate(self, client, store):
        """created_at is compared as stored, a UTC time key [opensrm-urxy]."""
        await client.post("/cases", json=_case())
        west = T0.astimezone(timezone(timedelta(hours=-5))).isoformat()
        assert (await client.post("/cases", json=_case(created_at=west))).status_code == 200

    @pytest.mark.parametrize("field, value", CASE_CHANGES)
    async def test_a_different_creation_field_is_409(self, client, store, field, value):
        await client.post("/cases", json=_case(priority="P2"))
        resp = await client.post("/cases", json=_case(**{"priority": "P2", field: value}))
        assert resp.status_code == 409
        assert resp.json() == {"error": "duplicate", "detail": {"id": "case-1"}}


# Every put_*_once, with a body its route would pass on (a case's priority
# is set by POST /cases before the store sees it).
RACERS = [
    ("verdict", lambda store: store.put_verdict_once(_verdict())),
    ("assessment", lambda store: store.put_assessment_once(_snapshot())),
    ("case", lambda store: store.put_case_once(_case(priority="P2"), recorded_by="respond")),
]
assert [kind for kind, _ in RACERS] == ["verdict", "assessment", "case"]


@pytest.mark.parametrize("kind, put_once", RACERS, ids=[kind for kind, _ in RACERS])
def test_two_identical_puts_racing_write_one(tmp_path, kind, put_once):
    """The read and the insert are one transaction: of two identical puts at
    once, one is created and one is a duplicate, every round. A put that
    raises (an IntegrityError from a split read) fails the test through
    ``result()``."""
    for round_no in range(RACE_ROUNDS):
        store = Store(tmp_path / f"race-{kind}-{round_no}.db")
        try:
            barrier = threading.Barrier(2)

            def put(_: int, store=store, barrier=barrier) -> str:
                barrier.wait(timeout=10)
                return put_once(store)

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(put, i) for i in range(2)]
                results = sorted(f.result() for f in futures)
            assert results == sorted([PUT_CREATED, PUT_DUPLICATE]), round_no
        finally:
            store.close()


CONFLICTS = [
    ("verdict", "/verdicts", _verdict(confidence=0.9), _verdict(confidence=0.4), "v1"),
    ("assessment", "/assessments", _snapshot(parent_ids=["a"]), _snapshot(parent_ids=["b"]), "snap-1"),
    ("case", "/cases", _case(), _case(briefing="something else"), "case-1"),
]
assert [kind for kind, *_ in CONFLICTS] == ["verdict", "assessment", "case"]


@pytest.mark.parametrize("kind, path, first, second, rid", CONFLICTS,
                         ids=[kind for kind, *_ in CONFLICTS])
async def test_a_conflict_logs_the_reused_id(client, kind, path, first, second, rid):
    """A 409 is a sender reusing an id for different content: logged at info
    with the id, as change_conflict is, so an operator can find the sender."""
    assert (await client.post(path, json=first)).status_code == 201
    with structlog.testing.capture_logs() as logs:
        assert (await client.post(path, json=second)).status_code == 409
    assert [e for e in logs if e["event"] == "record_conflict"] == [
        {"event": "record_conflict", "log_level": "info", "kind": kind, "record_id": rid}]
