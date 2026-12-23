"""Deploy and config changes in the store (opensrm-l6qh.2).

Records come from nthlayer-common's change_to_dict, the shape the POST
handler stores, so the fixtures follow the spec's field table
(nthlayer/docs/superpowers/specs/2026-12-09-change-ingestion-design.md,
"Change record" and "Core: storage and routes"), not this implementation.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from nthlayer_common.changes import change_to_dict, parse_change

from nthlayer_core.store import SCHEMA_VERSION, ChangeConflict, Store

_RELEASED_1_6_0 = Path(__file__).parent / "fixtures" / "released-4.3.0.sqlite3"
_RANGE = {"occurred_after": "2026-12-10T00:00:00Z", "occurred_before": "2026-12-11T00:00:00Z"}


def _change(cid: str = "chg-1", *, received_at: str = "2026-12-10T12:00:00+00:00", **fields) -> dict:
    record = {
        "id": cid,
        "service": "checkout",
        "change_type": "deploy",
        "occurred_at": "2026-12-10T10:00:00Z",
    }
    record.update(fields)
    stored = change_to_dict(parse_change(record))
    stored["received_at"] = received_at
    return stored


def _ids(rows: list[dict]) -> list[str]:
    return [r["id"] for r in rows]


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "core.db")


def _query(store: Store, **overrides):
    args = {"services": ["checkout"], **_RANGE, "environment": None, "limit": 100, "offset": 0}
    args.update(overrides)
    return store.query_changes(**args)


class TestPutChange:
    def test_put_change_created_then_duplicate(self, store):
        assert store.put_change(_change()) == "created"
        # A CI retry: same content, a later received_at (Review Focus 2).
        assert store.put_change(_change(received_at="2026-12-10T12:05:00+00:00")) == "duplicate"
        rows, _ = _query(store)
        assert _ids(rows) == ["chg-1"]
        assert rows[0]["received_at"] == "2026-12-10T12:00:00+00:00"

    def test_put_change_conflict_raises(self, store):
        store.put_change(_change())
        with pytest.raises(ChangeConflict) as exc:
            store.put_change(_change(summary="a different change"))
        assert exc.value.change_id == "chg-1"
        rows, _ = _query(store)
        assert "summary" not in rows[0]

    def test_returned_record_is_the_stored_content(self, store):
        change = _change(summary="checkout v2.14.0", details={"version": "v2.14.0"})
        store.put_change(change)
        rows, _ = _query(store)
        assert rows == [change]


class TestQueryChanges:
    def test_query_by_services_and_range_inclusive(self, store):
        store.put_change(_change("at-start", occurred_at="2026-12-10T00:00:00Z"))
        store.put_change(_change("at-end", occurred_at="2026-12-11T00:00:00Z"))
        store.put_change(_change("before", occurred_at="2026-12-09T23:59:59.999999Z"))
        store.put_change(_change("after", occurred_at="2026-12-11T00:00:00.000001Z"))
        store.put_change(_change("other-service", service="ledger"))
        store.put_change(_change("dependency", service="payments", occurred_at="2026-12-10T11:00:00Z"))
        rows, truncated = _query(store, services=["checkout", "payments"])
        assert _ids(rows) == ["at-end", "dependency", "at-start"]
        assert truncated is False

    def test_query_offset_change_found_by_utc_range(self, store):
        # Review Focus 1: posted at +01:00, stored and found as its UTC instant.
        store.put_change(_change("offset", occurred_at="2026-12-10T10:00:00+01:00"))
        rows, _ = _query(store, occurred_after="2026-12-10T09:00:00Z", occurred_before="2026-12-10T09:00:00Z")
        assert _ids(rows) == ["offset"]
        rows, _ = _query(store, occurred_after="2026-12-10T09:30:00Z", occurred_before="2026-12-10T10:30:00Z")
        assert rows == []

    def test_bounds_with_offsets_are_compared_as_instants(self, store):
        store.put_change(_change("utc", occurred_at="2026-12-10T09:00:00Z"))
        rows, _ = _query(
            store,
            occurred_after="2026-12-10T10:00:00+01:00",
            occurred_before="2026-12-10T04:00:00-05:00",
        )
        assert _ids(rows) == ["utc"]

    def test_fractional_and_whole_seconds_order_as_instants(self, store):
        store.put_change(_change("whole", occurred_at="2026-12-10T09:00:01Z"))
        store.put_change(_change("fraction", occurred_at="2026-12-10T09:00:00.5Z"))
        rows, _ = _query(store)
        assert _ids(rows) == ["whole", "fraction"]

    def test_paging_with_equal_timestamps(self, store):
        # Review Focus 3: seven changes share one occurred_at.
        for i in range(7):
            store.put_change(_change(f"chg-{i}"))
        pages = [_query(store, limit=3, offset=offset) for offset in (0, 3, 6)]
        seen = [cid for rows, _ in pages for cid in _ids(rows)]
        assert sorted(seen) == [f"chg-{i}" for i in range(7)]
        assert len(seen) == len(set(seen))
        assert [truncated for _, truncated in pages] == [True, True, False]
        assert seen == sorted(seen)  # ties broken by id ascending

    def test_limit_exactly_matching_is_not_truncated(self, store):
        for i in range(3):
            store.put_change(_change(f"chg-{i}"))
        rows, truncated = _query(store, limit=3)
        assert len(rows) == 3
        assert truncated is False

    def test_environment_filter(self, store):
        store.put_change(_change("prod"))
        store.put_change(_change("stage", environment="staging"))
        assert _ids(_query(store, environment="staging")[0]) == ["stage"]
        assert _ids(_query(store, environment="production")[0]) == ["prod"]
        assert sorted(_ids(_query(store, environment=None)[0])) == ["prod", "stage"]

    def test_ref_form_service_matches_on_both_sides(self, store):
        # Spec "Name normalization": strip component:<namespace>/ on both sides.
        store.put_change(_change("ref", service="component:default/checkout"))
        store.put_change(_change("bare", service="checkout", occurred_at="2026-12-10T09:00:00Z"))
        assert _ids(_query(store, services=["checkout"])[0]) == ["ref", "bare"]
        assert _ids(_query(store, services=["component:payments/checkout"])[0]) == ["ref", "bare"]

    def test_empty_services_raises_value_error(self, store):
        # Without the guard SQLite runs `service IN ()` and answers an
        # empty page, which reads as "no changes" rather than a bad call.
        store.put_change(_change())
        with pytest.raises(ValueError):
            _query(store, services=[])

    @pytest.mark.parametrize("bound", ["occurred_after", "occurred_before"])
    @pytest.mark.parametrize("value", ["2026-12-10T00:00:00", "yesterday", "", "0001-01-01T00:00:00+01:00"])
    def test_bad_bound_raises_value_error(self, store, bound, value):
        with pytest.raises(ValueError):
            _query(store, **{bound: value})


class TestMigration:
    @pytest.fixture
    def released_db(self, tmp_path) -> Path:
        path = tmp_path / "released.db"
        shutil.copyfile(_RELEASED_1_6_0, path)
        return path

    def test_the_fixture_is_schema_1_6_0_without_changes(self, released_db):
        conn = sqlite3.connect(released_db)
        try:
            version = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            conn.close()
        assert version == "1.6.0"
        assert "changes" not in tables

    def test_migrate_from_1_6_0_adds_changes_table(self, released_db):
        store = Store(released_db)
        store.close()
        conn = sqlite3.connect(released_db)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            index_columns = [
                r[2] for r in conn.execute("PRAGMA index_info(idx_changes_service_occurred)")
            ]
            version = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert "changes" in tables
        assert "idx_changes_service_occurred" in indexes
        assert index_columns == ["service", "occurred_at"]
        assert version == "1.11.0" == SCHEMA_VERSION

    def test_upgraded_store_takes_changes_and_keeps_old_rows(self, released_db):
        store = Store(released_db)
        assert store.put_change(_change()) == "created"
        assert _ids(_query(store)[0]) == ["chg-1"]
        assert store.get_component_state("legacy-full")["last_cursor"] == "2026-11-01T00:00:00+00:00"
        store.close()

    def test_opening_again_changes_nothing(self, released_db):
        Store(released_db).close()
        store = Store(released_db)
        store.put_change(_change())
        store.close()
        assert _ids(_query(Store(released_db))[0]) == ["chg-1"]
