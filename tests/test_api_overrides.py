"""opensrm-jmy.18: POST /verdicts/{id}/override handler tests.

Since opensrm-9pz6 the override is a child verdict and the original is never
mutated; tests/test_override_child.py pins the child itself."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
from httpx import ASGITransport

from nthlayer_common.verdicts.models import (
    Judgment,
    Outcome,
    Producer,
    Subject,
    Verdict,
)
from nthlayer_core import server
from nthlayer_core.store import Store


def _make_verdict(vid: str, *, outcome_status: str = "pending") -> Verdict:
    """Build a Verdict dataclass for seeding into Store."""
    return Verdict(
        id=vid,
        version=1,
        timestamp=datetime(2026, 5, 20, 10, 0, tzinfo=timezone.utc),
        producer=Producer(system="fraud-detect"),
        subject=Subject(
            type="agent_output",
            ref="fraud-detect",
            summary="test",
            service="fraud-detect",
        ),
        judgment=Judgment(action="approve", confidence=0.9),
        outcome=Outcome(status=outcome_status),
        service="fraud-detect",
        verdict_type="action_request",
    )


def _seed_pending(store: Store, vid: str) -> None:
    """Place a pending Verdict in the store keyed by vid."""
    store.put(_make_verdict(vid, outcome_status="pending"))


def _build_confirmed_verdict(vid: str) -> Verdict:
    """Build a confirmed Verdict (terminal — cannot be overridden)."""
    return _make_verdict(vid, outcome_status="confirmed")


def _body(decision_id: str = "dec-1", **overrides) -> dict:
    body = {
        "decision_id": decision_id,
        "service": "fraud-detect",
        "corrected_action": "approve",
        "reviewer": "reviewer-hash",
        "timestamp": "2026-05-20T10:33:00+00:00",
    }
    body.update(overrides)
    return body


@pytest.mark.asyncio
async def test_override_happy_path_returns_200_and_records_child(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    _seed_pending(store, "dec-1")
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/verdicts/dec-1/override", json=_body())

    assert resp.status_code == 200
    assert resp.json()["status"] == "overridden"
    assert store.get("dec-1").outcome.status == "pending"  # never mutated
    assert store.get_verdict("dec-1")["outcome"]["status"] == "overridden"
    child = store.get("override-dec-1")
    assert child.outcome.override.by == "reviewer-hash"  # pre_redacted=True; no re-hash

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_idempotent_reapply_returns_200(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    _seed_pending(store, "dec-2")
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post("/verdicts/dec-2/override", json=_body("dec-2"))
        r2 = await client.post("/verdicts/dec-2/override", json=_body("dec-2"))

    assert r1.status_code == 200
    assert r2.status_code == 200

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_verdict_not_found_returns_404(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/verdicts/dec-missing/override", json=_body("dec-missing"))

    assert resp.status_code == 404
    assert resp.json()["error"] == "verdict_not_found"

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_decision_id_mismatch_returns_400(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    _seed_pending(store, "dec-real")
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/verdicts/dec-real/override", json=_body("dec-different"))

    assert resp.status_code == 400
    assert resp.json()["error"] == "decision_id_mismatch"

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_schema_failure_returns_422(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    _seed_pending(store, "dec-3")
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bad = {
            "decision_id": "dec-3",
            "service": "fraud-detect",
            "reviewer": "h",
            "timestamp": "2026-05-20T10:33:00+00:00",
        }  # missing corrected_action
        resp = await client.post("/verdicts/dec-3/override", json=bad)

    assert resp.status_code == 422
    assert resp.json()["error"] == "validation_error"
    assert resp.json()["detail"]

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_bad_timestamp_returns_422_with_detail(tmp_path):
    """A refused body carries a detail, so it stays distinct from a
    not-open override, which has none (pinned by
    test_override_terminal_status_returns_422) [opensrm-921s]."""
    store = Store(str(tmp_path / "test.db"))
    _seed_pending(store, "dec-6")
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/verdicts/dec-6/override", json=_body("dec-6", timestamp="not-a-timestamp")
        )

    assert resp.status_code == 422
    assert resp.json()["error"] == "validation_error"
    assert resp.json()["detail"]

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_conflict_with_existing_returns_409(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    _seed_pending(store, "dec-4")
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post("/verdicts/dec-4/override", json=_body("dec-4", reviewer="alice"))
        r2 = await client.post("/verdicts/dec-4/override", json=_body("dec-4", reviewer="bob"))

    assert r1.status_code == 200
    assert r2.status_code == 409
    assert r2.json()["error"] == "conflict"

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_terminal_status_returns_422(tmp_path):
    """A confirmed verdict cannot be overridden."""
    store = Store(str(tmp_path / "test.db"))
    v = _build_confirmed_verdict("dec-5")
    store.put(v)
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/verdicts/dec-5/override", json=_body("dec-5"))

    # Its own code and no detail, so a client cannot mistake it for a
    # refused body [opensrm-921s].
    assert resp.status_code == 422
    assert resp.json() == {"error": "override_not_open"}

    server.set_store(None)


@pytest.mark.asyncio
async def test_override_persists_to_real_sqlite_store(tmp_path):
    """opensrm-jmy.18 B3: end-to-end override against real Store(tmp_path)."""
    store = Store(str(tmp_path / "real-store.db"))
    _seed_pending(store, "real-1")
    server.set_store(store)

    transport = ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/verdicts/real-1/override",
            json={
                "decision_id": "real-1",
                "service": "fraud-detect",
                "corrected_action": "approve",
                "reviewer": "operator-hash",
                "timestamp": "2026-05-21T09:00:00+00:00",
            },
        )

    assert resp.status_code == 200
    assert resp.json() == {"id": "real-1", "status": "overridden"}

    # Verify persistence with a FRESH read (not the in-memory object): the
    # override is the child, the original reads it as its outcome in effect.
    fresh = store.get("override-real-1")
    assert fresh is not None
    assert fresh.outcome.status == "overridden"
    assert fresh.outcome.override is not None
    assert fresh.outcome.override.by == "operator-hash"
    assert fresh.outcome.override.action == "approve"
    assert store.get_verdict("real-1")["outcome"]["status"] == "overridden"

    # A second override with the same content is idempotent.
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp2 = await client.post(
            "/verdicts/real-1/override",
            json={
                "decision_id": "real-1",
                "service": "fraud-detect",
                "corrected_action": "approve",
                "reviewer": "operator-hash",
                "timestamp": "2026-05-21T09:00:00+00:00",
            },
        )
    assert resp2.status_code == 200  # idempotent re-apply

    # Conflict — a different reviewer on the same already-overridden verdict.
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp3 = await client.post(
            "/verdicts/real-1/override",
            json={
                "decision_id": "real-1",
                "service": "fraud-detect",
                "corrected_action": "approve",
                "reviewer": "different-hash",
                "timestamp": "2026-05-21T09:00:00+00:00",
            },
        )
    assert resp3.status_code == 409
    assert resp3.json()["error"] == "conflict"

    server.set_store(None)
    if hasattr(store, "close"):
        store.close()
