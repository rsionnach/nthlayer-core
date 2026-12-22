"""Create a database with a RELEASED nthlayer-core, for the upgrade test.

tests/test_component_state_migration.py opens a copy of the file this
writes with the Store under test. It must come from a published wheel, not
from this checkout: a database made by the code under test already has the
schema the migration is meant to produce.

Run from a directory OUTSIDE this checkout, naming the released version
and giving this script and the target by absolute path. ``--isolated
--no-project`` keeps the checkout out of the environment, so the Store
imported is the wheel's. Run from inside the checkout, uv still finds its
.venv and imports this checkout's Store, writing a database with the schema
under test (seen 2026-12-22, opensrm-gzbq); the script refuses that:

    cd "$(mktemp -d)" && uv run --isolated --no-project --with nthlayer-core==4.0.12 \
        python $REPO/tests/fixtures/make_released_db.py $REPO/tests/fixtures/released-4.0.12.sqlite3

The extension is .sqlite3 because .gitignore excludes *.db.

Files made this way: released-4.0.12.sqlite3 (schema 1.5.0, opensrm-youu)
and released-4.3.0.sqlite3 (schema 1.6.0, tests/test_store_changes.py,
opensrm-l6qh.2), and with ``--all-tables`` released-5.0.0.sqlite3 (schema
1.7.0, tests/test_recorded_by_columns.py, opensrm-gzbq), which also holds a
row in every table that gained a recorded_by column in 1.8.0:

    cd "$(mktemp -d)" && uv run --isolated --no-project --with nthlayer-core==5.0.0 \
        python $REPO/tests/fixtures/make_released_db.py --all-tables \
        $REPO/tests/fixtures/released-5.0.0.sqlite3
"""

from __future__ import annotations

import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from nthlayer_core.store import Store


def _row_tables(store: Store) -> None:
    """A row in each table without a content body (opensrm-gzbq), through
    the released Store's own write methods: a leased case, a resolved case, a
    lifted freeze and a suppression (the heartbeat and component state rows
    are written by main)."""
    for cid in ("case-leased", "case-resolved"):
        store.put_case({"id": cid, "kind": "approval", "priority": "P1",
                        "created_at": "2026-12-21T10:00:00+00:00",
                        "underlying_verdict": f"vrd-{cid}", "service": "checkout"})
    store.acquire_lease("case-leased", "bench-alice", "2099-01-01T00:00:00+00:00")
    store.resolve_case("case-resolved", "res-1")
    store.put_change_freeze({"name": "freeze-1", "declared_by": "release-manager",
                             "declared_at": "2026-12-21T10:00:00+00:00",
                             "active_from": "2026-12-21T10:00:00+00:00",
                             "active_until": "2026-12-22T10:00:00+00:00"})
    store.lift_change_freeze("freeze-1", "release-manager")
    store.put_suppression("correlate", "duplicate", "vrd-s1",
                          suppressed_at="2026-12-21T10:00:00+00:00")


def main(target: str, all_tables: bool = False) -> None:
    import nthlayer_core

    source = Path(nthlayer_core.__file__).resolve()
    if Path(__file__).resolve().parents[2] in source.parents:
        raise SystemExit(f"imported this checkout's nthlayer_core ({source}), not a released wheel")
    path = Path(target)
    if path.exists():
        raise SystemExit(f"{path} exists; remove it first")
    store = Store(path)
    # Rows the released version can write: its three component_state columns.
    store.put_component_state("legacy-full", {
        "last_cursor": "2026-11-01T00:00:00+00:00",
        "hysteresis_state": {"svc:slo": {"breach_count": 2}},
        "dedup_cache": {"vrd-1": True},
    })
    store.put_component_state("legacy-cursor-only", {"last_cursor": "c-17"})
    # What a worker sent to the released version: none of it was kept.
    store.put_component_state("measure", {"slo_status": {"svc:slo": "breach"}})
    # A row in another table, to show the upgrade leaves the rest alone.
    store.put_heartbeat("workers", "instance-1", {"modules": ["measure"]})
    if all_tables:
        _row_tables(store)
    store.close()
    # Fold the write-ahead log into the one file. The journal mode stays
    # WAL, as a deployed core's database is: the Store sets it on every open.
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    if mode != "wal" or path.with_name(path.name + "-wal").exists():
        raise SystemExit(f"{path}: journal mode {mode!r}, or a -wal file was left behind")
    print(f"wrote {path} with nthlayer-core {version('nthlayer-core')}")


if __name__ == "__main__":
    args = sys.argv[1:]
    flag = "--all-tables" in args
    paths = [a for a in args if a != "--all-tables"]
    if len(paths) != 1:
        raise SystemExit("usage: make_released_db.py [--all-tables] TARGET")
    main(paths[0], all_tables=flag)
