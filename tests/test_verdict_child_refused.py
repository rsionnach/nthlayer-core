"""POST /verdicts refuses outcome and reversal children [opensrm-bjlu].

Reads take an outcome child's outcome as the one in effect and a reverses
child as a reversal (CLAUDE.md rule 2), counting three shapes: a relation of
kind ``outcome_of``, one of kind ``reverses``, and a legacy row of type
``outcome_resolution`` (Store._with_derived). /outcome and /override write
those children inside a transaction that checks the outcome in effect first;
one posted here would skip that check, so it is refused 422 ``verdict_invalid``
naming the field. Every other relation kind in common's ``RELATION_RULES``
stays accepted. No producer posts a child here (workers, bench, common's
client, the adapter and the demo were searched).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import (
    VALID_RELATION_KINDS,
    Judgment,
    Outcome,
    Producer,
    Relation,
    Subject,
    Verdict,
)
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_core.server import app, set_store
from nthlayer_core.store import Store

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)

CHILD_KINDS = ["outcome_of", "reverses"]
OTHER_KINDS = ["annotates", "cause", "evidence", "trigger"]
# Every kind common defines is one or the other, so a new kind fails here
# until someone decides which it is.
assert set(CHILD_KINDS) | set(OTHER_KINDS) == VALID_RELATION_KINDS
assert len(OTHER_KINDS) == 4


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


def _verdict(vid: str, *, relations=(), verdict_type: str = "triage", parents=()) -> dict:
    return to_dict(Verdict(
        id=vid, version=1, timestamp=T0,
        producer=Producer(system="respond"),
        subject=Subject(type="triage", ref="checkout", summary="error rate up", service="checkout"),
        judgment=Judgment(action="flag", confidence=0.9),
        outcome=Outcome(status="confirmed"),
        verdict_type=verdict_type,
        service="checkout",
        relations=list(relations),
        parent_ids=list(parents),
    ))


def _ids(store: Store) -> set[str]:
    conn = sqlite3.connect(store.path)
    try:
        return {r[0] for r in conn.execute("SELECT id FROM verdicts")}
    finally:
        conn.close()


@pytest.mark.parametrize("kind", CHILD_KINDS)
async def test_a_child_relation_is_refused(client, store, kind):
    store.put_verdict(_verdict("d1"))
    child = _verdict("c1", relations=[Relation(kind=kind, id="d1", target_kind="verdict")])
    resp = await client.post("/verdicts", json=child)
    assert resp.status_code == 422
    body = resp.json()
    assert (body["error"], body["detail"]["fields"], body["envelope_version"]) == (
        "verdict_invalid", ["relations"], None)
    assert _ids(store) == {"d1"}
    assert (await client.get("/verdicts/d1")).json()["derived"]["outcome_in_effect_id"] is None


async def test_a_legacy_outcome_resolution_row_is_refused(client, store):
    """Type outcome_resolution naming its decision in parent_ids only, the
    pre-5lo1 child shape reads still count."""
    store.put_verdict(_verdict("d1"))
    child = _verdict("c1", verdict_type="outcome_resolution", parents=["d1"])
    resp = await client.post("/verdicts", json=child)
    assert resp.status_code == 422
    assert resp.json()["detail"]["fields"] == ["type"]
    assert _ids(store) == {"d1"}


async def test_an_enveloped_child_is_refused_with_its_envelope_version(client, store):
    store.put_verdict(_verdict("d1"))
    child = _verdict("c1", relations=[Relation(kind="outcome_of", id="d1", target_kind="verdict")])
    envelope = {"specversion": "1.0", "id": "evt-1", "source": "respond",
                "type": "nthlayer.verdict", "data": child}
    resp = await client.post("/verdicts", json=envelope)
    assert resp.status_code == 422
    assert resp.json()["envelope_version"] == "1.0"


@pytest.mark.parametrize("kind", OTHER_KINDS)
async def test_other_relation_kinds_are_accepted(client, store, kind):
    store.put_verdict(_verdict("d1"))
    verdict = _verdict("v2", relations=[Relation(kind=kind, id="d1", target_kind="verdict")])
    assert (await client.post("/verdicts", json=verdict)).status_code == 201


async def test_the_outcome_route_still_writes_the_child(client, store):
    store.put_verdict({**_verdict("d1"), "outcome": {"status": "pending"}})
    assert (await client.post("/verdicts/d1/outcome", json={})).status_code == 201
    assert (await client.get("/verdicts/d1")).json()["derived"]["outcome_in_effect_id"] == "out-d1"
