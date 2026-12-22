"""opensrm-5lo1: the outcome in effect and ``reversed``, derived on reads.

Fixture provenance. Every expectation below comes from one of these, not
from the implementation:

- verdict-wire-shape.md decision 2 (nthlayer/docs/superpowers/decisions/):
  an outcome is a child, never a mutation; core derives ``reversed`` and
  the outcome in effect from a decision's children and returns them on
  ``GET /verdicts/{id}`` and on list reads.
- OPENSRM-TELEMETRY-ADDENDUM-v2.md §4.6 C2: a decision is reversed when at
  least one reversal names it; further reversals do not count it again.
- §4.6 C3: of several outcomes naming one decision, the latest Timestamp is
  in effect; on equal Timestamps, the one received last by the store of
  record.
- The owner's rulings of 2026-12-08 on 5lo1: overlay ``outcome`` plus a
  ``derived = {reversed, outcome_in_effect_id}`` block on every verdict
  dict read (get_verdict, query_verdicts, ancestors_of, descendants_of);
  ``Store.get`` stays raw; legacy children (direct
  ``parent_ids`` children of type ``outcome_resolution``, no relation rows)
  count; children win over the stored outcome; with none, the stored
  outcome stands.
- The owner's ruling 3 of 2026-12-09 on opensrm-9pz6: a verdict overridden
  in place by a core before 9pz6 (stored ``outcome.status`` overridden)
  reads ``reversed = true``, with no migration. Such a row is common's
  ``to_dict`` of the verdict with that outcome, which is what common's
  ``apply_override_to_verdict`` wrote through the removed update_outcome.

Shapes: canonical verdicts are common's ``to_dict`` of a common ``Verdict``.
The legacy child is the dict core's ``POST /verdicts/{id}/outcome`` built
before 5lo1 (server.py at core a42716f, quoted in decision 2's "core
itself" row): ``{id: out-<id>, type: outcome_resolution, service,
created_at, parent_ids: [<id>], chain_depth, pipeline_latency_ms,
outcome_status, resolution, reasoning}`` and no ``outcome`` key.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import (
    Judgment,
    Outcome,
    Producer,
    Relation,
    Subject,
    Verdict,
)
from nthlayer_common.verdicts.serialise import from_dict, to_dict

from nthlayer_core.server import app, set_store
from nthlayer_core.store import Store

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def _at(hour: int) -> datetime:
    return T0.replace(hour=hour)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "derived.db")
    yield s
    s.close()


@pytest.fixture
async def client(store):
    set_store(store)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    set_store(None)


def _decision(vid: str, *, status: str = "pending", ts: datetime = T0, parent_ids=None) -> dict:
    """A canonical decision verdict: common's to_dict of a common Verdict."""
    return to_dict(
        Verdict(
            id=vid,
            version=1,
            timestamp=ts,
            producer=Producer(system="fraud-detect"),
            subject=Subject(type="agent_output", ref="txn-1", summary="flagged", service="pay"),
            judgment=Judgment(action="flag", confidence=0.9),
            outcome=Outcome(status=status),
            verdict_type="triage",
            parent_ids=list(parent_ids or []),
            service="pay",
        )
    )


def _child(cid: str, target: str, kind: str, *, ts: datetime, status: str = "confirmed",
           resolution: str | None = None) -> dict:
    """A canonical child naming ``target`` by a ``kind`` relation."""
    return to_dict(
        Verdict(
            id=cid,
            version=1,
            timestamp=ts,
            producer=Producer(system="retro"),
            subject=Subject(type="review", ref=target, summary="resolution"),
            judgment=Judgment(action="approve", confidence=0.5),
            outcome=Outcome(status=status, resolution=resolution),
            verdict_type="outcome_resolution",
            relations=[Relation(kind=kind, id=target, target_kind="verdict")],
        )
    )


def _legacy_child(target: str, *, ts: datetime, status: str = "confirmed",
                  resolution: str | None = None, cid: str | None = None) -> dict:
    """The pre-5lo1 /outcome child: top-level outcome_status, no ``outcome``."""
    return {
        "id": cid or f"out-{target}",
        "type": "outcome_resolution",
        "service": "pay",
        "created_at": ts.isoformat(),
        "parent_ids": [target],
        "chain_depth": 1,
        "pipeline_latency_ms": None,
        "outcome_status": status,
        "resolution": resolution,
        "reasoning": "operator checked",
    }


def _stored_content(store: Store, vid: str) -> dict:
    conn = sqlite3.connect(store.path)
    try:
        row = conn.execute("SELECT content FROM verdicts WHERE id = ?", (vid,)).fetchone()
    finally:
        conn.close()
    return json.loads(row[0])


# -- Which children count (ruling 3) --


class TestOutcomeChildren:
    def test_child_by_outcome_of_is_in_effect(self, store):
        """Decision 2: a child naming the decision by outcome_of supplies the
        outcome; the stored ``pending`` no longer reads."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(10), status="overridden",
                                 resolution="wrong call"))
        got = store.get_verdict("d1")
        assert got["outcome"]["status"] == "overridden"
        assert got["outcome"]["resolution"] == "wrong call"
        assert got["derived"] == {"reversed": False, "outcome_in_effect_id": "c1"}

    def test_legacy_child_counts(self, store):
        """Ruling 3(b): a pre-5lo1 child, found only through parent_ids, with
        its status read from top-level outcome_status."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_legacy_child("d1", ts=_at(10), status="partial", resolution="half"))
        got = store.get_verdict("d1")
        assert got["outcome"] == {"status": "partial", "resolution": "half"}
        assert got["derived"]["outcome_in_effect_id"] == "out-d1"

    def test_chain_child_of_other_type_is_not_an_outcome(self, store):
        """Ruling 3(b) counts direct children of type outcome_resolution only:
        an ordinary chain successor does not resolve its parent."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_decision("d2", status="confirmed", parent_ids=["d1"]))
        got = store.get_verdict("d1")
        assert got["outcome"]["status"] == "pending"
        assert got["derived"]["outcome_in_effect_id"] is None

    def test_legacy_grandchild_is_not_an_outcome(self, store):
        """Ruling 3(b): lineage hop 1 only. An outcome_resolution two hops
        down resolves the intermediate verdict, not the root."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_decision("d2", parent_ids=["d1"]))
        store.put_verdict(_legacy_child("d2", ts=_at(10), status="overridden"))
        assert store.get_verdict("d1")["derived"]["outcome_in_effect_id"] is None
        assert store.get_verdict("d2")["derived"]["outcome_in_effect_id"] == "out-d2"

    def test_mixed_kinds_latest_wins(self, store):
        """Ruling 3 + C3: a legacy child and a relation child compete on
        Timestamp alike; the later one is in effect whichever kind it is."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c-new", "d1", "outcome_of", ts=_at(12), status="overridden"))
        store.put_verdict(_legacy_child("d1", ts=_at(11), status="confirmed"))
        got = store.get_verdict("d1")
        assert got["derived"]["outcome_in_effect_id"] == "c-new"
        assert got["outcome"]["status"] == "overridden"

        store.put_verdict(_decision("d2"))
        store.put_verdict(_child("c-old", "d2", "outcome_of", ts=_at(10), status="overridden"))
        store.put_verdict(_legacy_child("d2", ts=_at(11), status="confirmed"))
        got = store.get_verdict("d2")
        assert got["derived"]["outcome_in_effect_id"] == "out-d2"
        assert got["outcome"] == {"status": "confirmed", "resolution": None}

    def test_child_found_both_ways_counts_once(self, store):
        """Ruling 3: dedupe. A child with parent_ids AND an outcome_of
        relation (the shape /outcome writes this release) is one child: a
        later receipt of another child at the same Timestamp still wins."""
        store.put_verdict(_decision("d1"))
        both = _child("c-both", "d1", "outcome_of", ts=_at(10), status="overridden")
        both["parent_ids"] = ["d1"]
        store.put_verdict(both)
        store.put_verdict(_child("c-later", "d1", "outcome_of", ts=_at(10), status="confirmed"))
        got = store.get_verdict("d1")
        assert got["derived"]["outcome_in_effect_id"] == "c-later"

    def test_a_legacy_child_with_another_relation_kind_still_counts(self, store):
        """Ruling 3 as clarified (Rob, 2026-12-08): only an outcome_of
        relation takes a chain child off the legacy path; an annotates
        relation to another verdict does not."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_decision("note-target"))
        legacy = _legacy_child("d1", ts=_at(10), status="incorrect")
        legacy["relations"] = [{"kind": "annotates", "id": "note-target", "target_kind": "verdict"}]
        store.put_verdict(legacy)
        got = store.get_verdict("d1")
        assert (got["derived"]["outcome_in_effect_id"], got["outcome"]["status"]) == ("out-d1", "incorrect")

    def test_relation_child_does_not_resolve_its_chain_parent(self, store):
        """Ruling 3: a legacy child is one with no relation rows. A child
        whose outcome_of names d1 resolves d1 only, even when its parent_ids
        names another verdict."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_decision("p1"))
        child = _child("c1", "d1", "outcome_of", ts=_at(10), status="incorrect")
        child["parent_ids"] = ["p1"]
        store.put_verdict(child)
        assert {v: store.get_verdict(v)["derived"]["outcome_in_effect_id"] for v in ("d1", "p1")} == {
            "d1": "c1", "p1": None}
        assert store.get_verdict("p1")["outcome"]["status"] == "pending"


# -- C3: which child is in effect --


class TestOutcomeInEffect:
    def test_latest_timestamp_wins_not_latest_receipt(self, store):
        """C3: the latest Timestamp is in effect, even when an older-stamped
        outcome is received after it."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c-late", "d1", "outcome_of", ts=_at(15), status="confirmed"))
        store.put_verdict(_child("c-early", "d1", "outcome_of", ts=_at(10), status="overridden"))
        got = store.get_verdict("d1")
        assert got["derived"]["outcome_in_effect_id"] == "c-late"
        assert got["outcome"]["status"] == "confirmed"

    def test_equal_timestamps_last_received_wins(self, store):
        """C3: on equal Timestamps the one received last by the store of
        record. Ids are chosen so id order is the reverse of receipt order."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c-z", "d1", "outcome_of", ts=_at(10), status="confirmed"))
        store.put_verdict(_child("c-a", "d1", "outcome_of", ts=_at(10), status="overridden"))
        got = store.get_verdict("d1")
        assert got["derived"]["outcome_in_effect_id"] == "c-a"
        assert got["outcome"]["status"] == "overridden"

    def test_equal_instants_in_different_offsets_are_a_tie(self, store):
        """C3 compares Timestamps as instants: 11:00+01:00 is 10:00Z, so the
        two tie and receipt order decides."""
        store.put_verdict(_decision("d1"))
        first = _child("c-utc", "d1", "outcome_of", ts=_at(10), status="confirmed")
        second = _child("c-plus1", "d1", "outcome_of", ts=_at(10), status="overridden")
        second["created_at"] = "2026-12-01T11:00:00+01:00"
        store.put_verdict(first)
        store.put_verdict(second)
        assert store.get_verdict("d1")["derived"]["outcome_in_effect_id"] == "c-plus1"

    def test_naive_timestamp_is_read_as_utc(self, store):
        """C3 compares instants. A legacy child may carry a naive created_at
        (core checked only presence); read as UTC, 12:00 naive is later than
        10:00Z, and a mix of naive and aware still compares."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_legacy_child("d1", ts=_at(12), status="partial"))
        aware = _child("c-aware", "d1", "outcome_of", ts=_at(10), status="confirmed")
        store.put_verdict(aware)
        conn = sqlite3.connect(store.path)
        try:
            conn.execute(
                "UPDATE verdicts SET content = json_set(content, '$.created_at', ?) WHERE id = ?",
                ("2026-12-01T12:00:00", "out-d1"),
            )
            conn.commit()
        finally:
            conn.close()
        got = store.get_verdict("d1")
        assert got["derived"]["outcome_in_effect_id"] == "out-d1"
        assert got["outcome"]["status"] == "partial"

    def test_no_children_stored_outcome_stands(self, store):
        """Ruling 4: with no outcome child the stored outcome is returned as is."""
        store.put_verdict(_decision("d1", status="confirmed"))
        got = store.get_verdict("d1")
        assert got["outcome"] == _decision("d1", status="confirmed")["outcome"]
        assert got["derived"] == {"reversed": False, "outcome_in_effect_id": None}

    def test_no_children_in_place_override_stands(self, store):
        """Ruling 4: an outcome a pre-9pz6 /override set in place stands
        when there is no child; 9pz6 ruling 3: it reads reversed."""
        store.put_verdict(_decision("d1", status="overridden"))
        got = store.get_verdict("d1")
        assert got["outcome"]["status"] == "overridden"
        assert got["derived"] == {"reversed": True, "outcome_in_effect_id": None}

    def test_child_wins_over_in_place_override(self, store):
        """Ruling 4: children win. A child, whatever its Timestamp, is in
        effect over an outcome mutated in place; the in-place override
        still counts as a reversal (9pz6 ruling 3)."""
        store.put_verdict(_decision("d1", status="overridden"))
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(1), status="confirmed"))
        got = store.get_verdict("d1")
        assert got["outcome"]["status"] == "confirmed"
        assert got["derived"] == {"reversed": True, "outcome_in_effect_id": "c1"}

    def test_overridden_child_is_not_itself_reversed(self, store):
        """9pz6 ruling 3 is about the overridden decision: a child that
        stores status overridden about its target is not reversed itself."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(1), status="overridden"))
        store.put_verdict(_child("r1", "d1", "reverses", ts=_at(2), status="overridden"))
        assert store.get_verdict("c1")["derived"]["reversed"] is False
        assert store.get_verdict("r1")["derived"]["reversed"] is False


# -- C2: reversed --


class TestReversed:
    def test_not_reversed_without_a_reversal(self, store):
        """C2: no reversal names it, so not reversed."""
        store.put_verdict(_decision("d1"))
        assert store.get_verdict("d1")["derived"]["reversed"] is False

    def test_one_reversal_reverses(self, store):
        """C2: at least one reversal naming the decision."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("r1", "d1", "reverses", ts=_at(10)))
        assert store.get_verdict("d1")["derived"]["reversed"] is True

    def test_two_reversals_count_once(self, store):
        """C2: further reversals do not count it again: a boolean, not 2."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("r1", "d1", "reverses", ts=_at(10)))
        store.put_verdict(_child("r2", "d1", "reverses", ts=_at(11)))
        assert store.get_verdict("d1")["derived"]["reversed"] is True

    def test_reversal_is_not_an_outcome(self, store):
        """Decision 3: ``reverses`` and ``outcome_of`` are distinct kinds; a
        reversal child does not supply the outcome in effect."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("r1", "d1", "reverses", ts=_at(10), status="overridden"))
        got = store.get_verdict("d1")
        assert got["outcome"]["status"] == "pending"
        assert got["derived"]["outcome_in_effect_id"] is None

    def test_reversal_of_another_verdict_does_not_count(self, store):
        """C2: the reversal must name this decision."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_decision("d2"))
        store.put_verdict(_child("r1", "d2", "reverses", ts=_at(10)))
        assert store.get_verdict("d1")["derived"]["reversed"] is False


# -- Ruling 1: every read that returns verdict dicts --


class TestReadSurfaces:
    def test_query_verdicts_derives_each_in_a_page(self, store):
        """Ruling 1: list reads carry the overlay per verdict, each from its
        own children."""
        store.put_verdict(_decision("d1", ts=_at(1)))
        store.put_verdict(_decision("d2", ts=_at(2)))
        store.put_verdict(_decision("d3", ts=_at(3), status="confirmed"))
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(10), status="overridden"))
        store.put_verdict(_legacy_child("d2", ts=_at(11), status="partial"))
        store.put_verdict(_child("r3", "d3", "reverses", ts=_at(12)))

        page = {v["id"]: v for v in store.query_verdicts(verdict_type="triage")}
        assert sorted(page) == ["d1", "d2", "d3"]
        assert page["d1"]["outcome"]["status"] == "overridden"
        assert page["d1"]["derived"] == {"reversed": False, "outcome_in_effect_id": "c1"}
        assert page["d2"]["outcome"]["status"] == "partial"
        assert page["d2"]["derived"] == {"reversed": False, "outcome_in_effect_id": "out-d2"}
        assert page["d3"]["outcome"]["status"] == "confirmed"
        assert page["d3"]["derived"] == {"reversed": True, "outcome_in_effect_id": None}

    def test_every_listed_verdict_carries_derived(self, store):
        """Ruling 1: the block is on every returned verdict, children too."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_legacy_child("d1", ts=_at(10)))
        rows = store.query_verdicts()
        assert len(rows) == 2
        assert all(set(r["derived"]) == {"reversed", "outcome_in_effect_id"} for r in rows)

    def test_ancestors_of_derives(self, store):
        """Ruling 1: ancestors_of returns the root with its outcome in effect."""
        store.put_verdict(_decision("root"))
        store.put_verdict(_decision("mid", parent_ids=["root"]))
        store.put_verdict(_child("c-root", "root", "outcome_of", ts=_at(10), status="overridden"))
        ancestors = {v["id"]: v for v in store.ancestors_of("mid")}
        assert sorted(ancestors) == ["root"]
        assert ancestors["root"]["outcome"]["status"] == "overridden"
        assert ancestors["root"]["derived"]["outcome_in_effect_id"] == "c-root"

    def test_descendants_of_derives(self, store):
        """Ruling 1: descendants_of returns each descendant with its own."""
        store.put_verdict(_decision("root"))
        store.put_verdict(_decision("mid", parent_ids=["root"]))
        store.put_verdict(_legacy_child("mid", ts=_at(10), status="overridden"))
        store.put_verdict(_child("r-mid", "mid", "reverses", ts=_at(11)))
        desc = {v["id"]: v for v in store.descendants_of("root")}
        assert sorted(desc) == ["mid", "out-mid"]
        assert desc["mid"]["outcome"] == {"status": "overridden", "resolution": None}
        assert desc["mid"]["derived"] == {"reversed": True, "outcome_in_effect_id": "out-mid"}

    def test_store_get_stays_raw(self, store):
        """Ruling 1, 9pz6 ruling 4: Store.get returns the stored outcome,
        never the one in effect."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(10), status="overridden"))
        assert store.get("d1").outcome.status == "pending"

    def test_stored_row_unchanged_by_reads(self, store):
        """Ruling 1: the stored row is never changed by a derived read."""
        decision = _decision("d1")
        store.put_verdict(decision)
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(10), status="overridden"))
        store.put_verdict(_child("r1", "d1", "reverses", ts=_at(11)))
        store.get_verdict("d1")
        store.query_verdicts()
        store.descendants_of("d1")
        assert _stored_content(store, "d1") == decision
        assert "derived" not in _stored_content(store, "d1")

    def test_overlay_is_not_shared_between_reads(self, store):
        """Ruling 1: mutating one read's overlaid outcome leaves the next
        read, and the child, as they were."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(10), status="overridden"))
        first = store.get_verdict("d1")
        first["outcome"]["status"] = "scribbled"
        assert store.get_verdict("d1")["outcome"]["status"] == "overridden"
        assert store.get_verdict("c1")["outcome"]["status"] == "overridden"

    def test_derived_reads_still_load_with_from_dict(self, store):
        """common's from_dict ignores the ``derived`` key, so Store.query and
        by_lineage (which load derived reads) see the outcome in effect."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_decision("d2", parent_ids=["d1"]))
        store.put_verdict(_child("c1", "d1", "outcome_of", ts=_at(10), status="overridden"))
        assert from_dict(store.get_verdict("d1")).outcome.status == "overridden"
        up = store.by_lineage("d2", direction="up")
        assert [v.id for v in up] == ["d1"]
        assert up[0].outcome.status == "overridden"


# -- POST /verdicts/{id}/outcome (ruling 2) --


# The top-level fields the /outcome child carries besides to_dict's nested
# ones, all of them to_dict's own; parent_ids keeps it a lineage descendant (opensrm-i0jq).
_TOP_LEVEL_KEPT = ("type", "created_at", "parent_ids", "chain_depth", "pipeline_latency_ms", "service")
# The outcome no longer mirrored to the top level (opensrm-i0jq).
_MIRROR_DROPPED = ("outcome_status", "resolution", "reasoning")


# What POST /verdicts stores as created_at without checking it: a string
# that is not ISO-8601 (the ValueError path) and a JSON number (not a string).
_UNDATED = ["not-a-date", 123]
assert len(_UNDATED) == 2


class TestUnparseableTimestamp:
    @pytest.mark.parametrize("bad_ts", _UNDATED)
    async def test_any_undated_child_ranks_below_a_dated_one(self, client, store, bad_ts):
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c-dated", "d1", "outcome_of", ts=_at(10), status="confirmed"))
        bad = _child("c-bad", "d1", "outcome_of", ts=_at(20), status="incorrect")
        bad["created_at"] = bad_ts
        assert (await client.post("/verdicts", json=bad)).status_code == 201
        r = await client.get("/verdicts/d1")
        assert r.status_code == 200
        assert r.json()["derived"]["outcome_in_effect_id"] == "c-dated"

    async def test_a_child_with_a_bad_timestamp_ranks_below_a_dated_one(self, client, store):
        """POST /verdicts stores created_at as sent, so a child's Timestamp can
        fail to parse. Reading its decision must not fail, and C3 can only
        rank a child it can date: the dated child stays in effect even though
        the undated one was received later."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_child("c-dated", "d1", "outcome_of", ts=_at(10), status="confirmed"))
        bad = _child("c-bad", "d1", "outcome_of", ts=_at(20), status="incorrect")
        bad["created_at"] = "not-a-date"
        assert (await client.post("/verdicts", json=bad)).status_code == 201
        r = await client.get("/verdicts/d1")
        assert r.status_code == 200
        assert (r.json()["derived"]["outcome_in_effect_id"], r.json()["outcome"]["status"]) == (
            "c-dated", "confirmed")

    async def test_among_undated_children_the_later_receipt_wins(self, client, store):
        store.put_verdict(_decision("d1"))
        for cid, status in (("c-bad-1", "confirmed"), ("c-bad-2", "incorrect")):
            child = _child(cid, "d1", "outcome_of", ts=_at(10), status=status)
            child["created_at"] = "not-a-date"
            assert (await client.post("/verdicts", json=child)).status_code == 201
        r = await client.get("/verdicts/d1")
        assert r.json()["derived"]["outcome_in_effect_id"] == "c-bad-2"


_RECORDED_AT = datetime(2026, 12, 9, 12, 30, tzinfo=timezone.utc)


class _FrozenClock(datetime):
    """server.datetime with now() pinned, so the whole child can be compared."""

    @classmethod
    def now(cls, tz=None):
        return _RECORDED_AT if tz is not None else _RECORDED_AT.replace(tzinfo=None)


class TestPostOutcome:
    async def test_child_is_the_whole_expected_record(self, client, store, monkeypatch):
        """Ruling 2: the stored child is exactly common's to_dict of the
        resolution Verdict and nothing else: since opensrm-i0jq no top-level
        outcome mirror. Compared whole, with the clock fixed, so no field the
        handler writes can drift unasserted."""
        assert len(_TOP_LEVEL_KEPT) == 6
        assert len(_MIRROR_DROPPED) == 3
        monkeypatch.setattr("nthlayer_core.server.datetime", _FrozenClock)
        store.put_verdict(_decision("d1"))
        r = await client.post(
            "/verdicts/d1/outcome",
            json={"outcome_status": "overridden", "resolution": "fraud", "reasoning": "chargeback",
                  "pipeline_latency_ms": 42},
        )
        assert r.status_code == 201
        assert r.json() == {"id": "out-d1"}

        expected = to_dict(
            Verdict(
                id="out-d1",
                version=1,
                timestamp=_RECORDED_AT,
                producer=Producer(system="nthlayer-core"),
                subject=Subject(type="custom", ref="d1", summary="Outcome of verdict d1", service="pay"),
                # Confidence 0.0 keeps a core-written resolution record out of
                # any high-confidence sample.
                judgment=Judgment(action="custom", confidence=0.0, reasoning="chargeback"),
                outcome=Outcome(status="overridden", resolution="fraud", closed_at=_RECORDED_AT),
                verdict_type="outcome_resolution",
                pipeline_latency_ms=42,
                chain_depth=1,
                parent_ids=["d1"],
                service="pay",
                relations=[Relation(kind="outcome_of", id="d1", target_kind="verdict")],
            )
        )
        # Core's stamp, beside to_dict's fields [opensrm-xgm4]. The test
        # client runs with no tokens file, so the caller is anonymous.
        expected["recorded_by"] = "anonymous"
        stored = _stored_content(store, "out-d1")
        assert stored == expected
        assert set(_TOP_LEVEL_KEPT) <= set(stored)
        assert not set(_MIRROR_DROPPED) & set(stored)
        assert from_dict(stored).relations == [Relation(kind="outcome_of", id="d1", target_kind="verdict")]
        assert store.relations_to("d1") == [
            {"source_id": "out-d1", "kind": "outcome_of", "target_id": "d1", "target_kind": "verdict"}
        ]

    async def test_child_is_dated_now_for_c3(self, client, store):
        """C3 ranks outcome children by timestamp, so the /outcome child must
        carry the time it was recorded: it beats a child dated earlier and
        loses to one dated later."""
        store.put_verdict(_decision("d1"))
        # Pending, so the route stays open to the /outcome below [opensrm-c4f3].
        store.put_verdict(_child("c-past", "d1", "outcome_of", ts=datetime(2000, 1, 1, tzinfo=timezone.utc),
                                 status="pending"))
        before = datetime.now(timezone.utc)
        assert (await client.post("/verdicts/d1/outcome", json={"outcome_status": "partial"})).status_code == 201
        after = datetime.now(timezone.utc)
        assert before <= datetime.fromisoformat(_stored_content(store, "out-d1")["created_at"]) <= after
        assert (await client.get("/verdicts/d1")).json()["derived"]["outcome_in_effect_id"] == "out-d1"

        store.put_verdict(_child("c-future", "d1", "outcome_of", ts=datetime(2999, 1, 1, tzinfo=timezone.utc)))
        assert (await client.get("/verdicts/d1")).json()["derived"]["outcome_in_effect_id"] == "c-future"

    async def test_default_status_is_confirmed(self, client, store):
        """Ruling 2: body ``outcome_status`` defaults to ``confirmed``."""
        store.put_verdict(_decision("d1"))
        assert (await client.post("/verdicts/d1/outcome", json={})).status_code == 201
        stored = _stored_content(store, "out-d1")
        assert stored["outcome"]["status"] == "confirmed"

    async def test_get_original_reads_the_childs_outcome(self, client, store):
        """Decision 2: after /outcome, GET of the original returns the
        outcome in effect; the original stops reading pending."""
        store.put_verdict(_decision("d1"))
        await client.post("/verdicts/d1/outcome", json={"outcome_status": "overridden"})
        body = (await client.get("/verdicts/d1")).json()
        assert body["outcome"]["status"] == "overridden"
        assert body["derived"] == {"reversed": False, "outcome_in_effect_id": "out-d1"}
        assert _stored_content(store, "d1")["outcome"]["status"] == "pending"

    async def test_list_and_lineage_routes_carry_derived(self, client, store):
        """Ruling 1: GET /verdicts, /ancestors and /descendants overlay too."""
        store.put_verdict(_decision("d1"))
        store.put_verdict(_decision("d2", parent_ids=["d1"]))
        await client.post("/verdicts/d1/outcome", json={"outcome_status": "partial", "id": "o1"})
        listed = {v["id"]: v for v in (await client.get("/verdicts")).json()}
        assert listed["d1"]["outcome"]["status"] == "partial"
        ancestors = (await client.get("/verdicts/d2/ancestors")).json()
        assert [a["id"] for a in ancestors] == ["d1"]
        assert ancestors[0]["derived"]["outcome_in_effect_id"] == "o1"
        desc = {v["id"]: v for v in (await client.get("/verdicts/d1/descendants")).json()}
        assert sorted(desc) == ["d2", "o1"]
        assert desc["d2"]["derived"] == {"reversed": False, "outcome_in_effect_id": None}

    async def test_missing_original_is_404(self, client):
        """Ruling 2: keep the 404."""
        r = await client.post("/verdicts/nope/outcome", json={})
        assert r.status_code == 404

    async def test_duplicate_child_id_is_409(self, client, store):
        """Ruling 2: keep the 409 duplicate on the default id."""
        store.put_verdict(_decision("d1"))
        assert (await client.post("/verdicts/d1/outcome", json={})).status_code == 201
        r = await client.post("/verdicts/d1/outcome", json={"outcome_status": "overridden"})
        assert r.status_code == 409
        assert r.json()["error"] == "duplicate"

    async def test_second_outcome_over_a_confirmed_one_is_refused(self, client, store):
        """A second /outcome, its own id, over one in effect: 422
        outcome_not_open, nothing written, the first stays in effect
        [opensrm-c4f3]. C3's latest-wins ranking itself is pinned by the
        store-written children above."""
        store.put_verdict(_decision("d1"))
        first = await client.post("/verdicts/d1/outcome", json={"outcome_status": "confirmed"})
        assert first.status_code == 201
        second = await client.post("/verdicts/d1/outcome", json={"outcome_status": "incorrect", "id": "o2"})
        assert second.status_code == 422
        assert second.json() == {"error": "outcome_not_open"}
        assert store.get("o2") is None
        body = (await client.get("/verdicts/d1")).json()
        assert body["derived"]["outcome_in_effect_id"] == "out-d1"
        assert body["outcome"]["status"] == "confirmed"
