"""opensrm-jmy.18 B0: Store implements VerdictStore ABC."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from nthlayer_common.verdicts.models import (
    Judgment,
    Outcome,
    Producer,
    Subject,
    Verdict,
)
from nthlayer_common.verdicts.store import (
    AccuracyFilter,
    VerdictFilter,
    VerdictStore,
)
from nthlayer_core.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "test.db"))
    yield s
    s.close()


def _build_pending(vid: str = "dec-1", service: str = "fraud-detect") -> Verdict:
    """Construct a minimal pending Verdict."""
    return Verdict(
        id=vid,
        version=1,
        timestamp=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
        producer=Producer(system="fraud-detect"),
        subject=Subject(
            type="agent_output",
            ref="fraud-detect",
            summary="test verdict",
            service=service,
        ),
        judgment=Judgment(action="approve", confidence=0.9),
        outcome=Outcome(status="pending"),
        service=service,
        verdict_type="action_request",
    )


class TestStoreIsVerdictStore:
    def test_store_inherits_verdictstore(self):
        assert issubclass(Store, VerdictStore)

    def test_store_instance_is_verdictstore(self, store):
        assert isinstance(store, VerdictStore)


class TestPutAndGet:
    def test_put_then_get_roundtrips(self, store):
        v = _build_pending("rt-1")
        store.put(v)
        got = store.get("rt-1")
        assert got is not None
        assert got.id == "rt-1"
        assert got.outcome.status == "pending"
        assert got.service == "fraud-detect"
        assert got.verdict_type == "action_request"

    def test_get_missing_returns_none(self, store):
        assert store.get("does-not-exist") is None

    def test_put_then_get_judgment_preserved(self, store):
        v = _build_pending("rt-2")
        store.put(v)
        got = store.get("rt-2")
        assert got.judgment.action == "approve"
        assert got.judgment.confidence == pytest.approx(0.9)

    def test_put_then_get_producer_preserved(self, store):
        v = _build_pending("rt-3")
        store.put(v)
        got = store.get("rt-3")
        assert got.producer.system == "fraud-detect"


class TestQuery:
    def test_query_returns_verdict_dataclasses(self, store):
        v = _build_pending("q-1", service="svc-a")
        store.put(v)
        f = VerdictFilter(subject_service="svc-a")
        results = store.query(f)
        assert len(results) >= 1
        assert all(isinstance(r, Verdict) for r in results)

    def test_query_filters_by_service(self, store):
        store.put(_build_pending("q-2", service="svc-alpha"))
        store.put(_build_pending("q-3", service="svc-beta"))
        results = store.query(VerdictFilter(subject_service="svc-alpha"))
        ids = {v.id for v in results}
        assert "q-2" in ids
        assert "q-3" not in ids

    def test_query_empty_result(self, store):
        results = store.query(VerdictFilter(subject_service="nonexistent-svc"))
        assert results == []

    def test_query_limit_respected(self, store):
        for i in range(5):
            store.put(_build_pending(f"ql-{i}", service="svc-limit"))
        results = store.query(VerdictFilter(subject_service="svc-limit", limit=3))
        assert len(results) == 3


class TestByLineage:
    def test_by_lineage_returns_list(self, store):
        v = _build_pending("ln-1")
        store.put(v)
        results = store.by_lineage("ln-1", direction="both")
        assert isinstance(results, list)

    def test_by_lineage_all_items_are_verdicts(self, store):
        v = _build_pending("ln-2")
        store.put(v)
        results = store.by_lineage("ln-2", direction="both")
        assert all(isinstance(r, Verdict) for r in results)

    def test_by_lineage_unknown_direction_raises(self, store):
        v = _build_pending("ln-3")
        store.put(v)
        with pytest.raises(ValueError):
            store.by_lineage("ln-3", direction="sideways")

    def test_by_lineage_up_direction(self, store):
        v = _build_pending("ln-4")
        store.put(v)
        # No ancestors; should return empty list
        results = store.by_lineage("ln-4", direction="up")
        assert results == []

    def test_by_lineage_down_direction(self, store):
        v = _build_pending("ln-5")
        store.put(v)
        # No descendants; should return empty list
        results = store.by_lineage("ln-5", direction="down")
        assert results == []


class TestUnimplementedSemantics:
    def test_accuracy_raises_notimplementederror(self, store):
        with pytest.raises(NotImplementedError, match="opensrm-jmy.20"):
            store.accuracy(AccuracyFilter(producer_system="anything"))

    def test_expire_raises_notimplementederror(self, store):
        with pytest.raises(NotImplementedError, match="opensrm-jmy.20"):
            store.expire()

    def test_update_outcome_raises_and_writes_nothing(self, store):
        """opensrm-9pz6 ruling 4: no in-place write path remains. The ABC
        declares update_outcome abstract, so it exists, and refuses."""
        store.put(_build_pending("uo-1"))
        with pytest.raises(NotImplementedError, match="opensrm-9pz6"):
            store.update_outcome("uo-1", Outcome(status="overridden"), expected_status="pending")
        assert store.get("uo-1").outcome.status == "pending"
