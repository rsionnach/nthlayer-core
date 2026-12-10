"""Create a database with a RELEASED nthlayer-core, for the upgrade test.

tests/test_component_state_migration.py opens a copy of the file this
writes with the Store under test. It must come from a published wheel, not
from this checkout: a database made by the code under test already has the
schema the migration is meant to produce.

Run from the repo root, naming the released version. `--no-project` keeps
this checkout out of the environment, so the Store imported is the wheel's:

    uv run --no-project --with nthlayer-core==4.0.12 \
        python tests/fixtures/make_released_db.py tests/fixtures/released-4.0.12.sqlite3

The extension is .sqlite3 because .gitignore excludes *.db.

Files made this way: released-4.0.12.sqlite3 (schema 1.5.0, opensrm-youu)
and released-4.3.0.sqlite3 (schema 1.6.0, tests/test_store_changes.py,
opensrm-l6qh.2).
"""

from __future__ import annotations

import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from nthlayer_core.store import Store


def main(target: str) -> None:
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
    main(sys.argv[1])
