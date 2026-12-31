"""POST /verdicts/{id}/outcome lands only while the outcome in effect is
pending [opensrm-c4f3].

Before this, the route wrote ``out-<id>`` whatever was in effect, and reads
take the newest outcome child (C3), so a ``confirmed`` written after a human
override replaced the override. The route now refuses as /override does: 422
``outcome_not_open`` with no detail, decided in the write transaction. A
repeated POST of the same id stays 409 ``duplicate``, checked first, because
learn and respond read that 409 as "already written".

The override is made through the real /override route with the adapter's wire
body (OverrideEvent's fields), so "an override in effect" is the shape core
itself writes, not one built for this test.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import Judgment, Outcome, Producer, Subject, Verdict
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_core.server import app, set_store
from nthlayer_core.store import (
    OPEN_FOR_OUTCOME,
    OUTCOME_DUPLICATE,
    OUTCOME_NOT_FOUND,
    OUTCOME_NOT_OPEN,
    OUTCOME_RECORDED,
    Store,
)

T_DECIDED = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
T_OVERRIDE = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
RACE_ROUNDS = 30


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "outcome.db")
    yield s
    s.close()


@pytest.fixture
async def client(store):
    set_store(store)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    set_store(None)


def _decision(vid: str = "d1", *, status: str = "pending") -> dict:
    """A canonical decision: common's to_dict of a common Verdict."""
    return to_dict(Verdict(
        id=vid, version=1, timestamp=T_DECIDED,
        producer=Producer(system="fraud-detect"),
        subject=Subject(type="agent_output", ref="txn-1", summary="flagged", service="pay"),
        judgment=Judgment(action="flag", confidence=0.92),
        outcome=Outcome(status=status),
        verdict_type="triage",
        service="pay",
    ))


def _override_body(decision_id: str = "d1") -> dict:
    return {
        "decision_id": decision_id, "service": "pay", "corrected_action": "approve",
        "reviewer": "alice@example.com", "original_action": "flag",
        "reason": "false positive", "confidence_at_decision": 0.92,
        "source_system": "slack", "timestamp": T_OVERRIDE.isoformat(),
    }


def _verdict_ids(store: Store) -> set[str]:
    conn = sqlite3.connect(store.path)
    try:
        return {r[0] for r in conn.execute("SELECT id FROM verdicts")}
    finally:
        conn.close()


def test_only_pending_is_open_for_an_outcome():
    assert OPEN_FOR_OUTCOME == frozenset({"pending"})


class TestRoute:
    async def test_an_outcome_over_an_override_is_refused(self, client, store):
        """The bead's case: a human override, then a confirmed outcome."""
        store.put_verdict(_decision())
        assert (await client.post("/verdicts/d1/override", json=_override_body())).status_code == 200
        before = _verdict_ids(store)
        resp = await client.post("/verdicts/d1/outcome", json={"outcome_status": "confirmed"})
        assert resp.status_code == 422
        assert resp.json() == {"error": "outcome_not_open"}
        assert _verdict_ids(store) == before
        read = (await client.get("/verdicts/d1")).json()
        assert read["derived"]["outcome_in_effect_id"] == "override-d1"
        assert read["outcome"]["status"] == "overridden"

    async def test_an_outcome_on_a_pending_verdict_lands(self, client, store):
        store.put_verdict(_decision())
        resp = await client.post("/verdicts/d1/outcome", json={"outcome_status": "confirmed"})
        assert resp.status_code == 201
        assert resp.json() == {"id": "out-d1"}
        assert (await client.get("/verdicts/d1")).json()["derived"]["outcome_in_effect_id"] == "out-d1"

    async def test_a_repeated_post_is_still_409_duplicate(self, client, store):
        """Duplicate is checked before open: the retry learn and respond
        make keeps the answer they treat as already written."""
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/outcome", json={"outcome_status": "confirmed"})
        resp = await client.post("/verdicts/d1/outcome", json={"outcome_status": "confirmed"})
        assert resp.status_code == 409
        assert resp.json() == {"error": "duplicate", "detail": {"id": "out-d1"}}

    async def test_a_stored_non_pending_outcome_is_not_open(self, client, store):
        """No child at all: the stored outcome is the one in effect."""
        store.put_verdict(_decision(status="confirmed"))
        resp = await client.post("/verdicts/d1/outcome", json={})
        assert resp.status_code == 422
        assert "out-d1" not in _verdict_ids(store)

    async def test_a_verdict_with_no_outcome_reads_pending(self, client, store):
        """Legacy rows with no outcome key read pending (common's from_dict)."""
        store.put_verdict({"id": "d1", "type": "action_request", "service": "pay",
                           "created_at": T_DECIDED.isoformat(), "parent_ids": []})
        assert (await client.post("/verdicts/d1/outcome", json={})).status_code == 201

    async def test_an_unknown_verdict_is_404_whatever_the_body(self, client):
        resp = await client.post("/verdicts/nope/outcome", content=b"not json")
        assert (resp.status_code, resp.json()) == (
            404, {"error": "not_found", "detail": {"id": "nope"}})

    async def test_a_failed_write_is_a_500_that_says_nothing_of_the_store(
            self, client, store, monkeypatch):
        def fail(*args):
            raise sqlite3.OperationalError("disk I/O error")
        store.put_verdict(_decision())
        monkeypatch.setattr(store, "record_outcome", fail)
        resp = await client.post("/verdicts/d1/outcome", json={})
        assert (resp.status_code, resp.json()) == (500, {
            "error": "internal_error", "detail": {"message": "store operation failed"}})

    async def test_a_verdict_gone_before_the_write_is_404(self, client, store):
        """Deleted (say by retention) between the route's read and the
        transaction: the store's not_found answers 404, not 500."""
        store.put_verdict(_decision())
        real = store.record_outcome

        def delete_then_record(verdict_id, child_id, build_child):
            conn = sqlite3.connect(store.path, isolation_level=None)
            try:
                conn.execute("DELETE FROM verdicts WHERE id = ?", (verdict_id,))
            finally:
                conn.close()
            return real(verdict_id, child_id, build_child)

        store.record_outcome = delete_then_record
        resp = await client.post("/verdicts/d1/outcome", json={})
        assert resp.status_code == 404
        assert resp.json() == {"error": "not_found", "detail": {"id": "d1"}}


class TestStore:
    def test_results(self, store):
        store.put_verdict(_decision())

        def build(current):
            return {**_decision("out-d1"), "relations": [
                {"kind": "outcome_of", "id": "d1", "target_kind": "verdict"}]}

        assert store.record_outcome("nope", "out-nope", build) == OUTCOME_NOT_FOUND
        assert store.record_outcome("d1", "out-d1", build) == OUTCOME_RECORDED
        assert store.record_outcome("d1", "out-d1", build) == OUTCOME_DUPLICATE

    def test_a_built_child_with_another_id_raises_and_writes_nothing(self, store):
        store.put_verdict(_decision())
        before = _verdict_ids(store)
        with pytest.raises(ValueError):
            store.record_outcome("d1", "out-d1", lambda current: _decision("other"))
        assert _verdict_ids(store) == before

    def test_two_outcomes_racing_one_lands(self, tmp_path):
        """Check and write are one transaction: of two outcomes with their
        own ids on one pending verdict, exactly one is recorded, in every one
        of ROUNDS rounds (one round caught a split transaction about 5 runs
        in 7)."""
        for round_no in range(RACE_ROUNDS):
            store = Store(tmp_path / f"race-{round_no}.db")
            try:
                store.put_verdict(_decision())
                barrier = threading.Barrier(2)
                results: dict[str, str] = {}

                def attempt(cid: str, store=store, barrier=barrier, results=results) -> None:
                    def build(current):
                        return {**_decision(cid, status="confirmed"), "relations": [
                            {"kind": "outcome_of", "id": "d1", "target_kind": "verdict"}]}
                    barrier.wait(timeout=10)
                    results[cid] = store.record_outcome("d1", cid, build)

                threads = [threading.Thread(target=attempt, args=(c,)) for c in ("o-a", "o-b")]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                assert sorted(results.values()) == sorted([OUTCOME_RECORDED, OUTCOME_NOT_OPEN]), round_no
                winner = next(c for c, r in results.items() if r == OUTCOME_RECORDED)
                assert _verdict_ids(store) == {"d1", winner}, round_no
            finally:
                store.close()
