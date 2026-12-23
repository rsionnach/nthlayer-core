"""Create a database rolled back to a RELEASED nthlayer-core and written to
there, for the change-feed gap test [opensrm-s11x].

A store that has the change feed (schema 1.10.0 or later) is opened by an
older release, which writes rows with no feed row and records its own schema
version, then opened again by the current core. tests/test_change_feed_store.py
opens a copy of the file this writes. Two stages, each with a different core:

1. ``current``: run from THIS checkout, so the Store has the feed:

       uv run --frozen --extra dev python tests/fixtures/make_rolled_back_db.py \
           current /tmp/rolled-back.sqlite3

2. ``released``: run from a directory OUTSIDE this checkout with a released
   wheel, as make_released_db.py is, so the Store imported is the wheel's:

       cd "$(mktemp -d)" && uv run --isolated --no-project --with nthlayer-core==5.0.0 \
           python $REPO/tests/fixtures/make_rolled_back_db.py \
           released /tmp/rolled-back.sqlite3

   then copy the file to tests/fixtures/rolled-back-5.0.0.sqlite3. The
   extension is .sqlite3 because .gitignore excludes *.db.

   Run both stages again with nthlayer-core==5.2.0 for
   rolled-back-5.2.0.sqlite3: 5.2.0 is the last release before the feed
   and records schema 1.9.0, the newest version the backfill must treat as
   older than 1.10.0.

The file holds case-before and the assessment rb-shared (written with the
feed, one feed row each), and case-during and the case rb-shared (written by
the release, case-during leased there: no feed row at all), and records the
release's schema version: 1.7.0 for 5.0.0, 1.9.0 for 5.2.0. The shared id
is in two kinds, so the backfill has to key on kind and id, not on id alone.
"""
from __future__ import annotations

import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from nthlayer_core.store import Store


def _case(cid: str, created_at: str) -> dict:
    return {"id": cid, "kind": "approval", "priority": "P1", "created_at": created_at,
            "underlying_verdict": f"vrd-{cid}", "service": "checkout"}


def _checkpoint(path: Path) -> None:
    # Fold the write-ahead log into the one file, as make_released_db.py does.
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    if path.with_name(path.name + "-wal").exists():
        raise SystemExit(f"{path}: a -wal file was left behind")


def main(stage: str, target: str) -> None:
    import nthlayer_core

    source = Path(nthlayer_core.__file__).resolve()
    from_checkout = Path(__file__).resolve().parents[2] in source.parents
    path = Path(target)
    if stage == "current":
        if not from_checkout:
            raise SystemExit(f"imported {source}, not this checkout's nthlayer_core")
        if path.exists():
            raise SystemExit(f"{path} exists; remove it first")
        store = Store(path)
        store.put_case(_case("case-before", "2026-12-21T09:00:00+00:00"))
        # The shape correlate posts (tests/test_change_feed_store.py _snapshot).
        store.put_assessment({"id": "rb-shared", "service": "checkout",
                              "kind": "correlation_snapshot",
                              "created_at": "2026-12-21T09:30:00+00:00",
                              "data": {"parent_ids": []}})
    elif stage == "released":
        if from_checkout:
            raise SystemExit(
                f"imported this checkout's nthlayer_core ({source}), not a released wheel")
        if not path.exists():
            raise SystemExit(f"{path} does not exist; run the current stage first")
        store = Store(path)
        store.put_case(_case("case-during", "2026-12-21T10:00:00+00:00"))
        store.acquire_lease("case-during", "bench-alice", "2099-01-01T00:00:00+00:00")
        store.put_case(_case("rb-shared", "2026-12-21T11:00:00+00:00"))
    else:
        raise SystemExit(f"unknown stage {stage!r}: current or released")
    store.close()
    _checkpoint(path)
    print(f"{stage}: wrote {path} with nthlayer-core {version('nthlayer-core')}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: make_rolled_back_db.py current|released TARGET")
    main(sys.argv[1], sys.argv[2])
