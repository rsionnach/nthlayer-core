"""Time columns compare instants, not spellings [opensrm-urxy].

Before schema 1.9.0 the verdicts, assessments and cases ``created_at``
columns, and ``suppressions.suppressed_at``, held the producer's own ISO 8601
spelling, and every range filter, ORDER BY and retention cutoff compared that
text. A time with a non-UTC offset sorted by its local-time text:
``2026-12-21T05:00:00-05:00`` is 10:00 UTC but sorted as 05:00. ISO 8601 and
RFC 3339 define an offset as the difference from UTC, so the instant is
local time minus the offset. Every expected instant here is computed with
``datetime`` from that definition, never through the store's helper.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from nthlayer_core import store as store_module
from nthlayer_core.store import Store

# 10:00 UTC written three ways (RFC 3339 section 4.2: offsets east and west).
TEN_UTC = "2026-12-21T10:00:00+00:00"
TEN_AS_WEST = "2026-12-21T05:00:00-05:00"
TEN_AS_EAST = "2026-12-21T19:30:00+09:30"
NINE_UTC = "2026-12-21T09:00:00Z"
ELEVEN_UTC = "2026-12-21T11:00:00.250000+00:00"


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def test_the_spellings_are_the_instants_they_claim():
    assert _utc(TEN_AS_WEST) == _utc(TEN_UTC) == _utc(TEN_AS_EAST)
    assert _utc(NINE_UTC) < _utc(TEN_AS_WEST) < _utc(ELEVEN_UTC)
    # The bug's precondition: their text order is not their time order.
    assert sorted([NINE_UTC, TEN_AS_WEST, ELEVEN_UTC]) != [NINE_UTC, TEN_AS_WEST, ELEVEN_UTC]


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "core.db")
    yield s
    s.close()


def _put_verdict(store, vid: str, created_at: str, vtype: str = "triage") -> None:
    store.put_verdict({
        "id": vid, "type": vtype, "service": "checkout",
        "created_at": created_at, "parent_ids": [],
    })


class TestVerdicts:
    def test_ordering_follows_instants(self, store):
        _put_verdict(store, "v-11", ELEVEN_UTC)
        _put_verdict(store, "v-10w", TEN_AS_WEST)
        _put_verdict(store, "v-09", NINE_UTC)
        ids = [v["id"] for v in store.query_verdicts(order="asc")]
        assert ids == ["v-09", "v-10w", "v-11"]

    @pytest.mark.parametrize("spelling", [TEN_AS_WEST, TEN_AS_EAST, TEN_UTC])
    def test_a_range_admits_by_instant(self, store, spelling):
        _put_verdict(store, "v", spelling)
        after_930 = store.query_verdicts(created_after="2026-12-21T09:30:00+00:00")
        before_930 = store.query_verdicts(created_before="2026-12-21T09:30:00+00:00")
        assert [v["id"] for v in after_930] == ["v"]
        assert before_930 == []

    def test_a_bound_with_an_offset_is_an_instant_too(self, store):
        _put_verdict(store, "v", TEN_UTC)
        # 04:30-05:00 is 09:30 UTC, before the verdict; 06:00-05:00 is 11:00.
        assert [v["id"] for v in store.query_verdicts(
            created_after="2026-12-21T04:30:00-05:00",
            created_before="2026-12-21T06:00:00-05:00")] == ["v"]

    def test_the_stored_content_keeps_the_producers_spelling(self, store):
        _put_verdict(store, "v", TEN_AS_WEST)
        assert store.get_verdict("v")["created_at"] == TEN_AS_WEST

    def test_stuck_action_requests_compare_instants(self, store):
        # Each spelled so its text points the other way from its instant: 30 s
        # old at -12:00 reads 12 h older than it is; 120 s old at +12:00 reads
        # 12 h in the future. Only the 120 s one is past the 60 s threshold.
        now = datetime.now(timezone.utc)
        fresh = (now - timedelta(seconds=30)).astimezone(timezone(timedelta(hours=-12)))
        stuck = (now - timedelta(seconds=120)).astimezone(timezone(timedelta(hours=12)))
        _put_verdict(store, "fresh", fresh.isoformat(), vtype="action_request")
        _put_verdict(store, "stuck", stuck.isoformat(), vtype="action_request")
        found = store.get_stuck_action_requests(threshold_seconds=60)
        assert [v["id"] for v in found] == ["stuck"]

def test_assessments_order_by_instant(store):
    for aid, created in [("a-09", NINE_UTC), ("a-10w", TEN_AS_WEST), ("a-11", ELEVEN_UTC)]:
        store.put_assessment({"id": aid, "service": "checkout", "kind": "slo_status",
                              "created_at": created, "data": {}})
    assert [a["id"] for a in store.query_assessments()] == ["a-11", "a-10w", "a-09"]


def test_cases_order_by_instant_within_a_priority(store):
    """query_cases orders by priority, then created_at."""
    for cid, created in [("c-11", ELEVEN_UTC), ("c-10w", TEN_AS_WEST), ("c-09", NINE_UTC)]:
        store.put_case({"id": cid, "kind": "approval", "priority": "P1",
                        "created_at": created, "underlying_verdict": f"v-{cid}"})
    assert [c["id"] for c in store.query_cases()] == ["c-09", "c-10w", "c-11"]


def test_suppressions_filter_by_instant(store):
    store.put_suppression("observe", "flap", "v-1", suppressed_at=TEN_AS_WEST)
    assert len(store.query_suppressions(created_after="2026-12-21T09:30:00+00:00")) == 1
    assert store.query_suppressions(created_before="2026-12-21T09:30:00+00:00") == []


def test_retention_keeps_a_verdict_inside_the_window_whatever_its_offset(store):
    now = datetime.now(timezone.utc)
    # 6 h inside the 365-day window, spelled at -12:00 so its text reads
    # 6 h outside it.
    inside = (now - timedelta(days=365) + timedelta(hours=6)).astimezone(
        timezone(timedelta(hours=-12))).isoformat()
    outside = (now - timedelta(days=365) - timedelta(hours=6)).astimezone(
        timezone(timedelta(hours=12))).isoformat()
    _put_verdict(store, "inside", inside)
    _put_verdict(store, "outside", outside)
    store.run_retention()
    assert store.get_verdict("inside") is not None
    assert store.get_verdict("outside") is None


@pytest.mark.parametrize("raw, expected", [
    ("2026-12-21T10:00:00", "2026-12-21T10:00:00.000000+00:00"),  # no zone: UTC
    ("not a time", "not a time"),  # kept: never refused at write
])
def test_a_time_without_a_zone_reads_as_utc_and_an_unparseable_one_is_kept(store, raw, expected):
    _put_verdict(store, "v", raw)
    conn = store._get_conn()
    assert conn.execute("SELECT created_at FROM verdicts WHERE id = 'v'").fetchone()[0] == expected


def _downgrade_to_18(path, spelled: dict[str, str]) -> None:
    """Write raw spellings into the time columns and mark the store 1.8.0,
    as a 1.8.0 core left it (it stored created_at as sent)."""
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        for vid, text in spelled.items():
            conn.execute("UPDATE verdicts SET created_at = ? WHERE id = ?", (text, vid))
        conn.execute("UPDATE suppressions SET suppressed_at = ?", (TEN_AS_EAST,))
        conn.execute("UPDATE assessments SET created_at = ?", (TEN_AS_WEST,))
        conn.execute(
            "UPDATE schema_meta SET value = '1.8.0' WHERE key = 'schema_version'")
    finally:
        conn.close()


def test_opening_a_pre_190_store_rekeys_its_time_columns(tmp_path):
    path = tmp_path / "core.db"
    store = Store(path)
    for vid in ("v-09", "v-10w", "v-11"):
        _put_verdict(store, vid, TEN_UTC)
    store.put_suppression("observe", "flap", "v-1", suppressed_at=TEN_UTC)
    store.put_assessment({"id": "a-1", "service": "checkout", "kind": "slo_status",
                          "created_at": TEN_UTC, "data": {}})
    store.close()
    _downgrade_to_18(path, {"v-09": NINE_UTC, "v-10w": TEN_AS_WEST, "v-11": ELEVEN_UTC})
    reopened = Store(path)
    try:
        conn = reopened._get_conn()
        stored = dict(conn.execute("SELECT id, created_at FROM verdicts").fetchall())
        assert stored == {
            vid: _utc(text).isoformat(timespec="microseconds")
            for vid, text in {"v-09": NINE_UTC, "v-10w": TEN_AS_WEST, "v-11": ELEVEN_UTC}.items()
        }
        assert conn.execute("SELECT suppressed_at FROM suppressions").fetchone()[0] == (
            _utc(TEN_AS_EAST).isoformat(timespec="microseconds"))
        assert conn.execute("SELECT created_at FROM assessments").fetchone()[0] == (
            _utc(TEN_AS_WEST).isoformat(timespec="microseconds"))
        assert [v["id"] for v in reopened.query_verdicts(order="asc")] == ["v-09", "v-10w", "v-11"]
    finally:
        reopened.close()


def test_a_190_store_is_not_rekeyed_on_open(tmp_path):
    path = tmp_path / "core.db"
    Store(path).close()
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        # A raw spelling in a store already marked 1.9.0 stays: the re-key ran
        # once, at the upgrade.
        conn.execute("INSERT INTO verdicts (id, type, service, created_at, content) "
                     "VALUES ('raw', 'triage', 'x', ?, '{}')", (TEN_AS_WEST,))
    finally:
        conn.close()
    Store(path).close()
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT created_at FROM verdicts WHERE id = 'raw'").fetchone()[0] == (
            TEN_AS_WEST)
    finally:
        conn.close()


@pytest.mark.parametrize("version, older", [
    (None, True), ("1.8.0", True), ("1.5.1", True), ("0.9.9", True), ("garbled", True),
    ("1.9.0", False), ("1.10.0", False), ("2.0.0", False),
])
def test_which_recorded_versions_predate_time_keys(version, older):
    assert store_module._predates_time_keys(version) is older
