"""Typed relations: indexed by kind, kept out of lineage, read by retention
[opensrm-gz58].

The relation table these tests pin is decision 3 of the opensrm-7t3q ruling,
nthlayer/docs/superpowers/decisions/verdict-wire-shape.md. RULING_TABLE below
is copied from that record, not from common or from the code under test;
test_ruling_table_matches_common fails if common's RELATION_RULES drifts from
it, so a fixture cannot quietly agree with a changed implementation.

Relation entries are built with common's Relation and serialised by
dataclasses.asdict, which is how verdicts.to_dict writes them on the wire.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from structlog.testing import capture_logs
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import RELATION_KINDS_RETAINING_TARGET, RELATION_RULES, Relation

from nthlayer_core.server import app, set_store
from nthlayer_core.store import SCHEMA_VERSION, Store, parse_relations

# verdict-wire-shape.md decision 3: kind -> (target kinds, keeps target alive).
RULING_TABLE = {
    "outcome_of": ({"verdict"}, True),
    "reverses": ({"verdict"}, True),
    "annotates": ({"verdict"}, True),
    "cause": ({"verdict"}, True),
    "evidence": ({"verdict", "assessment"}, False),
    "trigger": ({"verdict", "assessment"}, False),
}
RETAINING = sorted(k for k, (_, keeps) in RULING_TABLE.items() if keeps)
NOT_RETAINING = sorted(k for k, (_, keeps) in RULING_TABLE.items() if not keeps)
# Collection-time guards: an empty list would parametrise to zero tests.
assert len(RETAINING) == 4
assert len(NOT_RETAINING) == 2

_RELEASED = Path(__file__).parent / "fixtures" / "released-4.0.12.sqlite3"


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def _ts(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def _rel(kind: str, target: str, target_kind: str = "verdict") -> dict:
    return asdict(Relation(kind=kind, id=target, target_kind=target_kind))


def _verdict(vid: str, *, days_ago: int = 0, parent_ids=None, relations=None) -> dict:
    record = {
        "id": vid,
        "type": "action_request",
        "service": "test",
        "created_at": _ts(days_ago),
        "parent_ids": parent_ids or [],
    }
    if relations is not None:
        record["relations"] = relations
    return record


def test_ruling_table_matches_common():
    assert {
        kind: (set(rule.target_kinds), rule.retains_target)
        for kind, rule in RELATION_RULES.items()
    } == RULING_TABLE


class TestIndex:
    def test_each_relation_is_indexed_by_kind(self, store):
        store.put_verdict(_verdict("v-target"))
        store.put_verdict(_verdict("v-child", relations=[
            _rel("cause", "v-target"),
            _rel("evidence", "asm-1", "assessment"),
        ]))
        assert store.relations_to("v-target") == [{
            "source_id": "v-child", "kind": "cause",
            "target_id": "v-target", "target_kind": "verdict",
        }]

    def test_an_assessment_target_is_not_dropped(self, store):
        """The lineage JOIN to verdicts drops assessment ancestors; the
        relations index is not joined, so an evidence target survives."""
        store.put_verdict(_verdict("v-measure", relations=[
            _rel("evidence", "asm-1", "assessment"),
        ]))
        assert store.relations_to("asm-1") == [{
            "source_id": "v-measure", "kind": "evidence",
            "target_id": "asm-1", "target_kind": "assessment",
        }]

    def test_filter_by_kind(self, store):
        store.put_verdict(_verdict("v-target"))
        store.put_verdict(_verdict("v-a", relations=[_rel("cause", "v-target")]))
        store.put_verdict(_verdict("v-b", relations=[_rel("annotates", "v-target")]))
        store.put_verdict(_verdict("v-c", relations=[_rel("evidence", "v-target")]))
        assert [r["source_id"] for r in store.relations_to("v-target", {"annotates"})] == ["v-b"]
        assert [r["source_id"] for r in store.relations_to("v-target", {"cause", "evidence"})] == [
            "v-a", "v-c"]
        assert store.relations_to("v-target", set()) == []

    def test_relations_do_not_enter_lineage(self, store):
        """parent_ids is the chain; a relation is not an ancestor."""
        store.put_verdict(_verdict("v-target"))
        store.put_verdict(_verdict("v-child", relations=[_rel("cause", "v-target")]))
        assert store.ancestors_of("v-child") == []
        assert store.descendants_of("v-target") == []

    def test_a_duplicate_entry_is_one_row(self, store):
        store.put_verdict(_verdict("v-child", relations=[
            _rel("cause", "v-x"), _rel("cause", "v-x"),
        ]))
        assert len(store.relations_to("v-x")) == 1

    @pytest.mark.parametrize("raw", [None, []])
    def test_null_and_empty_mean_none(self, store, raw):
        record = _verdict("v-1")
        record["relations"] = raw
        store.put_verdict(record)
        assert store.get_verdict("v-1")["relations"] == raw
        count = store._get_conn().execute("SELECT COUNT(*) FROM relations").fetchone()[0]
        assert count == 0


# Each is refused by common's from_dict (serialise._parse_relations), which
# is the rule a canonical verdict meets.
MALFORMED = {
    "not-a-list": {"kind": "cause", "id": "v-x", "target_kind": "verdict"},
    "entry-is-string": ["v-x"],
    "entry-is-null": [None],
    "entry-is-number": [7],
    "missing-target-kind": [{"kind": "cause", "id": "v-x"}],
    "unknown-kind": [{"kind": "caused_by", "id": "v-x", "target_kind": "verdict"}],
    "unknown-target-kind": [{"kind": "evidence", "id": "v-x", "target_kind": "case"}],
    "retaining-kind-at-assessment": [{"kind": "outcome_of", "id": "a-x", "target_kind": "assessment"}],
    "empty-id": [{"kind": "cause", "id": "", "target_kind": "verdict"}],
    "non-string-id": [{"kind": "cause", "id": 7, "target_kind": "verdict"}],
}
assert len(sorted(MALFORMED)) == 10


class TestMalformed:
    @pytest.mark.parametrize("name", sorted(MALFORMED))
    def test_common_refuses_each_case(self, name):
        """Guards the fixtures: each must be malformed by common's rule, not
        merely by core's copy of it."""
        from nthlayer_common.verdicts.serialise import _parse_relations

        with pytest.raises(ValueError):
            _parse_relations(MALFORMED[name])

    @pytest.mark.parametrize("name", sorted(MALFORMED))
    def test_parse_refuses(self, name):
        with pytest.raises(ValueError):
            parse_relations(MALFORMED[name])

    @pytest.mark.parametrize("name", sorted(MALFORMED))
    def test_put_refuses_and_writes_nothing(self, store, name):
        with pytest.raises(ValueError):
            store.put_verdict(_verdict("v-bad", parent_ids=["v-p"], relations=MALFORMED[name]))
        assert store.get_verdict("v-bad") is None
        assert store.ancestors_of("v-bad") == []


class TestRetentionByKind:
    @pytest.mark.parametrize("kind", RETAINING)
    def test_a_young_child_keeps_its_target(self, store, kind):
        store.put_verdict(_verdict("v-old", days_ago=400))
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[_rel(kind, "v-old")]))
        assert store.run_retention()["verdicts"] == 0
        assert store.get_verdict("v-old") is not None

    @pytest.mark.parametrize("kind", NOT_RETAINING)
    def test_a_young_child_does_not_keep_its_target(self, store, kind):
        store.put_verdict(_verdict("v-old", days_ago=400))
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[_rel(kind, "v-old")]))
        assert store.run_retention()["verdicts"] == 1
        assert store.get_verdict("v-old") is None
        # The surviving child still names it.
        assert [r["source_id"] for r in store.relations_to("v-old")] == ["v-young"]

    @pytest.mark.parametrize("kind", RETAINING)
    def test_an_old_child_does_not_keep_its_target(self, store, kind):
        store.put_verdict(_verdict("v-old", days_ago=400))
        store.put_verdict(_verdict("v-old-child", days_ago=380, relations=[_rel(kind, "v-old")]))
        assert store.run_retention()["verdicts"] == 2
        assert store.relations_to("v-old") == []

    def test_a_retaining_relation_beside_a_non_retaining_one_keeps(self, store):
        store.put_verdict(_verdict("v-old", days_ago=400))
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[
            _rel("evidence", "v-old"), _rel("annotates", "v-old"),
        ]))
        assert store.run_retention()["verdicts"] == 0

    def test_a_relation_retains_through_a_kept_holder(self, store):
        """Amended decision 3 (opensrm-ck42): a target outlives the verdict
        naming it, whatever keeps that verdict. Before, v-grand was pruned."""
        store.put_verdict(_verdict("v-grand", days_ago=500))
        store.put_verdict(_verdict("v-mid", days_ago=450, relations=[_rel("cause", "v-grand")]))
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[_rel("cause", "v-mid")]))
        assert store.run_retention()["verdicts"] == 0
        assert store.get_verdict("v-grand") is not None

    def test_relation_rows_go_with_their_holder(self, store):
        store.put_verdict(_verdict("v-old-child", days_ago=400, relations=[
            _rel("evidence", "asm-1", "assessment"),
        ]))
        store.run_retention()
        assert store.relations_to("asm-1") == []


class TestRetentionClosure:
    """The kept set of amended decision 3 (verdict-wire-shape.md, opensrm-ck42):
    seeded by the window and by cases, closed under chain ancestry and
    relations of a kind in RELATION_KINDS_RETAINING_TARGET. Each scenario below is one the record's
    Amendment section names, or a closure step the rule implies."""

    def _case(self, store, verdict_id: str) -> None:
        store.put_case({
            "id": f"case-{verdict_id}", "kind": "approval_required", "priority": "P1",
            "created_at": _ts(10), "underlying_verdict": verdict_id,
        })

    @pytest.mark.parametrize("kind", RETAINING)
    def test_a_case_held_holder_keeps_its_target(self, store, kind):
        """An old holder kept alive by a case keeps its target, for every
        retaining kind (an outcome child keeps its decision)."""
        store.put_verdict(_verdict("v-decision", days_ago=500))
        store.put_verdict(_verdict("v-held", days_ago=450, relations=[_rel(kind, "v-decision")]))
        self._case(store, "v-held")
        assert store.run_retention()["verdicts"] == 0
        assert store.get_verdict("v-decision") is not None

    def test_a_case_held_verdict_keeps_its_chain_ancestor(self, store):
        """The chain gap the amendment closes: before, v-parent was pruned."""
        store.put_verdict(_verdict("v-parent", days_ago=500))
        store.put_verdict(_verdict("v-held", days_ago=450, parent_ids=["v-parent"]))
        self._case(store, "v-held")
        assert store.run_retention()["verdicts"] == 0
        assert store.get_verdict("v-parent") is not None

    def test_a_breach_outlives_the_autonomy_change_it_caused(self, store):
        """The opensrm-hq2z shape: the change names its breach as a cause and
        is kept by its own younger resolution record (parent_ids)."""
        store.put_verdict(_verdict("v-breach", days_ago=370))
        store.put_verdict(_verdict("v-change", days_ago=370, relations=[_rel("cause", "v-breach")]))
        store.put_verdict(_verdict("out-v-change", days_ago=360, parent_ids=["v-change"]))
        assert store.run_retention()["verdicts"] == 0
        assert store.get_verdict("v-breach") is not None

    def test_chain_and_relation_steps_alternate(self, store):
        """young -chain-> a -cause-> b -chain-> c -annotates-> d: each step
        needs the one before, so this takes four expansions."""
        store.put_verdict(_verdict("v-d", days_ago=600))
        store.put_verdict(_verdict("v-c", days_ago=590, relations=[_rel("annotates", "v-d")]))
        store.put_verdict(_verdict("v-b", days_ago=580, parent_ids=["v-c"]))
        store.put_verdict(_verdict("v-a", days_ago=570, relations=[_rel("cause", "v-b")]))
        store.put_verdict(_verdict("v-young", days_ago=10, parent_ids=["v-a"]))
        assert store.run_retention()["verdicts"] == 0
        assert {v: store.get_verdict(v) is not None for v in ("v-a", "v-b", "v-c", "v-d")} == {
            "v-a": True, "v-b": True, "v-c": True, "v-d": True}

    @pytest.mark.parametrize("kind", NOT_RETAINING)
    def test_a_kept_holder_does_not_keep_a_non_retaining_target(self, store, kind):
        store.put_verdict(_verdict("v-old", days_ago=500))
        store.put_verdict(_verdict("v-held", days_ago=450, relations=[_rel(kind, "v-old")]))
        self._case(store, "v-held")
        assert store.run_retention()["verdicts"] == 1
        assert store.get_verdict("v-old") is None
        assert store.get_verdict("v-held") is not None

    def test_a_non_retaining_step_ends_the_closure(self, store):
        """young -evidence-> a -cause-> b: a is not kept, so neither is b."""
        store.put_verdict(_verdict("v-b", days_ago=600))
        store.put_verdict(_verdict("v-a", days_ago=590, relations=[_rel("cause", "v-b")]))
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[_rel("evidence", "v-a")]))
        assert store.run_retention()["verdicts"] == 2

    def test_a_relation_cycle_with_a_kept_member_is_kept(self, store):
        store.put_verdict(_verdict("v-x", days_ago=500, relations=[_rel("cause", "v-y")]))
        store.put_verdict(_verdict("v-y", days_ago=500, relations=[_rel("annotates", "v-x")]))
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[_rel("reverses", "v-x")]))
        assert store.run_retention()["verdicts"] == 0

    def test_a_relation_cycle_nothing_reaches_is_pruned(self, store):
        """A cycle does not keep itself: only the seeds start the closure."""
        store.put_verdict(_verdict("v-x", days_ago=500, relations=[_rel("cause", "v-y")]))
        store.put_verdict(_verdict("v-y", days_ago=500, relations=[_rel("annotates", "v-x")]))
        assert store.run_retention()["verdicts"] == 2

    def test_a_second_run_on_one_connection_starts_clean(self, store):
        """The kept set is per run: a verdict kept by the first run's case is
        pruned by the second once the case is gone."""
        store.put_verdict(_verdict("v-old", days_ago=500))
        self._case(store, "v-old")
        assert store.run_retention()["verdicts"] == 0
        with store.write_transaction() as conn:
            conn.execute("DELETE FROM cases")
        assert store.run_retention()["verdicts"] == 1
        assert store.get_verdict("v-old") is None

    def test_retention_logs_what_the_closure_kept(self, store):
        """opensrm-lc9h: one event per run says how many old verdicts the
        closure kept, how deep it went, and how many it pruned."""
        store.put_verdict(_verdict("v-b", days_ago=600))
        store.put_verdict(_verdict("v-a", days_ago=590, relations=[_rel("cause", "v-b")]))
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[_rel("annotates", "v-a")]))
        store.put_verdict(_verdict("v-other-young", days_ago=5))
        store.put_verdict(_verdict("v-lone", days_ago=500))
        before = datetime.now(timezone.utc)
        with capture_logs() as logs:
            store.run_retention({"verdicts": 400})
        after = datetime.now(timezone.utc)
        events = [e for e in logs if e["event"] == "core_retention_verdicts_kept"]
        assert len(events) == 1
        assert {k: events[0][k] for k in ("kept_past_window", "depth", "deleted", "log_level")} == {
            "kept_past_window": 2, "depth": 2, "deleted": 1, "log_level": "info"}
        # The logged cutoff is the verdict window's, not another table's.
        cutoff = datetime.fromisoformat(events[0]["cutoff"])
        assert before - timedelta(days=400) <= cutoff <= after - timedelta(days=400)

    def test_retention_logs_nothing_kept_past_the_window(self, store):
        store.put_verdict(_verdict("v-young", days_ago=10))
        with capture_logs() as logs:
            store.run_retention()
        events = [e for e in logs if e["event"] == "core_retention_verdicts_kept"]
        assert [(e["kept_past_window"], e["depth"], e["deleted"]) for e in events] == [(0, 0, 0)]

    def test_a_dangling_target_is_not_logged_as_kept(self, store):
        """A relation can name a verdict core never stored. It enters the
        kept set at depth 1 but keeps nothing, so the log reports neither."""
        store.put_verdict(_verdict("v-young", days_ago=10, relations=[_rel("cause", "v-missing")]))
        with capture_logs() as logs:
            store.run_retention()
        events = [e for e in logs if e["event"] == "core_retention_verdicts_kept"]
        assert [(e["kept_past_window"], e["depth"]) for e in events] == [(0, 0)]

    def test_a_rolled_back_run_logs_nothing(self, store):
        """The event reports committed deletions only: a later statement in
        the same transaction failing rolls the verdict delete back too."""
        store.put_verdict(_verdict("v-lone", days_ago=500))
        with store.write_transaction() as conn:
            conn.execute("DROP TABLE suppressions")
        with capture_logs() as logs, pytest.raises(sqlite3.OperationalError):
            store.run_retention()
        assert [e for e in logs if e["event"] == "core_retention_verdicts_kept"] == []
        assert store.get_verdict("v-lone") is not None

    def test_the_frontier_is_indexed_by_depth(self, store):
        """opensrm-lc9h: without an index on depth each pass scans the whole
        kept set while the write lock is held."""
        with store.write_transaction() as conn:
            Store._mark_kept_verdicts(conn, _ts(365))
            columns = [row[2] for row in conn.execute(
                "PRAGMA temp.index_info('retention_kept_depth')")]
            kinds = sorted(RELATION_KINDS_RETAINING_TARGET)
            lineage_step, relation_step = Store._frontier_steps()
            plans = {
                name: [row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
                for name, sql, params in (
                    ("lineage", lineage_step, (1, 0)),
                    ("relations", relation_step, (1, 0, *kinds)),
                )
            }
            conn.execute("DROP TABLE temp.retention_kept")
        assert columns == ["depth"]
        # Each pass reads only the last pass's ids: an equality search on the
        # depth index. A range (depth<=?) also uses the index but re-reads
        # every earlier pass, which INSERT OR IGNORE would hide.
        assert {name: any("USING INDEX retention_kept_depth (depth=?)" in step for step in plan)
                for name, plan in plans.items()} == {"lineage": True, "relations": True}


# -- Upgrading a released database -------------------------------------------

def _insert_as_released(path: Path, vid: str, relations) -> None:
    """Write a row the way the released put_verdict did: the body verbatim."""
    content = _verdict(vid, relations=relations)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO verdicts (id, type, service, created_at, chain_depth, parent_ids, content)"
            " VALUES (?, ?, ?, ?, 0, '[]', ?)",
            (vid, content["type"], content["service"], content["created_at"], json.dumps(content)),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def released_db(tmp_path) -> Path:
    path = tmp_path / "released.db"
    shutil.copyfile(_RELEASED, path)
    return path


class TestUpgrade:
    def test_the_fixture_has_no_relations_table(self, released_db):
        conn = sqlite3.connect(released_db)
        try:
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'relations'").fetchone() is None
        finally:
            conn.close()

    def test_stored_relations_are_backfilled(self, released_db):
        _insert_as_released(released_db, "v-good", [
            _rel("cause", "v-t"), _rel("evidence", "asm-1", "assessment"),
        ])
        # Bad entries BEFORE a good one: the good one is still indexed. The
        # null entry is one only an isinstance check refuses ("kind" in None
        # is a TypeError, which would stop the store from starting).
        _insert_as_released(released_db, "v-mixed", [
            {"kind": "caused_by", "id": "v-t", "target_kind": "verdict"},
            None,
            _rel("annotates", "v-t"),
        ])
        _insert_as_released(released_db, "v-not-list", {"kind": "cause"})
        _insert_as_released(released_db, "v-none", None)
        with capture_logs() as logs:
            store = Store(released_db)
        try:
            skipped = [e for e in logs if e["event"] == "core_relations_backfill_skipped"]
            assert len(skipped) == 1
            assert skipped[0]["log_level"] == "warning"
            # Two bad entries in v-mixed, one non-list value in v-not-list.
            assert skipped[0]["entries"] == 3
            assert skipped[0]["verdict_ids"] == ["v-mixed", "v-not-list"]
            assert [(r["source_id"], r["kind"]) for r in store.relations_to("v-t")] == [
                ("v-good", "cause"), ("v-mixed", "annotates")]
            assert [r["source_id"] for r in store.relations_to("asm-1")] == ["v-good"]
            assert store.get_verdict("v-not-list")["relations"] == {"kind": "cause"}
            row = store._get_conn().execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            assert row["value"] == SCHEMA_VERSION == "1.11.0"
        finally:
            store.close()

    def test_backfill_runs_once(self, released_db):
        _insert_as_released(released_db, "v-good", [_rel("cause", "v-t")])
        Store(released_db).close()
        # A row the index lost after the upgrade is not re-created by reopening.
        conn = sqlite3.connect(released_db)
        conn.execute("DELETE FROM relations")
        conn.commit()
        conn.close()
        store = Store(released_db)
        try:
            assert store.relations_to("v-t") == []
        finally:
            store.close()

    def test_retention_after_upgrade_reads_backfilled_rows(self, released_db):
        conn = sqlite3.connect(released_db)
        old = _verdict("v-old", days_ago=400)
        conn.execute(
            "INSERT INTO verdicts (id, type, service, created_at, chain_depth, parent_ids, content)"
            " VALUES (?, ?, ?, ?, 0, '[]', ?)",
            ("v-old", old["type"], old["service"], old["created_at"], json.dumps(old)),
        )
        conn.commit()
        conn.close()
        _insert_as_released(released_db, "v-young", [_rel("outcome_of", "v-old")])
        store = Store(released_db)
        try:
            assert store.run_retention()["verdicts"] == 0
            assert store.get_verdict("v-old") is not None
        finally:
            store.close()


# -- POST /verdicts -----------------------------------------------------------

@pytest.fixture
async def client(store):
    set_store(store)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    set_store(None)


def _envelope(record: dict) -> dict:
    return {
        "specversion": "1.0",
        "type": "io.nthlayer.verdict.action_request.v1",
        "source": "urn:nthlayer:test:default",
        "id": record["id"],
        "time": record["created_at"],
        "datacontenttype": "application/json",
        "data": record,
    }


class TestPostVerdict:
    async def test_relations_are_indexed(self, client, store):
        resp = await client.post("/verdicts", json=_verdict("v-1", relations=[_rel("cause", "v-0")]))
        assert resp.status_code == 201
        assert [r["source_id"] for r in store.relations_to("v-0", {"cause"})] == ["v-1"]

    @pytest.mark.parametrize("name", sorted(MALFORMED))
    @pytest.mark.parametrize("wrap", [False, True])
    async def test_malformed_relations_are_422(self, client, store, name, wrap):
        record = _verdict("v-bad", relations=MALFORMED[name])
        resp = await client.post("/verdicts", json=_envelope(record) if wrap else record)
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"] == "verdict_invalid"
        assert body["detail"]["fields"] == ["relations"]
        assert body["envelope_version"] == ("1.0" if wrap else None)
        assert store.get_verdict("v-bad") is None
