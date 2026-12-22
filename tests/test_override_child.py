"""opensrm-9pz6: POST /verdicts/{id}/override records a reverses child.

Fixture provenance. Every expectation below comes from one of these, not
from the implementation:

- The owner's rulings on opensrm-9pz6 (2026-12-08/09, bead NOTES and brief):
  (1) /override stops mutating and records ONE child in common's ``to_dict``
  shape carrying both ``{kind: reverses, id, target_kind: verdict}`` and
  ``{kind: outcome_of, id, target_kind: verdict}``, outcome
  ``Outcome(status="overridden", resolution=<the original's>,
  override=<as common's build_override with pre_redacted=True,
  exclude_reason=False>, closed_at=event.timestamp)``; built like the /outcome
  child (producer nthlayer-core, subject {custom, ref <id>, "Override of
  verdict <id>", service}, judgment custom / 0.0 / event.reason), with the
  same parent_ids=[id] and chain_depth+1, and since opensrm-i0jq no top-level
  outcome_status / resolution / reasoning mirror; timestamp event.timestamp; id
  ``override-<id>``; type outcome_resolution (common's VALID_VERDICT_TYPES
  has no reversal type). (2) a second /override on an overridden decision:
  identical payload 200, different 409, nothing written; check and write in
  one transaction; non-pending outcomes in effect other than overridden 422.
  (3) a legacy in-place override (stored outcome.status overridden) reads
  ``derived.reversed = true``. (4) Store.update_outcome removed.
  Decision id (2026-12-08): the body's decision_id must equal the verdict's
  stored decision_id when it has one, else the verdict id; else 400.
- common's models: ``OverrideEvent`` (wire fields), ``Override`` (fields,
  dataclass equality incl. ``at``), ``Outcome``, ``Verdict``, ``Relation``,
  ``to_dict``; ``build_override``'s field mapping (by <- reviewer, at <-
  timestamp, action <- corrected_action, reasoning <- reason,
  original_action, confidence_at_decision, source_system).
- A1 §4.6 C2 (reversed once) and C3 (latest Timestamp in effect).
- The legacy in-place row is what common's apply_override_to_verdict wrote
  through update_outcome: the original's to_dict with
  ``outcome = Outcome(status="overridden", resolution, override, closed_at)``.
- The pre-5lo1 /outcome dict (no ``outcome`` key) is quoted in
  verdict-wire-shape.md decision 2 and test_derived_outcome.py.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.overrides import (
    OverrideEvent,
    OverridePrivacyConfig,
    build_override,
)
from nthlayer_common.verdicts.models import (
    Judgment,
    Outcome,
    Override,
    Producer,
    Relation,
    Subject,
    Verdict,
)
from nthlayer_common.verdicts.serialise import to_dict

import nthlayer_core.server as server_module
from nthlayer_core.server import app, set_store
from nthlayer_core.store import (
    OVERRIDE_CONFLICT,
    OVERRIDE_NOT_FOUND,
    OVERRIDE_RECORDED,
    Store,
)

T_DECIDED = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
T_OVERRIDE = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
# The frozen "now": deliberately not T_OVERRIDE, so a child stamped with the
# clock instead of the reversal's own time is caught.
T_FROZEN = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return T_FROZEN if tz is not None else T_FROZEN.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    monkeypatch.setattr(server_module, "datetime", _FrozenDatetime)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "override.db")
    yield s
    s.close()


@pytest.fixture
async def client(store):
    set_store(store)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    set_store(None)


def _decision(
    vid: str = "d1",
    *,
    status: str = "pending",
    resolution: str | None = "awaiting review",
    override: Override | None = None,
    closed_at: datetime | None = None,
    decision_id: str | None = None,
    chain_depth: int = 2,
    created_at: datetime = T_DECIDED,
) -> dict:
    """A canonical decision: common's to_dict of a common Verdict."""
    return to_dict(
        Verdict(
            id=vid,
            version=1,
            timestamp=created_at,
            producer=Producer(system="fraud-detect"),
            subject=Subject(type="agent_output", ref="txn-1", summary="flagged", service="pay"),
            judgment=Judgment(action="flag", confidence=0.9),
            outcome=Outcome(
                status=status, resolution=resolution, override=override, closed_at=closed_at
            ),
            verdict_type="triage",
            chain_depth=chain_depth,
            service="pay",
            decision_id=decision_id,
        )
    )


def _body(decision_id: str = "d1", **changes) -> dict:
    """The adapter's wire body: OverrideEvent's fields, every one set."""
    body = {
        "decision_id": decision_id,
        "service": "pay",
        "corrected_action": "approve",
        "reviewer": "alice@example.com",
        "original_action": "flag",
        "reason": "false positive",
        "confidence_at_decision": 0.92,
        "source_system": "slack",
        "timestamp": T_OVERRIDE.isoformat(),
    }
    body.update(changes)
    return body


def _override_for(body: dict) -> Override:
    """common's build_override mapping with pre_redacted=True and
    exclude_reason=False, spelled out field by field: nothing hashed."""
    return Override(
        by=body["reviewer"],
        at=datetime.fromisoformat(body["timestamp"]),
        action=body["corrected_action"],
        reasoning=body.get("reason"),
        original_action=body.get("original_action"),
        confidence_at_decision=body.get("confidence_at_decision"),
        source_system=body.get("source_system"),
    )


def _expected_child(original: dict, body: dict) -> dict:
    """Ruling 1's child: common's to_dict, parent_ids kept, no top-level
    outcome mirror (opensrm-i0jq)."""
    vid = original["id"]
    # Core's created_at is UTC text (it filters and orders on it as text).
    ts = datetime.fromisoformat(body["timestamp"]).astimezone(timezone.utc)
    outcome = Outcome(
        status="overridden",
        resolution=original["outcome"]["resolution"],
        override=_override_for(body),
        closed_at=ts,
    )
    record = to_dict(
        Verdict(
            id=f"override-{vid}",
            version=1,
            timestamp=ts,
            producer=Producer(system="nthlayer-core"),
            subject=Subject(
                type="custom", ref=vid, summary=f"Override of verdict {vid}",
                service=original["service"],
            ),
            judgment=Judgment(action="custom", confidence=0.0, reasoning=body.get("reason")),
            outcome=outcome,
            verdict_type="outcome_resolution",
            pipeline_latency_ms=None,
            chain_depth=original["chain_depth"] + 1,
            parent_ids=[vid],
            service=original["service"],
            relations=[
                Relation(kind="reverses", id=vid, target_kind="verdict"),
                Relation(kind="outcome_of", id=vid, target_kind="verdict"),
            ],
        )
    )
    # Core's stamp, beside to_dict's fields [opensrm-xgm4]. The test client
    # runs with no tokens file, so the caller is anonymous.
    record["recorded_by"] = "anonymous"
    return record


def _outcome_child(target: str, cid: str, *, status: str, ts: datetime) -> dict:
    """An outcome child naming ``target`` by ``outcome_of``, as /outcome writes it."""
    return to_dict(
        Verdict(
            id=cid,
            version=1,
            timestamp=ts,
            producer=Producer(system="retro"),
            subject=Subject(type="review", ref=target, summary=f"Outcome of verdict {target}"),
            judgment=Judgment(action="approve", confidence=0.5),
            outcome=Outcome(status=status),
            verdict_type="outcome_resolution",
            relations=[Relation(kind="outcome_of", id=target, target_kind="verdict")],
        )
    )


def _stored(store: Store, vid: str) -> dict | None:
    conn = sqlite3.connect(store.path)
    try:
        row = conn.execute("SELECT content FROM verdicts WHERE id = ?", (vid,)).fetchone()
    finally:
        conn.close()
    return json.loads(row[0]) if row else None


def _row_count(store: Store) -> int:
    conn = sqlite3.connect(store.path)
    try:
        return conn.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0]
    finally:
        conn.close()


def test_spelled_out_override_matches_commons_build_override():
    """The fixture's field mapping is common's, not a guess."""
    body = _body()
    event = OverrideEvent(**{**body, "timestamp": datetime.fromisoformat(body["timestamp"])})
    privacy = OverridePrivacyConfig(pre_redacted=True, exclude_reason=False)
    assert build_override(event, privacy) == _override_for(body)


# -- The child (ruling 1) --


class TestChildRecord:
    async def test_stored_child_is_the_expected_record(self, store, client):
        original = _decision()
        store.put_verdict(original)
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 200
        assert resp.json() == {"id": "d1", "status": "overridden"}
        assert _stored(store, "override-d1") == _expected_child(original, _body())

    async def test_offset_event_time_is_stored_in_utc(self, store, client):
        """created_at is compared and ordered as text, so a +05:30 event time
        is written as its UTC instant; the Override keeps the wire value."""
        original = _decision()
        store.put_verdict(original)
        body = _body(timestamp="2026-12-01T15:00:00+05:30")
        assert (await client.post("/verdicts/d1/override", json=body)).status_code == 200
        stored = _stored(store, "override-d1")
        assert stored["created_at"] == "2026-12-01T09:30:00+00:00"
        assert stored == _expected_child(original, body)

    async def test_reviewer_is_not_hashed(self, store, client):
        """CLAUDE.md rule 6: the sidecar is the privacy boundary."""
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        assert _stored(store, "override-d1")["outcome"]["override"]["by"] == "alice@example.com"

    async def test_original_row_unchanged(self, store, client):
        original = _decision()
        store.put_verdict(original)
        await client.post("/verdicts/d1/override", json=_body())
        assert _stored(store, "d1") == original

    async def test_get_original_reads_overridden_and_reversed(self, store, client):
        original = _decision()
        store.put_verdict(original)
        await client.post("/verdicts/d1/override", json=_body())
        got = (await client.get("/verdicts/d1")).json()
        assert got["outcome"] == _expected_child(original, _body())["outcome"]
        assert got["outcome"]["status"] == "overridden"
        assert got["derived"] == {"reversed": True, "outcome_in_effect_id": "override-d1"}

    async def test_child_is_not_itself_reversed(self, store, client):
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        got = (await client.get("/verdicts/override-d1")).json()
        assert got["derived"] == {"reversed": False, "outcome_in_effect_id": None}

    async def test_relations_to_shows_both_kinds(self, store, client):
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        assert store.relations_to("d1") == [
            {"source_id": "override-d1", "kind": "outcome_of", "target_id": "d1",
             "target_kind": "verdict"},
            {"source_id": "override-d1", "kind": "reverses", "target_id": "d1",
             "target_kind": "verdict"},
        ]

    async def test_child_is_a_lineage_descendant(self, store, client):
        """parent_ids is kept: the child is still a lineage descendant, with
        no top-level outcome mirror (opensrm-i0jq)."""
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        desc = (await client.get("/verdicts/d1/descendants")).json()
        assert [v["id"] for v in desc] == ["override-d1"]
        assert desc[0]["outcome"]["status"] == "overridden"
        assert not {"outcome_status", "resolution", "reasoning"} & set(desc[0])

    async def test_optional_fields_absent(self, store, client):
        """A minimal event: the optional Override fields and reasoning are None."""
        original = _decision()
        store.put_verdict(original)
        body = {k: v for k, v in _body().items()
                if k in ("decision_id", "service", "corrected_action", "reviewer", "timestamp")}
        resp = await client.post("/verdicts/d1/override", json=body)
        assert resp.status_code == 200
        assert _stored(store, "override-d1") == _expected_child(original, body)


# -- Replays and conflicts (ruling 2) --


class TestReplay:
    async def test_identical_replay_is_200_and_writes_nothing(self, store, client):
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        child = _stored(store, "override-d1")
        rows = _row_count(store)
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 200
        assert resp.json() == {"id": "d1", "status": "overridden"}
        assert _row_count(store) == rows
        assert _stored(store, "override-d1") == child

    async def test_same_instant_other_offset_is_identical(self, store, client):
        """Override equality is common's dataclass equality: ``at`` compares
        as an instant."""
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        shifted = T_OVERRIDE.astimezone(timezone(timedelta(hours=1))).isoformat()
        resp = await client.post("/verdicts/d1/override", json=_body(timestamp=shifted))
        assert resp.status_code == 200

    @pytest.mark.parametrize("change", [
        {"reviewer": "bob@example.com"},
        {"corrected_action": "reject"},
        {"reason": "other reason"},
        {"original_action": "allow"},
        {"confidence_at_decision": 0.5},
        {"source_system": "jira"},
        {"timestamp": (T_OVERRIDE + timedelta(seconds=1)).isoformat()},
    ], ids=lambda c: next(iter(c)))
    async def test_different_replay_is_409_and_writes_nothing(self, store, client, change):
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        child = _stored(store, "override-d1")
        rows = _row_count(store)
        resp = await client.post("/verdicts/d1/override", json=_body(**change))
        assert resp.status_code == 409
        assert resp.json() == {"error": "conflict"}
        assert _row_count(store) == rows
        assert _stored(store, "override-d1") == child

    async def test_service_is_not_part_of_the_override(self, store, client):
        """``service`` is an OverrideEvent field build_override does not
        carry, so a replay differing only in it is identical."""
        store.put_verdict(_decision())
        await client.post("/verdicts/d1/override", json=_body())
        resp = await client.post("/verdicts/d1/override", json=_body(service="other"))
        assert resp.status_code == 200

    async def test_other_reversal_conflicts(self, store, client):
        """A reverses child not written by /override (no override payload)
        already reverses the decision: a different payload, 409."""
        store.put_verdict(_decision())
        store.put_verdict(to_dict(Verdict(
            id="note-1", version=1, timestamp=T_DECIDED,
            producer=Producer(system="bench"),
            subject=Subject(type="custom", ref="d1", summary="reversal"),
            judgment=Judgment(action="custom", confidence=0.0),
            verdict_type="operator_note",
            relations=[Relation(kind="reverses", id="d1", target_kind="verdict")],
        )))
        rows = _row_count(store)
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 409
        assert _row_count(store) == rows

    async def test_existing_child_id_is_409(self, store, client):
        """The deterministic id is taken by an unrelated verdict: the store's
        duplicate-id refusal maps to 409, nothing written."""
        store.put_verdict(_decision())
        squatter = _decision("override-d1")
        store.put_verdict(squatter)
        rows = _row_count(store)
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 409
        assert resp.json() == {"error": "conflict"}
        assert _row_count(store) == rows
        assert _stored(store, "override-d1") == squatter
        assert store.relations_to("d1") == []


class TestLegacyInPlace:
    """Ruling 3: a row a pre-9pz6 /override mutated in place."""

    def _seed(self, store: Store) -> dict:
        row = _decision(
            status="overridden",
            override=_override_for(_body()),
            closed_at=T_OVERRIDE,
        )
        store.put_verdict(row)
        return row

    async def test_reads_reversed(self, store, client):
        row = self._seed(store)
        got = (await client.get("/verdicts/d1")).json()
        assert got["derived"] == {"reversed": True, "outcome_in_effect_id": None}
        assert got["outcome"] == row["outcome"]

    async def test_identical_replay_is_200_and_writes_nothing(self, store, client):
        row = self._seed(store)
        rows = _row_count(store)
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 200
        assert resp.json() == {"id": "d1", "status": "overridden"}
        assert _row_count(store) == rows
        assert _stored(store, "d1") == row

    async def test_different_replay_is_409_and_writes_nothing(self, store, client):
        row = self._seed(store)
        rows = _row_count(store)
        resp = await client.post("/verdicts/d1/override", json=_body(reviewer="bob"))
        assert resp.status_code == 409
        assert _row_count(store) == rows
        assert _stored(store, "d1") == row

    async def test_overridden_without_payload_conflicts(self, store, client):
        """An in-place override with no recorded payload equals no replay."""
        store.put_verdict(_decision(status="overridden"))
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 409


# -- Status of the outcome in effect (ruling 2) --


class TestStatus:
    async def test_verdict_gone_by_the_transaction_is_404(self, store, client, monkeypatch):
        """The verdict passes the handler's first read but is gone when
        record_override takes the lock (retention ran in between): 404."""
        store.put_verdict(_decision())
        monkeypatch.setattr(store, "record_override", lambda *a, **k: OVERRIDE_NOT_FOUND)
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 404
        assert resp.json() == {"error": "verdict_not_found"}

    async def test_unknown_verdict_is_404(self, store, client):
        resp = await client.post("/verdicts/nope/override", json=_body("nope"))
        assert resp.status_code == 404
        assert resp.json() == {"error": "verdict_not_found"}
        assert _row_count(store) == 0

    async def test_confirmed_via_outcome_is_422(self, store, client):
        """Evaluated on the derived read: the stored row is pending, the
        outcome in effect (an /outcome child) is confirmed."""
        store.put_verdict(_decision())
        assert (await client.post(
            "/verdicts/d1/outcome", json={"outcome_status": "confirmed"}
        )).status_code == 201
        rows = _row_count(store)
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 422
        assert resp.json() == {"error": "override_not_open"}
        assert _row_count(store) == rows

    async def test_stored_confirmed_is_422(self, store, client):
        store.put_verdict(_decision(status="confirmed"))
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 422
        assert resp.json() == {"error": "override_not_open"}

    async def test_pending_outcome_child_is_open(self, store, client):
        """The stored row is confirmed but an /outcome child put it back to
        pending: the outcome in effect decides, so the override lands."""
        store.put_verdict(_decision(status="confirmed"))
        # Written to the store: the route refuses an outcome over a confirmed
        # one [opensrm-c4f3]; a pending child in effect still opens it.
        store.put_verdict(_outcome_child("d1", "out-d1", status="pending", ts=T_OVERRIDE))
        resp = await client.post("/verdicts/d1/override", json=_body())
        assert resp.status_code == 200
        assert _stored(store, "override-d1") is not None


class TestNonCanonicalVerdicts:
    """Not to_dict-shaped verdicts must not 500 (from_dict is not used)."""

    async def test_legacy_outcome_resolution_dict(self, store, client):
        """The pre-5lo1 /outcome child: no ``outcome`` key, so it reads
        pending (common's from_dict default) and is open."""
        store.put_verdict(_decision())
        legacy = {
            "id": "out-d1", "type": "outcome_resolution", "service": "pay",
            "created_at": T_DECIDED.isoformat(), "parent_ids": ["d1"],
            "chain_depth": 1, "pipeline_latency_ms": None,
            "outcome_status": "confirmed", "resolution": None,
            "reasoning": "operator checked",
        }
        store.put_verdict(legacy)
        resp = await client.post("/verdicts/out-d1/override", json=_body("out-d1"))
        assert resp.status_code == 200
        child = _stored(store, "override-out-d1")
        assert child["outcome"]["resolution"] is None
        assert child["chain_depth"] == 2
        assert child["subject"]["service"] == "pay"

    async def test_outcome_not_a_mapping_is_422(self, store, client):
        store.put_verdict({
            "id": "odd", "type": "triage", "created_at": T_DECIDED.isoformat(),
            "outcome": "pending",
        })
        resp = await client.post("/verdicts/odd/override", json=_body("odd"))
        assert resp.status_code == 422
        assert resp.json() == {"error": "override_not_open"}
        assert _stored(store, "override-odd") is None


# -- Decision id (ruling 2026-12-08) --


class TestDecisionId:
    async def test_no_stored_decision_id_body_must_be_verdict_id(self, store, client):
        store.put_verdict(_decision())
        resp = await client.post("/verdicts/d1/override", json=_body("other"))
        assert resp.status_code == 400
        assert resp.json() == {
            "error": "decision_id_mismatch",
            "detail": {"path": "d1", "body": "other"},
        }
        assert _row_count(store) == 1
        assert (await client.post("/verdicts/d1/override", json=_body("d1"))).status_code == 200

    async def test_adapter_request_on_a_verdict_with_its_own_decision_id(self, store, client):
        """The adapter posts to /verdicts/{event.decision_id} with that same
        decision_id in the body (override-adapter emission.bind_to_core). On
        a verdict whose stored decision_id differs from its id, that request
        is 400 under the 2026-12-08 ruling; finding the verdict by its
        decision id is opensrm-vmnc."""
        store.put_verdict(_decision(decision_id="dec-9"))
        resp = await client.post("/verdicts/d1/override", json=_body("d1"))
        assert resp.json() == {
            "error": "decision_id_mismatch",
            "detail": {"path": "d1", "body": "d1"},
        }
        assert resp.status_code == 400
        assert _row_count(store) == 1

    async def test_stored_decision_id_must_match(self, store, client):
        store.put_verdict(_decision(decision_id="dec-9"))
        resp = await client.post("/verdicts/d1/override", json=_body("d1"))
        assert resp.status_code == 400
        assert resp.json()["error"] == "decision_id_mismatch"
        assert _row_count(store) == 1
        resp = await client.post("/verdicts/d1/override", json=_body("dec-9"))
        assert resp.status_code == 200
        assert _stored(store, "override-d1")["relations"][0]["id"] == "d1"


# -- One transaction (ruling 2) --


class TestConcurrency:
    def test_two_different_overrides_one_wins(self, store):
        """Two threads (two connections) race different overrides; the
        check and the write are one transaction, so exactly one lands."""
        original = _decision()
        store.put_verdict(original)
        bodies = [_body(reviewer="alice"), _body(reviewer="bob")]
        barrier = threading.Barrier(2)
        results: dict[str, str] = {}

        def attempt(body: dict) -> None:
            override = _override_for(body)
            barrier.wait()
            results[body["reviewer"]] = store.record_override(
                "d1", override, lambda current: _expected_child(current, body)
            )

        threads = [threading.Thread(target=attempt, args=(b,)) for b in bodies]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results.values()) == sorted([OVERRIDE_RECORDED, OVERRIDE_CONFLICT])
        winner = next(r for r, out in results.items() if out == OVERRIDE_RECORDED)
        assert _stored(store, "override-d1")["outcome"]["override"]["by"] == winner
        assert _row_count(store) == 2

    def test_write_lock_held_from_first_read_to_insert(self, store, monkeypatch):
        """Ruling 2: the check and the write are one transaction. A second
        connection cannot take the write lock while the override is read
        for its check, nor while its child is built for the insert."""
        store.put_verdict(_decision())
        probes: list[str] = []

        def another_writer_is_locked_out(when: str) -> None:
            other = sqlite3.connect(store.path, timeout=0)
            try:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    other.execute("BEGIN IMMEDIATE")
            finally:
                other.close()
            probes.append(when)

        real_recorded = store._recorded_overrides

        def recorded_under_lock(*args, **kwargs):
            another_writer_is_locked_out("check")
            return real_recorded(*args, **kwargs)

        monkeypatch.setattr(store, "_recorded_overrides", recorded_under_lock)

        def build(current):
            another_writer_is_locked_out("insert")
            return _expected_child(current, _body())

        statements: list[str] = []
        conn = store._get_conn()
        conn.set_trace_callback(statements.append)
        try:
            assert store.record_override("d1", _override_for(_body()), build) == OVERRIDE_RECORDED
        finally:
            conn.set_trace_callback(None)
        assert probes == ["check", "insert"]
        # One transaction, not two that each hold the lock at a probe: the
        # verdict read and the child insert sit between the only BEGIN and
        # the only COMMIT, with nothing ended in between.
        ends = [i for i, st in enumerate(statements) if st.split()[0] in ("COMMIT", "ROLLBACK", "END")]
        begins = [i for i, st in enumerate(statements) if st.startswith("BEGIN")]
        assert begins == [0] and statements[0] == "BEGIN IMMEDIATE"
        assert ends == [len(statements) - 1] and statements[-1] == "COMMIT"
        assert statements[1].startswith("SELECT content FROM verdicts")
        assert any(st.startswith("INSERT INTO verdicts") for st in statements)

    def test_store_level_not_found(self, store):
        def build(current):  # pragma: no cover - must not be called
            raise AssertionError("no child for a missing verdict")
        assert store.record_override("nope", _override_for(_body()), build) == OVERRIDE_NOT_FOUND


# -- Retention --


class TestRetention:
    def _old(self, days: int) -> datetime:
        return datetime.now(timezone.utc) - timedelta(days=days)

    async def test_child_keeps_the_original(self, store, client):
        """reverses / outcome_of retain their target (decision 3): an old
        original stays while its recent override child is kept."""
        store.put_verdict(_decision(created_at=self._old(400)))
        recent = self._old(1).isoformat()
        assert (await client.post(
            "/verdicts/d1/override", json=_body(timestamp=recent)
        )).status_code == 200
        store.run_retention()
        assert _stored(store, "d1") is not None
        assert _stored(store, "override-d1") is not None

    def test_without_child_the_original_is_pruned(self, store):
        """Control: the same old original alone is pruned."""
        store.put_verdict(_decision(created_at=self._old(400)))
        store.run_retention()
        assert _stored(store, "d1") is None
