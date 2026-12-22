"""Upgrading a database made by a released nthlayer-core (opensrm-youu).

The first in-place migration in core: `component_state` gains a `state`
column. tests/fixtures/released-4.0.12.sqlite3 was written by the published
4.0.12 wheel (tests/fixtures/make_released_db.py says how); a database made
by this checkout would already have the column.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nthlayer_core.store import SCHEMA_VERSION, Store

_RELEASED = Path(__file__).parent / "fixtures" / "released-4.0.12.sqlite3"

# What the released version's GET returned for the rows it wrote.
_LEGACY_ROWS = {
    "legacy-full": {
        "component": "legacy-full",
        "last_cursor": "2026-11-01T00:00:00+00:00",
        "hysteresis_state": {"svc:slo": {"breach_count": 2}},
        "dedup_cache": {"vrd-1": True},
    },
    "legacy-cursor-only": {
        "component": "legacy-cursor-only", "last_cursor": "c-17",
        "hysteresis_state": None, "dedup_cache": None,
    },
    # A worker's PUT to the released version: every key was dropped.
    "measure": {
        "component": "measure", "last_cursor": None,
        "hysteresis_state": None, "dedup_cache": None,
    },
}


def _columns(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [row[1] for row in conn.execute("PRAGMA table_info(component_state)")]
    finally:
        conn.close()


@pytest.fixture
def released_db(tmp_path) -> Path:
    path = tmp_path / "released.db"
    shutil.copyfile(_RELEASED, path)
    return path


def test_the_fixture_is_a_released_schema(released_db):
    """Guards the tests below: they prove nothing against a database that
    already has the column."""
    assert _columns(released_db) == [
        "component", "last_cursor", "hysteresis_state", "dedup_cache"]
    conn = sqlite3.connect(released_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM component_state").fetchone()[0] == 3
        assert conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0] == "1.5.0"
    finally:
        conn.close()


def test_opening_adds_the_column_and_keeps_the_old_ones(released_db):
    Store(released_db).close()
    # recorded_by: schema 1.8.0 (opensrm-gzbq, tests/test_recorded_by_columns.py).
    assert _columns(released_db) == [
        "component", "last_cursor", "hysteresis_state", "dedup_cache", "state", "recorded_by"]


@pytest.mark.parametrize("component", ["legacy-full", "legacy-cursor-only", "measure"])
def test_rows_written_before_the_upgrade_read_as_they_did(released_db, component):
    store = Store(released_db)
    try:
        assert store.get_component_state(component) == _LEGACY_ROWS[component]
    finally:
        store.close()


def test_a_put_after_the_upgrade_is_stored_whole(released_db):
    store = Store(released_db)
    try:
        body = {"slo_status": {"svc:slo": "breach"}, "autonomy_levels": {"svc": "advisor"}}
        store.put_component_state("measure", body)
        assert store.get_component_state("measure") == {**body, "component": "measure"}
        # The other rows are untouched.
        assert store.get_component_state("legacy-full") == _LEGACY_ROWS["legacy-full"]
    finally:
        store.close()


def test_a_put_over_an_old_row_leaves_none_of_it(released_db):
    store = Store(released_db)
    try:
        store.put_component_state("legacy-full", {"cursor": "new"})
        assert store.get_component_state("legacy-full") == {
            "cursor": "new", "component": "legacy-full"}
    finally:
        store.close()


def test_other_tables_are_left_alone(released_db):
    store = Store(released_db)
    try:
        beats = store.get_heartbeats()
        assert [(b["component"], b["instance_id"], json.loads(b["state"])) for b in beats] == [
            ("workers", "instance-1", {"modules": ["measure"]})]
    finally:
        store.close()


def test_opening_again_changes_nothing(released_db):
    first = Store(released_db)
    first.put_component_state("measure", {"k": [1, 2]})
    first.close()
    second = Store(released_db)
    try:
        assert _columns(released_db) == [
            "component", "last_cursor", "hysteresis_state", "dedup_cache", "state", "recorded_by"]
        assert second.get_component_state("measure") == {"k": [1, 2], "component": "measure"}
        assert second.get_component_state("legacy-full") == _LEGACY_ROWS["legacy-full"]
    finally:
        second.close()


def test_two_stores_on_one_upgraded_file_see_each_other(released_db):
    one, two = Store(released_db), Store(released_db)
    try:
        one.put_component_state("a", {"n": 1})
        assert two.get_component_state("a") == {"n": 1, "component": "a"}
    finally:
        one.close()
        two.close()


def test_stores_opening_one_released_file_at_once_all_succeed(released_db):
    """Several core processes starting together must not each try to add
    the column: the second ALTER would fail with a duplicate column."""
    barrier = threading.Barrier(8)

    def open_store(_: int) -> list[str]:
        barrier.wait(timeout=10)
        store = Store(released_db)
        try:
            return sorted(store.get_component_state("legacy-cursor-only"))
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(open_store, range(8)))
    assert results == [["component", "dedup_cache", "hysteresis_state", "last_cursor"]] * 8
    assert _columns(released_db).count("state") == 1


def test_the_schema_version_moves(released_db):
    assert SCHEMA_VERSION != "1.5.0"
    store = Store(released_db)
    try:
        row = store._get_conn().execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
        assert row["value"] == SCHEMA_VERSION
    finally:
        store.close()


def test_a_new_database_has_the_column(tmp_path):
    Store(tmp_path / "new.db").close()
    assert _columns(tmp_path / "new.db") == [
        "component", "last_cursor", "hysteresis_state", "dedup_cache", "state", "recorded_by"]
