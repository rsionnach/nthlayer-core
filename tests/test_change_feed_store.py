"""The change feed in the store [opensrm-8fn6, schema 1.10.0].

Decision workers-event-triggered-reconcilers.md item 1: every verdict,
assessment and case write takes a monotonic ``seq`` from one counter,
assigned inside the write transaction, so a cursor on it cannot skip a
committed row. These pin that each write path appends exactly one row in the
same transaction (a refused or rolled-back write appends none), that a case's
lifecycle changes are ``updated`` rows, that a store from before 1.10.0 is
backfilled in created_at order, and that listeners hear about each commit
that moved the feed and nothing else.
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import Judgment, Outcome, Producer, Subject, Verdict
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_core.server import app, set_store
from nthlayer_core.store import (
    EVENT_CREATED,
    EVENT_KINDS,
    EVENT_UPDATED,
    RecordConflict,
    Store,
    utc_key,
)

T0 = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
FUTURE = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()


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


def _verdict(vid: str = "v1", *, at: datetime = T0, status: str = "pending") -> dict:
    return to_dict(Verdict(
        id=vid, version=1, timestamp=at,
        producer=Producer(system="respond"),
        subject=Subject(type="triage", ref="checkout", summary="error rate up", service="checkout"),
        judgment=Judgment(action="flag", confidence=0.9),
        outcome=Outcome(status=status),
        verdict_type="triage",
        service="checkout",
    ))


def _snapshot(aid: str = "snap-1", *, at: datetime = T0) -> dict:
    """A correlation_snapshot, the shape correlate posts."""
    return {"id": aid, "service": "checkout", "kind": "correlation_snapshot",
            "created_at": at.isoformat(), "data": {"parent_ids": []}}


def _case(cid: str = "case-1", *, at: datetime = T0) -> dict:
    return {"id": cid, "kind": "approval_required", "priority": "P2",
            "created_at": at.isoformat(), "underlying_verdict": "v1"}


def _stored_version(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0]
    finally:
        conn.close()


def _feed(store: Store) -> list[tuple[str, str, str]]:
    return [(e["kind"], e["id"], e["op"]) for e in store.events_after(0, limit=1000)]


class TestEachWriteAppendsOneRow:
    def test_verdict_assessment_and_case_inserts(self, store):
        store.put_verdict(_verdict("v1"))
        store.put_assessment(_snapshot("a1"))
        store.put_case(_case("c1"))
        assert _feed(store) == [
            ("verdict", "v1", EVENT_CREATED),
            ("assessment", "a1", EVENT_CREATED),
            ("case", "c1", EVENT_CREATED),
        ]
        assert [e["seq"] for e in store.events_after(0)] == [1, 2, 3]
        assert store.last_seq() == 3

    def test_idempotent_puts_append_on_create_only(self, store):
        store.put_verdict_once(_verdict("v1"))
        store.put_verdict_once(_verdict("v1"))
        store.put_assessment_once(_snapshot("a1"))
        store.put_assessment_once(_snapshot("a1"))
        store.put_case_once(_case("c1"))
        store.put_case_once(_case("c1"))
        assert _feed(store) == [
            ("verdict", "v1", EVENT_CREATED),
            ("assessment", "a1", EVENT_CREATED),
            ("case", "c1", EVENT_CREATED),
        ]

    def test_a_conflicting_put_appends_nothing(self, store):
        store.put_verdict_once(_verdict("v1"))
        with pytest.raises(RecordConflict):
            store.put_verdict_once({**_verdict("v1"), "service": "payments"})
        assert store.last_seq() == 1

    def test_a_duplicate_insert_rolls_its_row_back(self, store):
        store.put_verdict(_verdict("v1"))
        with pytest.raises(sqlite3.IntegrityError):
            store.put_verdict(_verdict("v1"))
        assert _feed(store) == [("verdict", "v1", EVENT_CREATED)]

    async def test_outcome_and_override_children_are_verdict_rows(self, client, store):
        store.put_verdict(_verdict("d1"))
        assert (await client.post("/verdicts/d1/outcome", json={})).status_code == 201
        store.put_verdict(_verdict("d2"))
        override = {"decision_id": "d2", "service": "checkout", "corrected_action": "approve",
                    "reviewer": "alice@example.com", "timestamp": T0.isoformat()}
        assert (await client.post("/verdicts/d2/override", json=override)).status_code == 200
        assert _feed(store) == [
            ("verdict", "d1", EVENT_CREATED),
            ("verdict", "out-d1", EVENT_CREATED),
            ("verdict", "d2", EVENT_CREATED),
            ("verdict", "override-d2", EVENT_CREATED),
        ]


class TestCaseLifecycle:
    def test_lease_release_and_resolve_are_updated_rows(self, store):
        store.put_case(_case("c1"))
        assert store.acquire_lease("c1", "alice", FUTURE)
        assert store.release_lease("c1")
        assert store.resolve_case("c1", "v9")
        assert _feed(store) == [
            ("case", "c1", EVENT_CREATED),
            ("case", "c1", EVENT_UPDATED),
            ("case", "c1", EVENT_UPDATED),
            ("case", "c1", EVENT_UPDATED),
        ]

    def test_a_refused_change_appends_nothing(self, store):
        store.put_case(_case("c1"))
        assert store.acquire_lease("c1", "alice", FUTURE)
        assert not store.acquire_lease("c1", "bob", FUTURE)
        assert store.resolve_case("c1", "v9")
        assert not store.resolve_case("c1", "v9")
        assert not store.release_lease("c1")
        assert not store.acquire_lease("nope", "alice", FUTURE)
        assert [op for _, _, op in _feed(store)] == [EVENT_CREATED, EVENT_UPDATED, EVENT_UPDATED]


class TestReading:
    def test_after_kinds_and_limit(self, store):
        for i in range(3):
            store.put_verdict(_verdict(f"v{i}"))
            store.put_assessment(_snapshot(f"a{i}"))
        assert [e["id"] for e in store.events_after(2)] == ["v1", "a1", "v2", "a2"]
        assert [e["id"] for e in store.events_after(0, kinds=("assessment",))] == ["a0", "a1", "a2"]
        assert [e["id"] for e in store.events_after(0, limit=2)] == ["v0", "a0"]
        assert store.events_after(6) == []

    def test_a_row_is_a_reference_with_its_commit_time(self, store):
        store.put_verdict(_verdict("v1"))
        (event,) = store.events_after(0)
        assert set(event) == {"seq", "kind", "id", "op", "at"}
        # at is the commit's own time in utc_key's form, not the record's created_at.
        assert event["at"] == utc_key(event["at"])
        assert event["at"] > utc_key(T0.isoformat())

    def test_a_seq_is_never_reused(self, store):
        store.put_verdict(_verdict("v1"))
        store.put_verdict(_verdict("v2"))
        conn = sqlite3.connect(store.path)
        conn.execute("DELETE FROM events WHERE seq = 2")
        conn.commit()
        conn.close()
        store.put_verdict(_verdict("v3"))
        assert [e["seq"] for e in store.events_after(0)] == [1, 3]

    def test_every_kind_is_written(self):
        assert EVENT_KINDS == ("verdict", "assessment", "case")


class TestListeners:
    def test_one_call_per_commit_that_moved_the_feed(self, store):
        calls = []
        store.add_event_listener(lambda: calls.append(store.last_seq()))
        store.put_verdict(_verdict("v1"))
        store.put_case(_case("c1"))
        store.put_verdict_once(_verdict("v1"))  # a duplicate: no row, no call
        store.put_heartbeat("measure", "w1")  # not a feed kind: no call
        assert calls == [1, 2]

    def test_a_raising_listener_does_not_undo_the_write(self, store):
        def boom():
            raise RuntimeError("listener down")
        store.add_event_listener(boom)
        store.put_verdict(_verdict("v1"))
        assert store.get_verdict("v1") is not None
        assert store.last_seq() == 1


# Stores rolled back to a release before the feed and written to there
# (tests/fixtures/make_rolled_back_db.py), with the schema version each
# release records: 5.0.0's 1.7.0, and 5.2.0's 1.9.0, the newest before 1.10.0.
ROLLED_BACK = [("rolled-back-5.0.0.sqlite3", "1.7.0"), ("rolled-back-5.2.0.sqlite3", "1.9.0")]
assert len(ROLLED_BACK) == 2


class TestBackfill:
    def test_a_pre_1_10_store_is_backfilled_in_created_at_order(self, tmp_path):
        path = tmp_path / "old.db"
        old = Store(path)
        old.put_case(_case("c-early", at=T0 - timedelta(hours=2)))
        old.put_verdict(_verdict("v-late", at=T0))
        old.put_assessment(_snapshot("a-mid", at=T0 - timedelta(hours=1)))
        old.put_verdict(_verdict("v-tie", at=T0 - timedelta(hours=1)))
        old.close()
        # Make it a 1.9.0 store: no feed yet.
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE events")
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'events'")
        conn.execute("UPDATE schema_meta SET value = '1.9.0' WHERE key = 'schema_version'")
        conn.commit()
        conn.close()

        reopened = Store(path)
        try:
            # created_at order; at a tie, verdicts before assessments.
            assert _feed(reopened) == [
                ("case", "c-early", EVENT_CREATED),
                ("verdict", "v-tie", EVENT_CREATED),
                ("assessment", "a-mid", EVENT_CREATED),
                ("verdict", "v-late", EVENT_CREATED),
            ]
            reopened.put_verdict(_verdict("v-new"))
            assert reopened.events_after(4)[0]["id"] == "v-new"
        finally:
            reopened.close()

    def test_a_pre_1_9_store_is_backfilled_by_instant_not_spelling(self, tmp_path):
        """A store from before 1.9.0 holds the producer's spelling: 10:00 UTC
        written at -05:00 reads as 05:00. The 1.9.0 re-key runs first, so
        the feed orders by the instant and carries the keyed time."""
        path = tmp_path / "older.db"
        old = Store(path)
        old.put_assessment(_snapshot("a-10z", at=T0))
        old.put_assessment(_snapshot("a-09z", at=T0 - timedelta(hours=1)))
        old.close()
        west = T0.astimezone(timezone(timedelta(hours=-5))).isoformat()
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE events")
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'events'")
        conn.execute("UPDATE assessments SET created_at = ? WHERE id = 'a-10z'", (west,))
        conn.execute("UPDATE schema_meta SET value = '1.8.0' WHERE key = 'schema_version'")
        conn.commit()
        conn.close()

        reopened = Store(path)
        try:
            rows = reopened.events_after(0)
            assert [r["id"] for r in rows] == ["a-09z", "a-10z"]
            assert rows[1]["at"] == utc_key(T0.isoformat())
        finally:
            reopened.close()

    def test_a_reopen_does_not_backfill_twice(self, tmp_path):
        path = tmp_path / "core.db"
        first = Store(path)
        first.put_verdict(_verdict("v1"))
        first.close()
        again = Store(path)
        try:
            assert _feed(again) == [("verdict", "v1", EVENT_CREATED)]
        finally:
            again.close()

    def test_the_released_5_0_0_store_is_backfilled(self, tmp_path):
        """A database written by released core 5.0.0 (tests/fixtures,
        make_released_db.py): its two cases, created at the same instant,
        come back in rowid order."""
        path = tmp_path / "released.db"
        shutil.copy(Path(__file__).parent / "fixtures" / "released-5.0.0.sqlite3", path)
        reopened = Store(path)
        try:
            assert _feed(reopened) == [
                ("case", "case-leased", EVENT_CREATED),
                ("case", "case-resolved", EVENT_CREATED),
            ]
            assert [e["at"] for e in reopened.events_after(0)] == [
                utc_key("2026-12-21T10:00:00+00:00")] * 2
        finally:
            reopened.close()

    @pytest.mark.parametrize("fixture, recorded", ROLLED_BACK)
    def test_rows_written_after_a_rollback_enter_the_feed(self, tmp_path, fixture, recorded):
        """A store with the feed, rolled back to a released core from before
        it and written to there (ROLLED_BACK): the release recorded its own
        schema version and wrote case-during and the case rb-shared with no
        feed row. The re-upgrade appends a created row for each,
        after the rows the feed already had, in created_at order, and only
        once [opensrm-s11x]. rb-shared is also an assessment with a feed
        row, so the case is found missing by kind and id, not by id."""
        path = tmp_path / "rolled-back.db"
        shutil.copy(Path(__file__).parent / "fixtures" / fixture, path)
        assert _stored_version(path) == recorded
        reopened = Store(path)
        try:
            assert _feed(reopened) == [
                ("case", "case-before", EVENT_CREATED),
                ("assessment", "rb-shared", EVENT_CREATED),
                ("case", "case-during", EVENT_CREATED),
                ("case", "rb-shared", EVENT_CREATED),
            ]
            assert [e["seq"] for e in reopened.events_after(0)] == [1, 2, 3, 4]
        finally:
            reopened.close()
        again = Store(path)
        try:
            assert len(again.events_after(0)) == 4
        finally:
            again.close()

    @pytest.mark.parametrize("fixture, recorded", ROLLED_BACK)
    def test_a_second_rollback_backfills_nothing_twice(self, tmp_path, fixture, recorded):
        """Rolled back again with nothing written there: the version predates
        1.10.0 once more, so the backfill runs, and finds every record fed."""
        path = tmp_path / "rolled-back.db"
        shutil.copy(Path(__file__).parent / "fixtures" / fixture, path)
        assert _stored_version(path) == recorded
        Store(path).close()
        conn = sqlite3.connect(path)
        conn.execute("UPDATE schema_meta SET value = ? WHERE key = 'schema_version'", (recorded,))
        conn.commit()
        conn.close()
        again = Store(path)
        try:
            assert [e["seq"] for e in again.events_after(0)] == [1, 2, 3, 4]
        finally:
            again.close()

    def test_a_current_store_is_not_scanned_for_gaps(self, tmp_path):
        """A row with no feed row in a store already at this schema stays out:
        only a store an older core last wrote is backfilled."""
        path = tmp_path / "core.db"
        first = Store(path)
        first.put_verdict(_verdict("v1"))
        first.close()
        conn = sqlite3.connect(path)
        conn.execute("DELETE FROM events")
        conn.commit()
        conn.close()
        again = Store(path)
        try:
            assert _feed(again) == []
        finally:
            again.close()

    def test_a_reopened_store_does_not_notify_for_a_non_feed_write(self, tmp_path):
        path = tmp_path / "core.db"
        first = Store(path)
        first.put_verdict(_verdict("v1"))
        first.close()
        again = Store(path)
        try:
            calls = []
            again.add_event_listener(lambda: calls.append(1))
            again.put_heartbeat("measure", "w1")
            assert calls == []
        finally:
            again.close()
