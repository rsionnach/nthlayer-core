"""Tests for the unified core store."""

import threading
from datetime import datetime, timedelta, timezone

import pytest

from nthlayer_core.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


class TestSchema:
    """Verify all 8 tables + lineage + schema_meta exist."""

    EXPECTED_TABLES = [
        "verdicts",
        "assessments",
        "cases",
        "change_freezes",
        "heartbeats",
        "component_state",
        "suppressions",
        "rekor_anchors",
        "lineage",
        "relations",
        "schema_meta",
    ]

    def test_all_tables_created(self, store):
        for table in self.EXPECTED_TABLES:
            assert store.table_exists(table), f"Table {table} missing"

    def test_rekor_anchors_exists_empty(self, store):
        """v1.5 forward compat: rekor_anchors table exists but is empty."""
        conn = store._get_conn()
        count = conn.execute("SELECT COUNT(*) FROM rekor_anchors").fetchone()[0]
        assert count == 0

    def test_schema_version(self, store):
        conn = store._get_conn()
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        assert row["value"] == "1.11.0"

    def test_wal_mode(self, store):
        conn = store._get_conn()
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode == "wal"


class TestVerdicts:
    def _make_verdict(self, **overrides):
        now = datetime.now(timezone.utc).isoformat()
        base = {
            "id": f"vrd-test-{id(overrides):08x}",
            "type": "action_request",
            "service": "payment-api",
            "created_at": now,
            "pipeline_latency_ms": 100,
            "chain_depth": 0,
            "parent_ids": [],
            "content": "test verdict",
        }
        base.update(overrides)
        return base

    def test_put_and_get(self, store):
        v = self._make_verdict(id="vrd-test-001")
        store.put_verdict(v)
        result = store.get_verdict("vrd-test-001")
        assert result is not None
        assert result["id"] == "vrd-test-001"
        assert result["service"] == "payment-api"

    def test_get_missing_returns_none(self, store):
        assert store.get_verdict("nonexistent") is None

    def test_query_by_service(self, store):
        store.put_verdict(self._make_verdict(id="v1", service="fraud-detect"))
        store.put_verdict(self._make_verdict(id="v2", service="payment-api"))
        store.put_verdict(self._make_verdict(id="v3", service="fraud-detect"))
        results = store.query_verdicts(service="fraud-detect")
        assert len(results) == 2
        assert all(r["service"] == "fraud-detect" for r in results)

    def test_query_by_type(self, store):
        store.put_verdict(self._make_verdict(id="v1", type="action_request"))
        store.put_verdict(self._make_verdict(id="v2", type="quality_breach"))
        results = store.query_verdicts(verdict_type="quality_breach")
        assert len(results) == 1
        assert results[0]["type"] == "quality_breach"

    def test_query_limit(self, store):
        for i in range(10):
            store.put_verdict(self._make_verdict(id=f"v{i}"))
        results = store.query_verdicts(limit=3)
        assert len(results) == 3

    def test_query_by_date_range(self, store):
        store.put_verdict(self._make_verdict(id="v-old", created_at="2026-01-01T00:00:00Z"))
        store.put_verdict(self._make_verdict(id="v-mid", created_at="2026-06-01T00:00:00Z"))
        store.put_verdict(self._make_verdict(id="v-new", created_at="2026-12-01T00:00:00Z"))
        results = store.query_verdicts(created_after="2026-03-01T00:00:00Z", created_before="2026-09-01T00:00:00Z")
        assert len(results) == 1
        assert results[0]["id"] == "v-mid"

    def _put_ordered(self, store):
        """Three verdicts, two sharing a created_at so the id tiebreak decides."""
        store.put_verdict(self._make_verdict(id="v-b", created_at="2026-06-01T00:00:00Z"))
        store.put_verdict(self._make_verdict(id="v-c", created_at="2026-06-01T00:00:00Z"))
        store.put_verdict(self._make_verdict(id="v-a", created_at="2026-01-01T00:00:00Z"))

    def test_query_default_order_is_newest_first(self, store):
        """[opensrm-6imd] Default unchanged: newest first, ties by id descending."""
        self._put_ordered(store)
        assert [r["id"] for r in store.query_verdicts()] == ["v-c", "v-b", "v-a"]

    def test_query_order_desc(self, store):
        self._put_ordered(store)
        assert [r["id"] for r in store.query_verdicts(order="desc")] == ["v-c", "v-b", "v-a"]

    def test_query_order_asc_oldest_first_ties_by_id(self, store):
        self._put_ordered(store)
        assert [r["id"] for r in store.query_verdicts(order="asc")] == ["v-a", "v-b", "v-c"]

    def test_query_order_asc_limit_takes_the_oldest(self, store):
        """The point of the bead: a window larger than limit yields its oldest rows."""
        self._put_ordered(store)
        assert [r["id"] for r in store.query_verdicts(order="asc", limit=2)] == ["v-a", "v-b"]

    @pytest.mark.parametrize("bad", ["ASC", "ascending", "", "1; DROP TABLE verdicts", None, ["asc"], {}])
    def test_query_bad_order_raises(self, store, bad):
        with pytest.raises(ValueError):
            store.query_verdicts(order=bad)

    def test_verdict_immutability(self, store):
        """Verdicts are immutable — duplicate ID raises IntegrityError."""
        v = self._make_verdict(id="vrd-immutable")
        store.put_verdict(v)
        with pytest.raises(Exception):
            store.put_verdict(v)


class TestLineage:
    def _make_verdict(self, vid, parent_ids=None):
        return {
            "id": vid,
            "type": "action_request",
            "service": "test",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "chain_depth": len(parent_ids or []),
            "parent_ids": parent_ids or [],
        }

    def test_direct_parent(self, store):
        store.put_verdict(self._make_verdict("A"))
        store.put_verdict(self._make_verdict("B", parent_ids=["A"]))
        ancestors = store.ancestors_of("B")
        assert len(ancestors) == 1
        assert ancestors[0]["id"] == "A"

    def test_transitive_closure(self, store):
        """A→B→C should give C ancestors [B, A]."""
        store.put_verdict(self._make_verdict("A"))
        store.put_verdict(self._make_verdict("B", parent_ids=["A"]))
        store.put_verdict(self._make_verdict("C", parent_ids=["B"]))
        ancestors = store.ancestors_of("C")
        assert len(ancestors) == 2
        ancestor_ids = [a["id"] for a in ancestors]
        assert "A" in ancestor_ids
        assert "B" in ancestor_ids

    def test_deep_chain(self, store):
        """Chain of 5: A→B→C→D→E."""
        store.put_verdict(self._make_verdict("A"))
        store.put_verdict(self._make_verdict("B", parent_ids=["A"]))
        store.put_verdict(self._make_verdict("C", parent_ids=["B"]))
        store.put_verdict(self._make_verdict("D", parent_ids=["C"]))
        store.put_verdict(self._make_verdict("E", parent_ids=["D"]))
        ancestors = store.ancestors_of("E")
        assert len(ancestors) == 4
        assert {a["id"] for a in ancestors} == {"A", "B", "C", "D"}

    def test_max_hops(self, store):
        store.put_verdict(self._make_verdict("A"))
        store.put_verdict(self._make_verdict("B", parent_ids=["A"]))
        store.put_verdict(self._make_verdict("C", parent_ids=["B"]))
        ancestors = store.ancestors_of("C", max_hops=1)
        assert len(ancestors) == 1
        assert ancestors[0]["id"] == "B"

    def test_descendants(self, store):
        store.put_verdict(self._make_verdict("A"))
        store.put_verdict(self._make_verdict("B", parent_ids=["A"]))
        store.put_verdict(self._make_verdict("C", parent_ids=["A"]))
        descendants = store.descendants_of("A")
        assert len(descendants) == 2
        assert {d["id"] for d in descendants} == {"B", "C"}

    def test_no_ancestors(self, store):
        store.put_verdict(self._make_verdict("A"))
        assert store.ancestors_of("A") == []

    def test_multiple_parents(self, store):
        """Verdict with two parents gets ancestors of both."""
        store.put_verdict(self._make_verdict("A"))
        store.put_verdict(self._make_verdict("B"))
        store.put_verdict(self._make_verdict("C", parent_ids=["A", "B"]))
        ancestors = store.ancestors_of("C")
        assert len(ancestors) == 2
        assert {a["id"] for a in ancestors} == {"A", "B"}

    def test_diamond_lineage_min_hop(self, store):
        """Diamond: Z→A, Z→B, A+B→C. C's hop to Z should be 2 (min), not 3."""
        store.put_verdict(self._make_verdict("Z"))
        store.put_verdict(self._make_verdict("A", parent_ids=["Z"]))
        store.put_verdict(self._make_verdict("B", parent_ids=["Z"]))
        store.put_verdict(self._make_verdict("C", parent_ids=["A", "B"]))
        # C has ancestors: A(1), B(1), Z(2 — min of A→Z+1=2, B→Z+1=2)
        ancestors = store.ancestors_of("C")
        assert len(ancestors) == 3
        assert {a["id"] for a in ancestors} == {"A", "B", "Z"}
        # max_hops=1 should get only direct parents
        direct = store.ancestors_of("C", max_hops=1)
        assert {a["id"] for a in direct} == {"A", "B"}
        # max_hops=2 should get Z too
        two_hops = store.ancestors_of("C", max_hops=2)
        assert {a["id"] for a in two_hops} == {"A", "B", "Z"}

    def test_descendants_of_an_assessment_id_returns_the_chain_that_names_it(self, store):
        """descendants_of answers for an ASSESSMENT id: the lineage table has
        no foreign key, so a verdict naming an assessment in ``parent_ids``
        is that assessment's descendant, and so is everything chained to it.

        nthlayer-workers leans on this in
        ``nthlayer_workers.learn.worker.fetch_incident_chain``: an incident's
        chain is every descendant of its correlation_snapshot assessment id.
        Shapes follow the producers: correlate posts the snapshot (kind
        correlation_snapshot, its breach verdict ids in ``data.parent_ids``);
        respond's first verdict names ``[snapshot id, *breach ids]`` in
        ``parent_ids`` and each later one names the verdict before it
        (nthlayer_workers/respond/agents/base.py ``_emit_verdict``); core's
        /outcome handler
        writes the ``out-<id>`` child [opensrm-brms].

        When opensrm-7t3q's typed relations replace this ``parent_ids``
        path, this test, that function, its workers test (nthlayer-workers
        tests/learn/test_incident_chain.py) and the front-door three-tier
        assertion change together.
        """
        from nthlayer_common.verdicts import create as verdict_create

        from nthlayer_core.server import _outcome_child

        # Built with common's create(), as measure and respond build theirs,
        # not with _make_verdict's bare dicts, so each verdict has the shape
        # its producer posts.
        def verdict(verdict_type, parent_ids, subject_type=None,
                    producer="nthlayer-respond"):
            # measure's breach is subject type "evaluation", producer
            # nthlayer-measure (nthlayer_workers/measure/verdict_shape.py);
            # a respond verdict's subject type is its role.
            v = verdict_create(
                subject={"type": subject_type or verdict_type, "ref": "inc-1",
                         "summary": verdict_type, "service": "checkout"},
                judgment={"action": "flag", "confidence": 0.8, "reasoning": "r"},
                producer={"system": producer},
            )
            v.verdict_type = verdict_type
            v.service = "checkout"
            v.parent_ids = list(parent_ids)
            store.put(v)
            return v.id

        breach = verdict("quality_breach", [], subject_type="evaluation",
                         producer="nthlayer-measure")
        snapshot = "csn-checkout-prod-0a1b2c3d"
        store.put_assessment({
            "id": snapshot,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "kind": "correlation_snapshot",
            "service": "checkout",
            "data": {"parent_ids": [breach]},
        })
        triage = verdict("triage", [snapshot, breach])
        investigation = verdict("investigation", [triage])
        remediation = verdict("remediation", [investigation])
        outcome = _outcome_child(remediation, store.get_verdict(remediation),
                                 {"outcome_status": "confirmed"}, child_id=f"out-{remediation}")
        store.put_verdict(outcome)
        unrelated = verdict("triage", [breach])

        got = store.descendants_of(snapshot)

        assert sorted(d["id"] for d in got) == sorted(
            [triage, investigation, remediation, outcome["id"]]
        )
        assert unrelated not in {d["id"] for d in got}


class TestCases:
    def _make_case(self, **overrides):
        base = {
            "id": f"case-{id(overrides):08x}",
            "kind": "approval_required",
            "priority": "P1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "underlying_verdict": "vrd-test-001",
            "service": "payment-api",
            "briefing": "Test case",
        }
        base.update(overrides)
        return base

    def test_put_and_get(self, store):
        c = self._make_case(id="case-001")
        store.put_case(c)
        result = store.get_case("case-001")
        assert result is not None
        assert result["kind"] == "approval_required"
        assert result["state"] == "pending"

    def test_lease_acquisition(self, store):
        store.put_case(self._make_case(id="case-lease"))
        expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        assert store.acquire_lease("case-lease", "operator-1", expires) is True
        result = store.get_case("case-lease")
        assert result["lease_holder"] == "operator-1"
        assert result["state"] == "leased"

    def test_concurrent_lease_one_wins(self, store):
        """Two concurrent lease attempts: exactly one succeeds."""
        store.put_case(self._make_case(id="case-race"))
        expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()

        results = []

        def try_lease(holder):
            results.append(store.acquire_lease("case-race", holder, expires))

        t1 = threading.Thread(target=try_lease, args=("op-1",))
        t2 = threading.Thread(target=try_lease, args=("op-2",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert results.count(True) == 1
        assert results.count(False) == 1

    def test_lease_expired_can_reacquire(self, store):
        store.put_case(self._make_case(id="case-expire"))
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        store.acquire_lease("case-expire", "op-1", past)
        # Lease expired, another operator can acquire
        future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        assert store.acquire_lease("case-expire", "op-2", future) is True

    # Which cases each filter finds [opensrm-r544r].
    _BY_STATE = {
        None: {"waiting", "held", "lapsed", "done"},
        "pending": {"waiting", "lapsed"},
        "leased": {"held"},
        "resolved": {"done"},
        "open": {"waiting", "held", "lapsed"},
        "other": set(),
    }

    def _one_case_per_state(self, store):
        now = datetime.now(timezone.utc)
        for case_id in ("waiting", "held", "lapsed", "done"):
            store.put_case(self._make_case(id=case_id))
        assert store.acquire_lease("held", "op", (now + timedelta(minutes=5)).isoformat())
        assert store.acquire_lease(
            "lapsed", "op", (now - timedelta(minutes=1)).isoformat(), recorded_by="bench")
        assert store.resolve_case("done", "vrd-resolution")

    @pytest.mark.parametrize("state", [None, "pending", "leased", "resolved", "open", "other"])
    def test_a_state_filter_finds_the_state_a_read_gives(self, store, state):
        """A case whose lease lapsed reads as pending, so pending finds it."""
        self._one_case_per_state(store)
        found = store.query_cases(state=state)
        assert {c["id"] for c in found} == self._BY_STATE[state]
        assert state in (None, "open") or {c["state"] for c in found} <= {state}
        assert found == [store.get_case(c["id"]) for c in found]

    @pytest.mark.parametrize(("stored", "expires"), [
        ("resolved", "2020-01-01T00:00:00.000000+00:00"), ("leased", None)])
    def test_only_a_lease_with_an_expiry_can_lapse(self, store, stored, expires):
        """No write here leaves such a row; the schema allows it."""
        store.put_case(self._make_case(id="odd"))
        with store.write_transaction() as conn:
            conn.execute("UPDATE cases SET state = ?, lease_expires_at = ?", (stored, expires))
        assert store.get_case("odd")["state"] == stored
        assert [c["id"] for c in store.query_cases(state=stored)] == ["odd"]
        assert store.query_cases(state="pending") == []

    def test_a_lapsed_lease_leaves_nothing_of_itself(self, store):
        self._one_case_per_state(store)
        case = store.get_case("lapsed")
        assert [case[k] for k in ("lease_holder", "lease_expires_at", "lease_recorded_by")] == [
            None, None, None]

    @pytest.mark.parametrize(("change", "before", "after"), [
        ("take", "pending", "leased"),
        ("lapse", "leased", "pending"),
        ("release", "leased", "pending"),
    ])
    def test_a_case_that_changes_hands_is_open_throughout(
            self, store, monkeypatch, change, before, after):
        """Reads of pending and then leased, or the reverse, can each miss it
        [opensrm-m1kgg]."""
        now = "2026-12-31T10:00:00.000000+00:00"
        expiry = "2026-12-31T11:00:00.000000+00:00"
        monkeypatch.setattr("nthlayer_core.store._now_key", lambda: now)
        store.put_case(self._make_case(id="case"))
        if before == "leased":
            assert store.acquire_lease("case", "op", expiry)
        assert [c["state"] for c in store.query_cases(state="open")] == [before]

        if change == "take":
            assert store.acquire_lease("case", "op", expiry)
        elif change == "release":
            assert store.release_lease("case")
        else:
            now = expiry
        assert [c["state"] for c in store.query_cases(state="open")] == [after]

        assert store.resolve_case("case", "vrd-resolution")
        assert store.query_cases(state="open") == []

    def test_a_case_in_a_state_core_does_not_know_is_open(self, store):
        """POST /cases stores any state text; only resolved closes a case."""
        store.put_case(self._make_case(id="odd", state="escalated"))
        assert [c["id"] for c in store.query_cases(state="open")] == ["odd"]

    def test_open_with_the_other_filters_finds_what_they_name(self, store):
        for case_id, service, priority in (
                ("mine", "a", "P1"), ("other-service", "b", "P1"), ("other-priority", "a", "P2")):
            store.put_case(self._make_case(id=case_id, service=service, priority=priority))
        assert [c["id"] for c in store.query_cases(state="open", service="a", priority="P1")] == ["mine"]

    def test_a_resolved_case_takes_no_place_among_the_open_ones(self, store):
        """Filtered in the query: resolved cases do not fill the page."""
        for n in range(3):
            store.put_case(self._make_case(id=f"done-{n}", priority="P0"))
            assert store.resolve_case(f"done-{n}", "vrd-resolution")
        for case_id, priority in (("first", "P1"), ("second", "P2"), ("third", "P3")):
            store.put_case(self._make_case(id=case_id, priority=priority))
        found = [c["id"] for c in store.query_cases(state="open", limit=2)]
        assert found == ["first", "second"]

    @pytest.mark.parametrize("state", ["pending", "leased", "open"])
    def test_the_other_filters_still_narrow_it(self, store, state):
        self._one_case_per_state(store)
        assert store.query_cases(state=state, service="another") == []
        assert store.query_cases(state=state, priority="P0") == []

    @pytest.mark.parametrize("state", [None, "pending", "open"])
    def test_cases_come_by_priority_then_oldest_first(self, store, state):
        for case_id, priority, day in (
                ("late", "P2", 3), ("low", "P3", 1), ("early", "P2", 2), ("top", "P1", 4)):
            store.put_case(self._make_case(
                id=case_id, priority=priority, created_at=f"2026-12-0{day}T00:00:00+00:00"))
        assert [c["id"] for c in store.query_cases(state=state)] == ["top", "early", "late", "low"]

    def test_a_lapsed_case_counts_toward_the_limit_in_its_place(self, store):
        """Filtered in the query, not after it: the older case comes first."""
        now = datetime.now(timezone.utc)
        for case_id, age in (("lapsed", 2), ("waiting", 1)):
            store.put_case(self._make_case(
                id=case_id, created_at=(now - timedelta(hours=age)).isoformat()))
        store.acquire_lease("lapsed", "op", (now - timedelta(minutes=1)).isoformat())
        assert [c["id"] for c in store.query_cases(state="pending", limit=1)] == ["lapsed"]

    @pytest.mark.parametrize(("state", "found"), [("pending", []), ("leased", ["leased"])])
    def test_a_lease_that_lapses_during_the_read(self, store, monkeypatch, state, found):
        """The filter and the rows use one reading of the clock."""
        readings = iter(["2026-12-30T10:00:00.000000+00:00", "2026-12-30T12:00:00.000000+00:00"])
        store.put_case(self._make_case(id="held"))
        store.acquire_lease("held", "op", "2026-12-30T11:00:00+00:00")
        monkeypatch.setattr("nthlayer_core.store._now_key", lambda: next(readings))
        assert [c["state"] for c in store.query_cases(state=state)] == found

    @pytest.mark.parametrize(("now", "state"), [
        ("2026-12-30T10:59:59.999999+00:00", "leased"),
        ("2026-12-30T11:00:00.000000+00:00", "pending"),
    ])
    def test_a_lease_lapses_at_its_expiry(self, store, monkeypatch, now, state):
        store.put_case(self._make_case(id="held"))
        store.acquire_lease("held", "op", "2026-12-30T11:00:00+00:00")
        monkeypatch.setattr("nthlayer_core.store._now_key", lambda: now)
        assert [c["id"] for c in store.query_cases(state=state)] == ["held"]
        assert store.query_cases(state={"leased": "pending", "pending": "leased"}[state]) == []

    def test_release_lease(self, store):
        store.put_case(self._make_case(id="case-release"))
        expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        store.acquire_lease("case-release", "op-1", expires)
        store.release_lease("case-release")
        result = store.get_case("case-release")
        assert result["lease_holder"] is None
        assert result["state"] == "pending"

    def test_resolve_case(self, store):
        store.put_case(self._make_case(id="case-resolve"))
        store.resolve_case("case-resolve", "vrd-resolution-001")
        result = store.get_case("case-resolve")
        assert result["state"] == "resolved"
        assert result["resolution_id"] == "vrd-resolution-001"

    def test_query_by_priority(self, store):
        store.put_case(self._make_case(id="c1", priority="P0"))
        store.put_case(self._make_case(id="c2", priority="P2"))
        store.put_case(self._make_case(id="c3", priority="P0"))
        results = store.query_cases(priority="P0")
        assert len(results) == 2

    def test_release_nonexistent_is_noop(self, store):
        """Releasing a nonexistent case silently does nothing."""
        store.release_lease("nonexistent")  # should not raise

    def test_resolve_nonexistent_is_noop(self, store):
        """Resolving a nonexistent case silently does nothing."""
        store.resolve_case("nonexistent", "res-1")  # should not raise


class TestChangeFreezes:
    def _make_freeze(self, **overrides):
        now = datetime.now(timezone.utc)
        base = {
            "name": "test-freeze",
            "declared_by": "platform-team",
            "declared_at": now.isoformat(),
            "active_from": (now - timedelta(hours=1)).isoformat(),
            "active_until": (now + timedelta(hours=1)).isoformat(),
            "reason": "Test freeze",
        }
        base.update(overrides)
        return base

    def test_put_and_get_active(self, store):
        store.put_change_freeze(self._make_freeze())
        active = store.get_active_freezes()
        assert len(active) == 1
        assert active[0]["name"] == "test-freeze"

    def test_lift_freeze(self, store):
        store.put_change_freeze(self._make_freeze())
        store.lift_change_freeze("test-freeze", "admin")
        active = store.get_active_freezes()
        assert len(active) == 0


class TestHeartbeats:
    def test_put_and_get(self, store):
        store.put_heartbeat("workers", "instance-1", {"cycles": 42})
        beats = store.get_heartbeats()
        assert len(beats) == 1
        assert beats[0]["component"] == "workers"

    def test_upsert(self, store):
        store.put_heartbeat("workers", "i1", {"cycles": 1})
        store.put_heartbeat("workers", "i1", {"cycles": 2})
        beats = store.get_heartbeats()
        assert len(beats) == 1


class TestComponentState:
    def test_put_and_get(self, store):
        store.put_component_state("observe", {
            "last_cursor": "2026-04-22T00:00:00Z",
            "hysteresis_state": {"breach_count": 3},
            "dedup_cache": {"key1": "val1"},
        })
        state = store.get_component_state("observe")
        assert state is not None
        assert state["last_cursor"] == "2026-04-22T00:00:00Z"
        assert state["hysteresis_state"] == {"breach_count": 3}
        assert state["dedup_cache"] == {"key1": "val1"}

    def test_get_missing_returns_none(self, store):
        assert store.get_component_state("nonexistent") is None
