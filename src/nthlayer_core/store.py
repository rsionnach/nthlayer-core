"""Unified SQLite store for nthlayer-core.

Implements the 8-table schema from NTHLAYER-SERVE-MODE-v2.1 §3.5,
adapted for v1.5 (string IDs instead of IPLD CIDs, JSON TEXT instead of CBOR BLOB).

The store is owned exclusively by the core process. Workers and bench
access it via the core's HTTP API — never directly.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Collection
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import structlog
from nthlayer_common.changes import normalize_service_ref

# Which outcomes an override may replace stays common's rule, as it was for
# the in-place path (opensrm-9pz6); public since common 5.19.0 (opensrm-dnwp).
from nthlayer_common.overrides import OPEN_FOR_OVERRIDE
from nthlayer_common.verdicts.models import (
    RELATION_KINDS_RETAINING_TARGET,
    AccuracyReport,
    Outcome,
    Override,
    Relation,
    Verdict,
)
from nthlayer_common.verdicts.serialise import from_dict, to_dict
from nthlayer_common.verdicts.store import (
    AccuracyFilter,
    VerdictFilter,
    VerdictStore,
)

from nthlayer_core import __version__ as core_version

SCHEMA_VERSION = "1.11.0"

_log = structlog.get_logger(__name__)

_RELATION_KEYS = ("kind", "id", "target_kind")

# Typed relations index [opensrm-gz58]: one row per entry of a verdict's
# `relations`, so a child can be found by what it names and why. Created by
# _migrate rather than _SCHEMA, because a database from before 1.6.0 needs
# the rows its stored verdicts already carry backfilled at the same moment.
_RELATIONS_DDL = """
CREATE TABLE relations (
    source_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    PRIMARY KEY (source_id, kind, target_id, target_kind)
);
CREATE INDEX idx_relations_target_kind ON relations(target_id, kind);
"""


# Deploy and config changes [opensrm-l6qh.2]. `service` holds the bare name
# (normalize_service_ref), so a change posted under a ref form is found by
# either form; `occurred_at` holds utc_key's fixed-width UTC text, so text
# comparison and ordering are instant comparison and ordering. `content` is
# change_to_dict's record (service as posted), with core's received_at. Created by _migrate,
# like relations, so a 1.6.0 database gains it in one write transaction.
_CHANGES_DDL = """
CREATE TABLE IF NOT EXISTS changes (
    id TEXT PRIMARY KEY,
    service TEXT NOT NULL,
    environment TEXT NOT NULL,
    change_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_changes_service_occurred ON changes(service, occurred_at);
"""


# The change feed [opensrm-8fn6, schema 1.10.0]: one row per verdict,
# assessment and case write, in the write's own transaction, so ``seq`` is the
# commit order and a cursor on it cannot skip a committed row the way a
# created_at cursor can (workers-event-triggered-reconcilers.md, item 1).
# AUTOINCREMENT, so a seq is never reused even after the newest row goes.
_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    op TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_kind_seq ON events(kind, seq);
"""

# Every kind _record_event is called with; GET /events refuses any other.
EVENT_KIND_VERDICT = "verdict"
EVENT_KIND_ASSESSMENT = "assessment"
EVENT_KIND_CASE = "case"
EVENT_KINDS = (EVENT_KIND_VERDICT, EVENT_KIND_ASSESSMENT, EVENT_KIND_CASE)
EVENT_CREATED = "created"
EVENT_UPDATED = "updated"


def _now_key() -> str:
    return utc_key(datetime.now(timezone.utc).isoformat())


def _record_event(conn: sqlite3.Connection, kind: str, record_id: str, op: str) -> None:
    """Append one feed row inside the caller's write transaction."""
    conn.execute(
        "INSERT INTO events (kind, record_id, op, at) VALUES (?, ?, ?, ?)",
        (kind, record_id, op, _now_key()),
    )


def utc_key(timestamp: str) -> str:
    """An ISO 8601 timestamp with a timezone as fixed-width UTC text.

    Every stored occurred_at and every query bound goes through this, so
    SQLite's text comparison orders instants: ``2026-12-10T09:00:00.500000+00:00``
    sorts before ``2026-12-10T09:00:01.000000+00:00``, which their
    isoformat() spellings (``...:00.500000`` vs ``...:01``) only do by luck.
    GET /changes validates its bounds with it too, so the handler and the
    query cannot disagree on what a bound is [opensrm-8t9x].

    Raises:
        ValueError: its message is the reason, fit for a client: ``not an
            ISO 8601 timestamp``, ``timezone required`` or ``out of range
            in UTC``.
    """
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError as exc:
        raise ValueError("not an ISO 8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timezone required")
    try:
        utc = parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("out of range in UTC") from exc
    return utc.isoformat(timespec="microseconds")


def _time_key(timestamp: Any) -> Any:
    """utc_key for a stored or compared verdict, assessment, case or
    suppression time, kept as lenient as these columns always were.

    The column holds utc_key's fixed-width UTC text, so SQLite's text order
    is time order: before 1.9.0 it held the producer's spelling, and
    ``05:00-05:00`` (10:00 UTC) sorted, filtered and was retained by its
    local-time text [opensrm-urxy]. A time with no zone is read as UTC (as
    _normalise_timestamp always did); one that does not parse, or is not a
    string, is kept as it is, so a write it used to accept is not refused.
    The content stored beside the column is never changed.
    """
    if not isinstance(timestamp, str):
        return timestamp
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return timestamp
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return utc_key(parsed.isoformat())
    except ValueError:
        return timestamp


# The columns _time_key writes, re-keyed once by the 1.8.0 -> 1.9.0 migration.
_TIME_KEY_COLUMNS = (
    ("verdicts", "created_at"),
    ("assessments", "created_at"),
    ("cases", "created_at"),
    ("suppressions", "suppressed_at"),
)


def _predates(version: str | None, floor: tuple[int, int, int]) -> bool:
    """Whether a store's recorded schema version is older than ``floor``.

    None (a new database, whose tables are empty) and anything that does not
    read as X.Y.Z count as older: each re-key is idempotent, so running it
    needlessly costs one scan and nothing else.
    """
    if version is None:
        return True
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return True
    return tuple(int(part) for part in parts) < floor


def _predates_feed(version: str | None) -> bool:
    """Whether a store's recorded schema version is older than 1.10.0, the
    change feed and named leases: a store from before them, or one a release
    from before them last opened (rolled back) [opensrm-s11x]."""
    return _predates(version, (1, 10, 0))


def _predates_time_keys(version: str | None) -> bool:
    """Whether a store's recorded schema version is older than 1.9.0."""
    return _predates(version, (1, 9, 0))


# Named leases [opensrm-s85o, schema 1.10.0]: one holder per name, expiring
# unless renewed (workers-event-triggered-reconcilers.md item 3). The times
# are utc_key text from the server's clock, so text order is time order.
_LEASES_DDL = """
CREATE TABLE IF NOT EXISTS leases (
    name TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    renewed_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    recorded_by TEXT
);
"""

# Non-canonical verdict bodies [opensrm-5gpu, schema 1.11.0]: per producer
# and per core release, how many POST /verdicts bodies core accepted that
# common's from_dict refuses. verdict-wire-shape.md decision 1 flips
# enforcement once the count is zero across a release, so it is kept per
# release and outlives a restart. Never pruned: one row per producer and
# release.
_NONCANONICAL_DDL = """
CREATE TABLE IF NOT EXISTS noncanonical_verdicts (
    producer TEXT NOT NULL,
    core_version TEXT NOT NULL,
    count INTEGER NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_reason TEXT NOT NULL,
    last_verdict_id TEXT NOT NULL,
    PRIMARY KEY (producer, core_version)
);
"""


@dataclass(frozen=True)
class Noncanonical:
    """Why a verdict body is non-canonical, and who sent it [opensrm-5gpu]."""

    producer: str
    reason: str


LEASE_GRANTED = "granted"
LEASE_RENEWED = "renewed"
LEASE_HELD = "held"
LEASE_RELEASED = "released"
LEASE_NOT_FOUND = "not_found"


# Store.put_*_once results [opensrm-rmf9].
PUT_CREATED = "created"
PUT_DUPLICATE = "duplicate"

# Fields core stamps on a verdict or assessment, not the sender: a repeat
# from another principal is still the same record.
_RECORD_CORE_STAMPS = frozenset({"recorded_by"})

# Fields core stamps on a change, not the sender: a retry is a duplicate
# whenever the rest matches, and keeps the first receipt's stamps.
_CHANGE_CORE_STAMPS = frozenset({"received_at", "recorded_by"})

# A case's fields as created, in its columns; the rest is its lifecycle.
# The first four are present whenever the store sees a case: POST /cases
# requires kind, created_at and underlying_verdict, and derives priority
# when it is not sent (server.post_case).
_CASE_CREATION_FIELDS = (
    "kind", "priority", "created_at", "underlying_verdict", "service", "briefing")
_CASE_OPTIONAL_CREATION_FIELDS = frozenset({"service", "briefing"})
# The creation fields POST /cases may leave out but, when sent, must send as
# strings: the store's optional ones, and priority, which it derives when
# absent [opensrm-eq8w].
CASE_OPTIONAL_STRING_FIELDS = tuple(
    f for f in _CASE_CREATION_FIELDS
    if f == "priority" or f in _CASE_OPTIONAL_CREATION_FIELDS)

# What reads count as an outcome or reversal child (Store._with_derived's
# SQL names the same kinds and type): a relation of these kinds, or a legacy
# row of this type. POST /verdicts refuses both [opensrm-bjlu].
CHILD_RELATION_KINDS = frozenset({"outcome_of", "reverses"})
CHILD_TYPE = "outcome_resolution"


class RecordConflict(Exception):
    """An id already stored with different content [opensrm-rmf9]."""

    def __init__(self, kind: str, record_id: str):
        super().__init__(f"{kind} {record_id!r} exists with different content")
        self.kind = kind
        self.record_id = record_id


class ChangeConflict(RecordConflict):
    """A change was re-sent under an existing id with different content."""

    def __init__(self, change_id: str):
        super().__init__("change", change_id)

    @property
    def change_id(self) -> str:
        return self.record_id


def _comparable(
    record: dict[str, Any], stamps: frozenset[str] = _RECORD_CORE_STAMPS,
) -> Any:
    """A record as stored JSON reads back, without core's stamps."""
    return json.loads(json.dumps({k: v for k, v in record.items() if k not in stamps}))


def _repeat_outcome(kind: str, incoming: dict[str, Any], stored: dict[str, Any]) -> str:
    if _comparable(incoming) == _comparable(stored):
        return PUT_DUPLICATE
    raise RecordConflict(kind, incoming["id"])


def _case_creation(case: dict[str, Any]) -> dict[str, Any]:
    """A case body's creation fields as put_case stores them, keyed by
    _CASE_CREATION_FIELDS: a required one must be there, an optional one
    reads None when absent."""
    creation = {
        f: case.get(f) if f in _CASE_OPTIONAL_CREATION_FIELDS else case[f]
        for f in _CASE_CREATION_FIELDS
    }
    creation["created_at"] = _time_key(creation["created_at"])
    return creation


class InvalidComponentState(ValueError):
    """A component state core cannot store and hand back as it was sent.
    ``code`` says why: ``not_an_object``, ``reserved_key`` or ``not_json``."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class LeaseNotHeld(Exception):
    """A write named a lease that the holder it gave does not have.
    ``current`` is the lease's row when another holds it, None when no one
    does."""

    def __init__(self, name: str, current: dict[str, Any] | None):
        super().__init__(f"lease {name!r} is not held by the caller")
        self.name = name
        self.current = current


# GET /component-state adds this key to the stored body.
COMPONENT_STATE_RESERVED_KEY = "component"

# How deeply a component state may nest (objects and arrays, the top-level
# object being level 1). Without a set limit the interpreter's recursion
# limit decided: on Python 3.11 a body about 1,000 levels deep was refused
# while 3.12 accepted 8,000, and one just under 3.11's limit was stored but
# could not be read back. 512 is far below where any supported Python
# fails to encode or decode, and far above any worker's state. A record's
# limit too (unsendable_field).
MAX_COMPONENT_STATE_DEPTH = 512

# The deepest value core copies into a child verdict it builds. Common's
# to_dict recurses more than once per level, so it gives out at about 480
# levels, before MAX_COMPONENT_STATE_DEPTH does.
MAX_CHILD_VALUE_DEPTH = 256

# query_verdicts' order -> SQL direction [opensrm-6imd]. The SQL keyword
# comes from this fixed map, never from caller input.
_ORDER_SQL = {"asc": "ASC", "desc": "DESC"}

# The principal columns added in 1.8.0 (opensrm-gzbq), for _migrate. Fixed
# names, never caller input, so interpolating them into DDL is safe.
_RECORDED_BY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("cases", "recorded_by"),
    ("cases", "lease_recorded_by"),
    ("cases", "resolution_recorded_by"),
    ("change_freezes", "lifted_recorded_by"),
    ("heartbeats", "recorded_by"),
    ("component_state", "recorded_by"),
    ("suppressions", "recorded_by"),
)

_SCHEMA = """
-- Verdicts (v1.5: string IDs, JSON content)
CREATE TABLE IF NOT EXISTS verdicts (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    service TEXT,
    created_at TEXT NOT NULL,
    pipeline_latency_ms INTEGER,
    chain_depth INTEGER DEFAULT 0,
    parent_ids TEXT,
    content TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_verdicts_service_created ON verdicts(service, created_at);
CREATE INDEX IF NOT EXISTS idx_verdicts_type_created ON verdicts(type, created_at);

-- Assessments (component outputs that aren't decisions)
CREATE TABLE IF NOT EXISTS assessments (
    id TEXT PRIMARY KEY,
    service TEXT NOT NULL,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assessments_service ON assessments(service, created_at);
CREATE INDEX IF NOT EXISTS idx_assessments_kind ON assessments(kind, created_at);

-- Cases (Bench domain model)
-- The *recorded_by columns here and on change_freezes, heartbeats,
-- component_state and suppressions hold the principal core authenticated for
-- the write (opensrm-gzbq, schema 1.8.0): rows with no content body to stamp.
-- NULL: written before 1.8.0, or by a Store caller that named none.
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    priority TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    underlying_verdict TEXT NOT NULL,
    service TEXT,
    briefing TEXT,
    lease_holder TEXT,
    lease_expires_at TEXT,
    resolution_id TEXT,
    recorded_by TEXT,
    lease_recorded_by TEXT,
    resolution_recorded_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_cases_state ON cases(state);
CREATE INDEX IF NOT EXISTS idx_cases_priority ON cases(priority, created_at);
CREATE INDEX IF NOT EXISTS idx_cases_service ON cases(service);

-- ChangeFreeze documents (RBAC §7)
CREATE TABLE IF NOT EXISTS change_freezes (
    name TEXT PRIMARY KEY,
    declared_by TEXT NOT NULL,
    declared_at TEXT NOT NULL,
    active_from TEXT NOT NULL,
    active_until TEXT NOT NULL,
    lifted_at TEXT,
    lifted_by TEXT,
    content TEXT NOT NULL,
    lifted_recorded_by TEXT
);

-- Heartbeats (component liveness)
CREATE TABLE IF NOT EXISTS heartbeats (
    component TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    state TEXT,
    recorded_by TEXT,
    PRIMARY KEY (component, instance_id)
);

-- Component state (persistent across restarts). `state` is the whole body
-- a component PUT, as JSON. The three columns before `state` are what core
-- stored up to 4.0.x: read for rows not written since, never written now.
-- `recorded_by` (who PUT it) is kept out of `state`, since the body is handed
-- back to the component as sent.
CREATE TABLE IF NOT EXISTS component_state (
    component TEXT PRIMARY KEY,
    last_cursor TEXT,
    hysteresis_state TEXT,
    dedup_cache TEXT,
    state TEXT,
    recorded_by TEXT
);

-- Suppression audit trail (CRUD deferred to P2-B.1; table created for forward compat)
CREATE TABLE IF NOT EXISTS suppressions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suppressed_at TEXT NOT NULL,
    component TEXT NOT NULL,
    suppressed_verdict_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    related_verdict_id TEXT,
    recorded_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_suppressions_component ON suppressions(component, suppressed_at);

-- Rekor anchor log (empty in v1.5, forward-compatible for v2)
CREATE TABLE IF NOT EXISTS rekor_anchors (
    anchor_date TEXT PRIMARY KEY,
    merkle_root TEXT NOT NULL,
    rekor_log_index INTEGER,
    rekor_uuid TEXT,
    anchored_at TEXT NOT NULL
);

-- Lineage index (pre-computed transitive closure of parent_ids, the
-- verdict-to-verdict chain only; typed relations live in `relations`)
CREATE TABLE IF NOT EXISTS lineage (
    descendant_id TEXT NOT NULL,
    ancestor_id TEXT NOT NULL,
    hop_distance INTEGER NOT NULL,
    PRIMARY KEY (descendant_id, ancestor_id)
);

CREATE INDEX IF NOT EXISTS idx_lineage_ancestor ON lineage(ancestor_id);

-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


# How long Store waits for the WAL switch when other connections hold the
# database, and how often it tries [opensrm-gbuc].
WAL_SWITCH_DEADLINE_SECONDS = 5.0
WAL_SWITCH_RETRY_SECONDS = 0.02


def _switch_to_wal(conn: sqlite3.Connection) -> None:
    """Put the database in WAL mode, retrying while it is locked.

    Switching a database that is not yet in WAL mode needs an exclusive lock.
    When several connections open it at once, SQLite can answer "database is
    locked" at once, without calling the busy handler, because waiting could
    deadlock; busy_timeout does not cover it [opensrm-gbuc: 8 threads opening
    a DELETE-mode database failed about 1 run in 6, with or without the
    timeout set first]. A database already in WAL mode (any deployed core's;
    the mode persists in the file) makes this a no-op. Any other error, or
    the lock outlasting the deadline, is raised.
    """
    deadline = time.monotonic() + WAL_SWITCH_DEADLINE_SECONDS
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as error:
            if "locked" not in str(error) or time.monotonic() >= deadline:
                raise
        time.sleep(WAL_SWITCH_RETRY_SECONDS)


class Store(VerdictStore):
    """Unified SQLite store for the core process.

    WAL mode, BEGIN IMMEDIATE for writes, connection pool via thread-local storage.

    Formally implements the VerdictStore ABC (opensrm-jmy.18 B0). The
    ``accuracy`` and ``expire`` methods raise NotImplementedError: Store's
    content-blob schema lacks the denormalised columns SQLiteVerdictStore
    requires. Schema unification is tracked in opensrm-jmy.20.
    """

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._local = threading.local()
        self._event_listeners: list[Callable[[], None]] = []
        self._seq_lock = threading.Lock()
        # The newest seq listeners have heard of. _init_schema's migrating
        # write_transaction moves it to the feed's end, so a reopened store
        # does not announce rows written before it opened.
        self._notified_seq = 0
        self._init_schema()

    def add_event_listener(self, listener: Callable[[], None]) -> None:
        """Call ``listener`` after each commit that appended to the change
        feed, on the committing thread; GET /events uses it to wake its
        long-polls [opensrm-8fn6]. A listener that raises is logged, never
        undoes the write."""
        self._event_listeners.append(listener)

    def _get_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, isolation_level=None)
            conn.execute("PRAGMA busy_timeout=5000")
            _switch_to_wal(conn)
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        conn = self._get_conn()
        conn.executescript(_SCHEMA)
        self._migrate()
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
            ("schema_version", SCHEMA_VERSION),
        )

    def _migrate(self) -> None:
        """Bring a database created by an earlier release up to _SCHEMA.
        `CREATE TABLE IF NOT EXISTS` leaves an existing table as it is, so a
        column added since has to be added here."""
        # 1.5.0 -> 1.5.1 (opensrm-youu): component_state.state. Checked
        # inside the write transaction, so two processes opening one
        # database do not both add it.
        with self.write_transaction() as conn:
            # The version the store was last opened at: _init_schema writes
            # this release's only after _migrate returns. A store an older
            # release last opened records that release's version, even one
            # rolled back from a newer schema.
            stored = self._stored_schema_version(conn)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(component_state)")}
            if "state" not in columns:
                conn.execute("ALTER TABLE component_state ADD COLUMN state TEXT")
            # 1.5.1 -> 1.6.0 (opensrm-gz58): the relations index. Created and
            # backfilled in one transaction, so it exists only once full.
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'relations'"
            ).fetchone()
            if exists is None:
                for statement in _RELATIONS_DDL.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                self._backfill_relations(conn)
            # 1.6.0 -> 1.7.0 (opensrm-l6qh.2): the changes table. New, so
            # nothing to backfill; IF NOT EXISTS makes a re-open a no-op.
            for statement in _CHANGES_DDL.split(";"):
                if statement.strip():
                    conn.execute(statement)
            # 1.7.0 -> 1.8.0 (opensrm-gzbq): who wrote rows with no body.
            # Nullable, nothing to backfill: core did not know before 5.0.0,
            # and from 5.0.0 only its core_write log line did.
            for table, column in _RECORDED_BY_COLUMNS:
                columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
            # 1.8.0 -> 1.9.0 (opensrm-urxy): the time columns hold _time_key's
            # UTC text. Once, from a store written before 1.9.0; a re-key is
            # idempotent anyway. Content is not touched.
            if _predates_time_keys(stored):
                self._rekey_time_columns(conn)
            # 1.9.0 -> 1.10.0 (opensrm-8fn6): the change feed. Created and
            # backfilled in one transaction, so a cursor from 0 reads the
            # history in order before any new write. After the 1.9.0 re-key
            # above: the backfill orders by, and copies, the keyed created_at.
            # A store that has the feed but an older version was rolled back
            # and written to without it: its records with no feed row are
            # appended now [opensrm-s11x].
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'events'"
            ).fetchone()
            if exists is None:
                for statement in _EVENTS_DDL.split(";"):
                    if statement.strip():
                        conn.execute(statement)
            if exists is None or _predates_feed(stored):
                self._backfill_events(conn)
            # 1.9.0 -> 1.10.0 (opensrm-s85o): named leases, new; and a case
            # lease's expiry as _time_key's UTC text, compared as such, where
            # it was stored as sent: an offset other than +00:00 compared by
            # its local text and granted a lease twice.
            for statement in _LEASES_DDL.split(";"):
                if statement.strip():
                    conn.execute(statement)
            # 1.10.0 -> 1.11.0 (opensrm-5gpu): the non-canonical count, new.
            for statement in _NONCANONICAL_DDL.split(";"):
                if statement.strip():
                    conn.execute(statement)
            if _predates_feed(stored):
                self._rekey_case_lease_expiry(conn)

    @staticmethod
    def _stored_schema_version(conn: sqlite3.Connection) -> str | None:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        return None if row is None else row["value"]

    @staticmethod
    def _rekey_time_columns(conn: sqlite3.Connection) -> None:
        """Rewrite each time column in _time_key's form, row by row."""
        for table, column in _TIME_KEY_COLUMNS:
            # Aliased: in a table with an INTEGER PRIMARY KEY, a selected
            # rowid is named after that column.
            rows = conn.execute(f"SELECT rowid AS rk, {column} AS t FROM {table}").fetchall()
            for row in rows:
                keyed = _time_key(row["t"])
                if keyed != row["t"]:
                    conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
                        (keyed, row["rk"]),
                    )

    @staticmethod
    def _rekey_case_lease_expiry(conn: sqlite3.Connection) -> None:
        """A case lease's expiry as _time_key's UTC text (1.10.0,
        opensrm-s85o), where a store from before it kept it as sent."""
        rows = conn.execute(
            "SELECT id, lease_expires_at AS t FROM cases WHERE lease_expires_at IS NOT NULL"
        ).fetchall()
        for row in rows:
            keyed = _time_key(row["t"])
            if keyed != row["t"]:
                conn.execute(
                    "UPDATE cases SET lease_expires_at = ? WHERE id = ?", (keyed, row["id"]))

    @staticmethod
    def _backfill_events(conn: sqlite3.Connection) -> None:
        """One ``created`` row per verdict, assessment and case that has no
        feed row yet, in created_at order (ties: verdicts, assessments,
        cases, then rowid): every record of a store from before 1.10.0, and
        those a rolled-back older release wrote [opensrm-s11x], appended
        after the rows the feed holds. Lifecycle changes are not replayed: a
        consumer reads a case's current state when it fetches it."""
        rows = conn.execute(
            "SELECT kind, record_id, at FROM ("
            " SELECT 'verdict' AS kind, id AS record_id, created_at AS at, 0 AS k, rowid AS r"
            " FROM verdicts"
            " UNION ALL SELECT 'assessment', id, created_at, 1, rowid FROM assessments"
            " UNION ALL SELECT 'case', id, created_at, 2, rowid FROM cases"
            ") ORDER BY at, k, r"
        ).fetchall()
        # One scan of the feed, not a lookup per record: events has no
        # (kind, record_id) index, and a rolled-back store may hold both.
        fed = {(e["kind"], e["record_id"])
               for e in conn.execute("SELECT kind, record_id FROM events")}
        rows = [row for row in rows if (row["kind"], row["record_id"]) not in fed]
        conn.executemany(
            "INSERT INTO events (kind, record_id, op, at) VALUES (?, ?, ?, ?)",
            [(row["kind"], row["record_id"], EVENT_CREATED, row["at"]) for row in rows],
        )

    @staticmethod
    def _backfill_relations(conn: sqlite3.Connection) -> None:
        """Index the relations that verdicts stored before 1.6.0 carry.

        Lenient where put_verdict is strict: a released core stored any
        `relations` value it was sent, and refusing to start over one bad
        row would take the store down. An entry Relation refuses is skipped
        and counted in one warning; the verdict's content is untouched.
        """
        rows = conn.execute(
            "SELECT id, content FROM verdicts "
            "WHERE json_extract(content, '$.relations') IS NOT NULL"
        ).fetchall()
        skipped: list[str] = []
        for row in rows:
            raw = json.loads(row["content"]).get("relations")
            if not isinstance(raw, list):
                skipped.append(row["id"])
                continue
            for entry in raw:
                try:
                    relation = _relation_from_entry(entry)
                except ValueError:
                    skipped.append(row["id"])
                    continue
                _insert_relation(conn, row["id"], relation)
        if skipped:
            _log.warning(
                "core_relations_backfill_skipped",
                entries=len(skipped),
                verdict_ids=sorted(set(skipped)),
            )

    @contextmanager
    def write_transaction(self):
        """Context manager for write transactions using BEGIN IMMEDIATE."""
        conn = self._get_conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            # Read after the caller's statements, never before: the first
            # statement inside the lock is the caller's own (record_override's
            # read, pinned by test_override_child). The lock is held, so no
            # other writer moves the feed between this read and COMMIT.
            seq = self._last_seq(conn)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        with self._seq_lock:
            changed = seq > self._notified_seq
            if changed:
                self._notified_seq = seq
        if changed:
            self._notify_event_listeners()

    @staticmethod
    def _last_seq(conn: sqlite3.Connection) -> int:
        """The newest seq ever assigned, 0 before the first.

        sqlite_sequence exists once any AUTOINCREMENT table does; core's
        suppressions table has always been one, so every store core wrote
        has it. The guard is for a database that has none, read before the
        events table exists (the migrating transaction's own commit). Any
        other error ("database is locked", an I/O error) is raised: a
        follower reads 0 as a store that was replaced [opensrm-ja4ai]."""
        try:
            row = conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'events'").fetchone()
        except sqlite3.OperationalError as error:
            if "no such table" not in str(error):
                raise
            return 0
        return 0 if row is None else row[0]

    def _notify_event_listeners(self) -> None:
        for listener in self._event_listeners:
            try:
                listener()
            except Exception as exc:  # a waker must never fail a committed write
                _log.warning("core_event_listener_failed", error=str(exc))

    # -- VerdictStore ABC implementation (opensrm-jmy.18 B0) --
    # These methods satisfy the VerdictStore interface nthlayer-common
    # callers take. Core's own /override no longer goes through it
    # (opensrm-9pz6: record_override, below).
    # They delegate to or wrap the existing dict-based verdict methods.

    def put(self, verdict: Verdict) -> None:
        """Implement VerdictStore.put: serialise Verdict and delegate to put_verdict."""
        self.put_verdict(to_dict(verdict))

    def get(self, verdict_id: str) -> Verdict | None:
        """Implement VerdictStore.get: the STORED verdict, deserialised.

        Raw, not derived [opensrm-5lo1, opensrm-9pz6]: it answers "what was
        written under this id", which is what a VerdictStore caller holding
        a ``Verdict`` round-trips (put then get returns what was put). The
        outcome in effect is a read-time view over the verdict's children;
        callers that want it use get_verdict. Nothing in core's write paths
        reads it any longer: /override decides on the derived read inside
        record_override's transaction.
        """
        d = self._get_stored_verdict(verdict_id)
        if d is None:
            return None
        return from_dict(d)

    def query(self, criteria: VerdictFilter) -> list[Verdict]:
        """Implement VerdictStore.query: map VerdictFilter to query_verdicts kwargs.

        Field mapping:
        - ``subject_service`` → ``service`` (Store's denormalised top-level column)
        - ``subject_type`` → ``verdict_type`` (the ``type`` column)
        - ``from_time`` / ``to_time`` → ``created_after`` / ``created_before``
        - ``limit`` → ``limit``

        Unmapped VerdictFilter fields (producer_system, subject_agent, status, tags)
        are not filterable at the SQL layer against Store's content-blob schema;
        they are applied as a Python post-filter pass.
        """
        created_after: str | None = None
        created_before: str | None = None
        if criteria.from_time is not None:
            created_after = criteria.from_time.isoformat()
        if criteria.to_time is not None:
            created_before = criteria.to_time.isoformat()

        rows = self.query_verdicts(
            # subject_service is the denormalised service column in Store's schema
            service=criteria.subject_service,
            verdict_type=criteria.subject_type,
            created_after=created_after,
            created_before=created_before,
            limit=criteria.limit,
        )
        verdicts = [from_dict(r) for r in rows]

        # Python post-filter for fields not expressible as Store SQL predicates.
        if criteria.producer_system:
            verdicts = [v for v in verdicts if v.producer.system == criteria.producer_system]
        if criteria.subject_agent:
            verdicts = [v for v in verdicts if v.subject.agent == criteria.subject_agent]
        if criteria.status:
            verdicts = [v for v in verdicts if v.outcome.status == criteria.status]
        if criteria.tags:
            # Any-tag match: a verdict matches if ANY filter tag intersects its tags
            # (mirrors SQLiteVerdictStore semantics). Use set intersection, not subset.
            verdicts = [
                v for v in verdicts
                if v.judgment.tags and set(criteria.tags) & set(v.judgment.tags)
            ]

        return verdicts

    def update_outcome(
        self,
        verdict_id: str,
        outcome: Outcome,
        *,
        expected_status: str | None = None,
    ) -> Verdict:
        """Not implemented: core never changes a stored verdict [opensrm-9pz6].

        An outcome is a child verdict (/outcome), and so is an override
        (/override, record_override). The method exists only because the
        VerdictStore ABC declares it abstract.
        """
        raise NotImplementedError(
            "Store does not update outcomes in place: an outcome or override "
            "is recorded as a child verdict (opensrm-9pz6)."
        )

    def accuracy(self, criteria: AccuracyFilter) -> AccuracyReport:
        """Not implemented: Store's content-blob schema lacks the required columns.

        Use SQLiteVerdictStore for verdict accuracy reporting.
        Schema unification is tracked in opensrm-jmy.20.
        """
        raise NotImplementedError(
            "Store does not implement accuracy queries. "
            "Use SQLiteVerdictStore for verdict accuracy reporting. "
            "Schema unification is tracked in opensrm-jmy.20."
        )

    def by_lineage(self, verdict_id: str, direction: str = "both") -> list[Verdict]:
        """Implement VerdictStore.by_lineage: wrap ancestors_of / descendants_of."""
        if direction == "up":
            rows = self.ancestors_of(verdict_id)
        elif direction == "down":
            rows = self.descendants_of(verdict_id)
        elif direction == "both":
            rows = [*self.ancestors_of(verdict_id), *self.descendants_of(verdict_id)]
        else:
            raise ValueError(f"unknown direction {direction!r}")
        return [from_dict(r) for r in rows]

    def expire(self) -> int:
        """Not implemented: Store has run_retention with a different semantic.

        Use SQLiteVerdictStore for VerdictStore.expire semantics,
        or Store.run_retention for the core retention model.
        Schema unification is tracked in opensrm-jmy.20.
        """
        raise NotImplementedError(
            "Store does not implement TTL expiration. "
            "Use SQLiteVerdictStore for VerdictStore.expire semantics, "
            "or Store.run_retention for the core retention model. "
            "Schema unification is tracked in opensrm-jmy.20."
        )

    # -- Verdict operations --

    def put_verdict(self, verdict: dict[str, Any]) -> str:
        """Write a verdict and index its lineage and relations. Returns its ID.

        Raises ValueError, before writing anything, when ``relations`` is
        present but not a list of ``{kind, id, target_kind}`` entries that
        common's Relation accepts: a relation that cannot be indexed would
        silently fail to keep its target alive under retention.
        """
        relations = parse_relations(verdict.get("relations"))
        with self.write_transaction() as conn:
            self._insert_verdict(conn, verdict, relations)
        return verdict["id"]

    def _insert_verdict(
        self, conn: sqlite3.Connection, verdict: dict[str, Any], relations: list[Relation]
    ) -> None:
        """Insert one verdict row and index its lineage and relations, inside
        the caller's write transaction. sqlite3.IntegrityError on a duplicate
        id, with nothing of this verdict written."""
        vid = verdict["id"]
        parent_ids = verdict.get("parent_ids") or []  # null on a root
        conn.execute(
            """INSERT INTO verdicts (id, type, service, created_at,
               pipeline_latency_ms, chain_depth, parent_ids, content)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                vid,
                verdict["type"],
                verdict.get("service"),
                _time_key(verdict["created_at"]),
                verdict.get("pipeline_latency_ms"),
                verdict.get("chain_depth", 0),
                json.dumps(parent_ids),
                json.dumps(verdict),
            ),
        )
        self._populate_lineage(conn, vid, parent_ids)
        for relation in relations:
            _insert_relation(conn, vid, relation)
        _record_event(conn, EVENT_KIND_VERDICT, vid, EVENT_CREATED)

    def _populate_lineage(
        self, conn: sqlite3.Connection, descendant_id: str, parent_ids: list[str]
    ) -> None:
        """Incrementally extend the transitive closure of the lineage graph.

        For each parent, insert a direct relationship (hop=1), then copy
        that parent's ancestor rows with hop+1. Uses ON CONFLICT to keep
        the minimum hop distance when the same ancestor is reachable via
        multiple paths (diamond lineage).
        """
        for parent_id in parent_ids:
            # Direct parent relationship
            conn.execute(
                """INSERT INTO lineage (descendant_id, ancestor_id, hop_distance)
                   VALUES (?, ?, 1)
                   ON CONFLICT(descendant_id, ancestor_id)
                   DO UPDATE SET hop_distance = MIN(hop_distance, 1)""",
                (descendant_id, parent_id),
            )
            # Transitive ancestors: copy all ancestors of parent with hop+1
            conn.execute(
                """INSERT INTO lineage (descendant_id, ancestor_id, hop_distance)
                   SELECT ?, ancestor_id, hop_distance + 1
                   FROM lineage WHERE descendant_id = ?
                   ON CONFLICT(descendant_id, ancestor_id)
                   DO UPDATE SET hop_distance = MIN(lineage.hop_distance, excluded.hop_distance)""",
                (descendant_id, parent_id),
            )

    def _get_stored_verdict(self, verdict_id: str) -> dict[str, Any] | None:
        """The verdict exactly as stored, with nothing derived."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT content FROM verdicts WHERE id = ?", (verdict_id,)
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["content"])

    def get_verdict(self, verdict_id: str) -> dict[str, Any] | None:
        """The verdict with its derived outcome state; see _with_derived."""
        verdict = self._get_stored_verdict(verdict_id)
        if verdict is None:
            return None
        return self._with_derived([verdict])[0]

    def query_verdicts(
        self,
        *,
        service: str | None = None,
        verdict_type: str | None = None,
        created_after: str | None = None,
        created_before: str | None = None,
        limit: int = 100,
        order: str = "desc",
    ) -> list[dict[str, Any]]:
        """Verdicts matching the filters, ``order`` by created_at then id.

        ``order`` is ``"asc"`` (oldest first) or ``"desc"`` (newest first,
        the default) [opensrm-6imd]; anything else raises ValueError. The id
        tiebreak makes a page boundary deterministic when timestamps collide.
        """
        direction = _ORDER_SQL.get(order) if isinstance(order, str) else None
        if direction is None:
            raise ValueError(f"order must be one of {sorted(_ORDER_SQL)}, got {order!r}")
        clauses: list[str] = []
        params: list[Any] = []

        if service is not None:
            clauses.append("service = ?")
            params.append(service)
        if verdict_type is not None:
            clauses.append("type = ?")
            params.append(verdict_type)
        if created_after is not None:
            clauses.append("created_at >= ?")
            params.append(self._normalise_timestamp(created_after))
        if created_before is not None:
            clauses.append("created_at <= ?")
            params.append(self._normalise_timestamp(created_before))

        where = " AND ".join(clauses) if clauses else "1=1"
        return self._sendable_page(
            EVENT_KIND_VERDICT,
            f"SELECT id, content FROM verdicts WHERE {where} "
            f"ORDER BY created_at {direction}, id {direction}",
            params, limit,
        )

    def ancestors_of(self, verdict_id: str, max_hops: int | None = None) -> list[dict[str, Any]]:
        conn = self._get_conn()
        if max_hops is not None:
            rows = conn.execute(
                """SELECT v.id, v.content FROM lineage l
                   JOIN verdicts v ON v.id = l.ancestor_id
                   WHERE l.descendant_id = ? AND l.hop_distance <= ?
                   ORDER BY l.hop_distance""",
                (verdict_id, max_hops),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT v.id, v.content FROM lineage l
                   JOIN verdicts v ON v.id = l.ancestor_id
                   WHERE l.descendant_id = ?
                   ORDER BY l.hop_distance""",
                (verdict_id,),
            ).fetchall()
        return self._sendable_verdicts(rows)

    def descendants_of(self, verdict_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT v.id, v.content FROM lineage l
               JOIN verdicts v ON v.id = l.descendant_id
               WHERE l.ancestor_id = ?
               ORDER BY l.hop_distance""",
            (verdict_id,),
        ).fetchall()
        return self._sendable_verdicts(rows)

    def referrers_of(
        self, verdict_id: str, kinds: Collection[str] | None = None
    ) -> list[dict[str, Any]]:
        """The verdicts naming ``verdict_id`` by a typed relation, optionally
        only of ``kinds``, oldest first [opensrm-62qy].

        ``parent_ids`` is not read: see descendants_of. A relation to an
        assessment of the same id is not one to the verdict.
        """
        relation_where = "target_id = ? AND target_kind = 'verdict'"
        params: list[Any] = [verdict_id]
        if kinds is not None:
            ordered = sorted(kinds)
            relation_where += f" AND kind IN ({', '.join('?' * len(ordered))})"
            params.extend(ordered)
        rows = self._get_conn().execute(
            f"""SELECT id, content FROM verdicts
                WHERE id IN (SELECT source_id FROM relations WHERE {relation_where})
                ORDER BY created_at, id""",
            params,
        ).fetchall()
        return self._sendable_verdicts(rows)

    # -- Lists leave out what no response can carry [opensrm-68mwp] --

    def _sendable_page(
        self, kind: str, sql: str, params: list[Any], limit: int,
    ) -> list[dict[str, Any]]:
        """The first ``limit`` sendable records of ``sql``, which has no LIMIT.

        A record that cannot be sent is left out and the page filled from
        what follows it, by reading again from the start with twice the LIMIT:
        readers take a page shorter than ``limit`` as the last one (learn and
        Bench page GET /verdicts that way). A negative ``limit`` is SQLite's:
        no limit.
        """
        fetch = limit
        while True:
            rows = self._get_conn().execute(f"{sql} LIMIT ?", (*params, fetch)).fetchall()
            found, unsendable = self._sendable(rows, derive=kind == EVENT_KIND_VERDICT)
            if len(found) >= limit or len(rows) < fetch:
                _warn_unsendable(kind, unsendable)
                return [record for _, record in (found if limit < 0 else found[:limit])]
            fetch *= 2

    def _sendable_verdicts(
        self, rows: list[sqlite3.Row], *, derive: bool = True,
    ) -> list[dict[str, Any]]:
        found, unsendable = self._sendable(rows, derive=derive)
        _warn_unsendable(EVENT_KIND_VERDICT, unsendable)
        return [record for _, record in found]

    def _sendable(
        self, rows: list[sqlite3.Row], *, derive: bool,
    ) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
        """The records of ``rows`` (``id``, ``content``), each beside its row's
        id, and the ids of those that no JSON response could carry. A core
        before the intake check stored such records.

        With ``derive`` they are verdicts, judged as reads return them: with
        the outcome in effect, not the stored one it replaces.
        """
        unsendable: list[str] = []
        loaded: list[tuple[sqlite3.Row, dict[str, Any]]] = []
        for row in rows:
            try:
                loaded.append((row, json.loads(row["content"])))
            except RecursionError:
                unsendable.append(row["id"])
        unreadable_outcome: set[str] = set()
        if derive:
            self._with_derived([record for _, record in loaded], unreadable_outcome)
        found: list[tuple[str, dict[str, Any]]] = []
        for row, record in loaded:
            # The row's text is not all of a verdict whose outcome came from a
            # child, so _suspect cannot clear that one.
            overlaid = derive and record["derived"]["outcome_in_effect_id"] is not None
            check = overlaid or _suspect(row["content"])
            if row["id"] in unreadable_outcome or (check and unsendable_field(record)):
                unsendable.append(row["id"])
            else:
                found.append((row["id"], record))
        return found, unsendable

    # -- Derived outcome state [opensrm-5lo1] --

    def _with_derived(
        self, verdicts: list[dict[str, Any]], unreadable_outcome: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Overlay each verdict's outcome in effect and add its ``derived`` block.

        verdict-wire-shape.md decision 2: an outcome is a child, never a
        mutation, and core derives two values from a decision's children
        on every read, so no reader joins:

        - ``reversed``: at least one ``reverses`` relation names the verdict
          (A1 §4.6 C2: further reversals do not count it again), or the
          verdict was overridden in place by a core before opensrm-9pz6:
          its stored ``outcome.status`` is ``overridden`` and it is itself
          no child, i.e. names nothing by ``outcome_of`` or ``reverses``
          (an override child stores that status about its target, not
          about itself). No migration: the stored row is the record.
        - the outcome in effect: of the verdict's outcome children, the one
          with the latest timestamp, equal timestamps going to the one the
          store received last (C3), i.e. the larger ``verdicts`` rowid.

        An outcome child is a verdict naming this one by an ``outcome_of``
        relation, or a legacy ``outcome_resolution`` child written by a core
        before 5lo1, which names it only in ``parent_ids`` (lineage hop 1).
        When any child exists, the returned ``outcome`` is the one in effect;
        otherwise the stored outcome stands, including one a pre-9pz6
        /override set in place. Every returned verdict carries
        ``derived = {"reversed", "outcome_in_effect_id"}``.

        One batch of queries for the whole list, never one per verdict. The
        stored rows are only read: each verdict, and each child content row
        (one per target it resolves), is a fresh ``json.loads``, so no two
        returned dicts share an outcome object.

        With ``unreadable_outcome``, a verdict with an outcome child nested too
        deep to read has its id added there, for the caller to leave out: its
        outcome in effect cannot be told. Without, that raises RecursionError.
        """
        ids = sorted({v["id"] for v in verdicts if isinstance(v.get("id"), str)})
        reversed_ids: set[str] = set()
        candidates: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}
        if ids:
            conn = self._get_conn()
            id_list = json.dumps(ids)
            reversed_ids = {
                row["target_id"]
                for row in conn.execute(
                    "SELECT DISTINCT target_id FROM relations "
                    "WHERE kind = 'reverses' "
                    "AND target_id IN (SELECT value FROM json_each(?))",
                    (id_list,),
                )
            }
            reversed_ids |= _overridden_in_place(conn, verdicts)
            rows = conn.execute(
                """SELECT r.target_id AS target_id, v.id AS child_id,
                          v.rowid AS received, v.content AS content
                   FROM relations r JOIN verdicts v ON v.id = r.source_id
                   WHERE r.kind = 'outcome_of'
                     AND r.target_id IN (SELECT value FROM json_each(?))
                   UNION
                   SELECT l.ancestor_id, v.id, v.rowid, v.content
                   FROM lineage l JOIN verdicts v ON v.id = l.descendant_id
                   WHERE l.hop_distance = 1 AND v.type = 'outcome_resolution'
                     AND l.ancestor_id IN (SELECT value FROM json_each(?))
                     -- Legacy means no outcome_of row: a child that names its
                     -- decision by relation resolves that decision only.
                     AND NOT EXISTS (
                         SELECT 1 FROM relations r2
                         WHERE r2.source_id = v.id AND r2.kind = 'outcome_of'
                     )""",
                (id_list, id_list),
            ).fetchall()
            for row in rows:
                try:
                    child = json.loads(row["content"])
                except RecursionError:
                    if unreadable_outcome is None:
                        raise
                    unreadable_outcome.add(row["target_id"])
                    continue
                # Keyed by child id. NOT EXISTS keeps the two branches
                # disjoint today; the key keeps a child counted once anyway.
                candidates.setdefault(row["target_id"], {})[row["child_id"]] = (
                    row["received"],
                    child,
                )

        for verdict in verdicts:
            vid = verdict.get("id")
            children = candidates.get(vid, {}) if isinstance(vid, str) else {}
            in_effect_id: str | None = None
            if children:
                in_effect_id = max(
                    children,
                    key=lambda cid: _receipt_key(children[cid][1], children[cid][0]),
                )
                verdict["outcome"] = _child_outcome(children[in_effect_id][1])
            verdict["derived"] = {
                "reversed": vid in reversed_ids,
                "outcome_in_effect_id": in_effect_id,
            }
        return verdicts

    def relations_to(
        self, target_id: str, kinds: frozenset[str] | set[str] | None = None
    ) -> list[dict[str, str]]:
        """Relations naming ``target_id``, optionally only of ``kinds``.

        Rows of the index, not verdicts: ``source_id`` is the verdict that
        holds the relation. Not joined to ``verdicts``, so nothing is dropped
        whatever the target is. Ordered by source_id then kind.
        """
        conn = self._get_conn()
        sql = (
            "SELECT source_id, kind, target_id, target_kind FROM relations "
            "WHERE target_id = ?"
        )
        params: list[Any] = [target_id]
        if kinds is not None:
            ordered = sorted(kinds)
            sql += f" AND kind IN ({', '.join('?' * len(ordered))})"
            params.extend(ordered)
        sql += " ORDER BY source_id, kind"
        return [dict(row) for row in conn.execute(sql, params).fetchall()]

    # -- Overrides [opensrm-9pz6] --

    def record_override(
        self,
        verdict_id: str,
        override: Override,
        build_child: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> str:
        """Record an override of ``verdict_id`` as a child, or say why not.

        One BEGIN IMMEDIATE transaction holds the write lock from the first
        read to the insert, so the check and the write cannot interleave with
        another writer's: of two different overrides of one verdict, the
        second to take the lock sees the first's ``reverses`` child and gets
        OVERRIDE_CONFLICT. The stored verdict is never changed.

        In order:

        - OVERRIDE_NOT_FOUND: no verdict has the id.
        - The verdict is already overridden (what reads derive as
          ``reversed``: a ``reverses`` relation names it, or a pre-9pz6
          /override set its outcome in place): OVERRIDE_REPLAYED when
          ``override`` equals the Override one of those records carries
          (dataclass equality, as common's apply_override_to_verdict
          compares, so the timestamp counts), else OVERRIDE_CONFLICT.
          Nothing is written either way.
        - OVERRIDE_NOT_OPEN: the outcome in effect (the derived read; a
          verdict with no ``outcome`` reads pending, as common's from_dict
          does) is not in common's ``OPEN_FOR_OVERRIDE``.
        - Otherwise ``build_child`` is called with the derived read of the
          verdict and its result is inserted: OVERRIDE_RECORDED. A child id
          that already exists is OVERRIDE_CONFLICT, nothing written.
        """
        with self.write_transaction() as conn:
            stored = self._get_stored_verdict(verdict_id)
            if stored is None:
                return OVERRIDE_NOT_FOUND
            recorded = self._recorded_overrides(conn, verdict_id, stored)
            if recorded is not None:
                return OVERRIDE_REPLAYED if override in recorded else OVERRIDE_CONFLICT
            current = self._with_derived([stored])[0]
            if _outcome_status(current) not in OPEN_FOR_OVERRIDE:
                return OVERRIDE_NOT_OPEN
            child = build_child(current)
            relations = parse_relations(child.get("relations"))
            try:
                self._insert_verdict(conn, child, relations)
            except sqlite3.IntegrityError:
                return OVERRIDE_CONFLICT
        return OVERRIDE_RECORDED

    def record_outcome(
        self,
        verdict_id: str,
        child_id: str,
        build_child: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> str:
        """Record an outcome of ``verdict_id`` as a child, or say why not
        [opensrm-c4f3].

        One BEGIN IMMEDIATE transaction from the first read to the insert, as
        record_override holds, so an override cannot land between the check
        and the write. In order:

        - OUTCOME_NOT_FOUND: no verdict has the id.
        - OUTCOME_DUPLICATE: a verdict already has ``child_id`` (a repeated
          POST; before this check existed it was the only refusal, and its
          409 is what learn and respond read as "already written").
        - OUTCOME_NOT_OPEN: the outcome in effect (read through its
          outcome children; a verdict with no ``outcome`` reads pending, as
          common's from_dict does) is not in OPEN_FOR_OUTCOME, so an
          outcome cannot replace an override or another outcome as the one
          in effect.
        - Otherwise ``build_child`` is called with the derived read of the
          verdict and its result inserted: OUTCOME_RECORDED.
        """
        with self.write_transaction() as conn:
            stored = self._get_stored_verdict(verdict_id)
            if stored is None:
                return OUTCOME_NOT_FOUND
            taken = conn.execute(
                "SELECT 1 FROM verdicts WHERE id = ?", (child_id,)).fetchone()
            if taken is not None:
                return OUTCOME_DUPLICATE
            current = self._with_derived([stored])[0]
            if _outcome_status(current) not in OPEN_FOR_OUTCOME:
                return OUTCOME_NOT_OPEN
            child = build_child(current)
            if child.get("id") != child_id:
                raise ValueError(f"built child id {child.get('id')!r} is not {child_id!r}")
            relations = parse_relations(child.get("relations"))
            try:
                self._insert_verdict(conn, child, relations)
            except sqlite3.IntegrityError:
                return OUTCOME_DUPLICATE
        return OUTCOME_RECORDED

    def _recorded_overrides(
        self, conn: sqlite3.Connection, verdict_id: str, stored: dict[str, Any]
    ) -> list[Override | None] | None:
        """The overrides already on record for a verdict, or None if it has
        none, by the rule _with_derived reads ``reversed`` with.

        One entry per ``reverses`` child (its ``outcome.override``; None when
        it carries none or its source row is gone) and one for an in-place
        override (the stored ``outcome.override``). Reads ``stored`` before
        any overlay.
        """
        rows = conn.execute(
            "SELECT v.content AS content FROM relations r "
            "LEFT JOIN verdicts v ON v.id = r.source_id "
            "WHERE r.kind = 'reverses' AND r.target_id = ? "
            "ORDER BY r.source_id",
            (verdict_id,),
        ).fetchall()
        recorded: list[Override | None] = [
            _override_on(json.loads(row["content"])) if row["content"] is not None else None
            for row in rows
        ]
        if _overridden_in_place(conn, [stored]):
            recorded.append(_override_on(stored))
        return recorded or None

    # -- Assessment operations --

    def put_assessment(self, assessment: dict[str, Any]) -> str:
        with self.write_transaction() as conn:
            self._insert_assessment(conn, assessment)
        return assessment["id"]

    @staticmethod
    def _insert_assessment(conn: sqlite3.Connection, assessment: dict[str, Any]) -> None:
        conn.execute(
            """INSERT INTO assessments (id, service, kind, created_at, content)
               VALUES (?, ?, ?, ?, ?)""",
            (
                assessment["id"],
                assessment["service"],
                assessment["kind"],
                _time_key(assessment["created_at"]),
                json.dumps(assessment),
            ),
        )
        _record_event(conn, EVENT_KIND_ASSESSMENT, assessment["id"], EVENT_CREATED)

    # -- Idempotent puts (opensrm-rmf9) --

    def put_verdict_once(
        self, verdict: dict[str, Any], *, noncanonical: Noncanonical | None = None,
    ) -> str:
        """Write a verdict, or accept a repeat of one already written.

        PUT_CREATED when the id is new; PUT_DUPLICATE when it is stored with
        the same content (core's own stamps aside), writing nothing else;
        raises RecordConflict when it is stored with different content. One
        write transaction from the read to the insert, as put_change.
        Relations are checked as put_verdict checks them, before anything is
        read.

        With *noncanonical*, an accepted POST (created or repeated) is
        counted for its producer and this core release in the same
        transaction, so the count is exactly the POSTs enforcement would
        have refused; a conflict counts nothing [opensrm-5gpu].
        """
        relations = parse_relations(verdict.get("relations"))
        with self.write_transaction() as conn:
            row = conn.execute(
                "SELECT content FROM verdicts WHERE id = ?", (verdict["id"],)).fetchone()
            if row is not None:
                result = _repeat_outcome("verdict", verdict, json.loads(row["content"]))
            else:
                self._insert_verdict(conn, verdict, relations)
                result = PUT_CREATED
            if noncanonical is not None:
                self._count_noncanonical(conn, noncanonical, verdict["id"])
        return result

    @staticmethod
    def _count_noncanonical(
        conn: sqlite3.Connection, noncanonical: Noncanonical, verdict_id: str,
    ) -> None:
        now = _now_key()
        conn.execute(
            """INSERT INTO noncanonical_verdicts
                   (producer, core_version, count, first_seen, last_seen,
                    last_reason, last_verdict_id)
               VALUES (?, ?, 1, ?, ?, ?, ?)
               ON CONFLICT (producer, core_version) DO UPDATE SET
                   count = count + 1,
                   last_seen = excluded.last_seen,
                   last_reason = excluded.last_reason,
                   last_verdict_id = excluded.last_verdict_id""",
            (noncanonical.producer, core_version, now, now, noncanonical.reason, verdict_id),
        )

    def noncanonical_counts(self) -> list[dict[str, Any]]:
        """Every producer and release counted, most recently seen first, ties by
        producer [opensrm-5gpu]."""
        rows = self._get_conn().execute(
            """SELECT producer, core_version, count, first_seen, last_seen,
                      last_reason, last_verdict_id
               FROM noncanonical_verdicts ORDER BY last_seen DESC, producer"""
        ).fetchall()
        return [dict(r) for r in rows]

    def put_assessment_once(self, assessment: dict[str, Any]) -> str:
        """put_verdict_once for an assessment."""
        with self.write_transaction() as conn:
            row = conn.execute(
                "SELECT content FROM assessments WHERE id = ?", (assessment["id"],)).fetchone()
            if row is not None:
                return _repeat_outcome("assessment", assessment, json.loads(row["content"]))
            self._insert_assessment(conn, assessment)
        return PUT_CREATED

    def put_case_once(self, case: dict[str, Any], *, recorded_by: str | None = None) -> str:
        """put_verdict_once for a case, which has no content column: the
        creation fields in _CASE_CREATION_FIELDS are compared, as stored. Its
        lifecycle (state, lease, resolution) is not, so a create retried after
        the case was leased or resolved is still a repeat of the one written.
        """
        with self.write_transaction() as conn:
            row = conn.execute(
                f"SELECT {', '.join(_CASE_CREATION_FIELDS)} FROM cases WHERE id = ?",
                (case["id"],),
            ).fetchone()
            if row is not None:
                if dict(row) == _case_creation(case):
                    return PUT_DUPLICATE
                raise RecordConflict("case", case["id"])
            self._insert_case(conn, case, recorded_by)
        return PUT_CREATED

    def get_assessment(self, assessment_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT content FROM assessments WHERE id = ?", (assessment_id,)
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["content"])

    def query_assessments(
        self,
        *,
        service: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if service is not None:
            clauses.append("service = ?")
            params.append(service)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)

        where = " AND ".join(clauses) if clauses else "1=1"
        return self._sendable_page(
            EVENT_KIND_ASSESSMENT,
            f"SELECT id, content FROM assessments WHERE {where} ORDER BY created_at DESC",
            params, limit,
        )

    # -- Deploy and config changes (opensrm-l6qh.2) --

    def put_change(self, change: dict[str, Any]) -> str:
        """Store a change validated by nthlayer-common's parse_change.

        ``change`` is change_to_dict's record with core's ``received_at``.
        Returns PUT_CREATED, or PUT_DUPLICATE when the id is stored with
        identical content (core's received_at and recorded_by aside, so a
        retry from any caller keeps the first receipt's stamps). The check
        and the insert share one BEGIN IMMEDIATE transaction, so two
        identical posts store one row.

        Raises:
            ChangeConflict: the id is stored with different content.
        """
        cid = change["id"]
        with self.write_transaction() as conn:
            row = conn.execute("SELECT content FROM changes WHERE id = ?", (cid,)).fetchone()
            if row is not None:
                stored = json.loads(row["content"])
                if _comparable(stored, _CHANGE_CORE_STAMPS) == _comparable(
                        change, _CHANGE_CORE_STAMPS):
                    return PUT_DUPLICATE
                raise ChangeConflict(cid)
            conn.execute(
                """INSERT INTO changes (id, service, environment, change_type,
                   occurred_at, received_at, content)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    cid,
                    normalize_service_ref(change["service"]),
                    change["environment"],
                    change["change_type"],
                    utc_key(change["occurred_at"]),
                    change["received_at"],
                    json.dumps(change),
                ),
            )
        return PUT_CREATED

    def query_changes(
        self,
        *,
        services: list[str],
        occurred_after: str,
        occurred_before: str,
        environment: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Changes to any of ``services`` with occurred_at in the inclusive
        range, newest first, ties by id ascending so paging by offset sees
        each row once. Returns the page and whether more rows match past it.

        Services are compared as bare names (normalize_service_ref on both
        sides). Bounds may carry any offset; they are compared as instants.

        Raises:
            ValueError: a bound is not ISO 8601 with a timezone, or
                ``services`` is empty.
        """
        if not services:
            raise ValueError("services must not be empty")
        after = utc_key(occurred_after)
        before = utc_key(occurred_before)
        names = sorted({normalize_service_ref(s) for s in services})
        clauses = [
            f"service IN ({', '.join('?' for _ in names)})",
            "occurred_at >= ?",
            "occurred_at <= ?",
        ]
        params: list[Any] = [*names, after, before]
        if environment is not None:
            clauses.append("environment = ?")
            params.append(environment)
        sql = (
            f"SELECT content FROM changes WHERE {' AND '.join(clauses)} "
            "ORDER BY occurred_at DESC, id ASC LIMIT ? OFFSET ?"
        )
        params += [limit + 1, offset]
        rows = self._get_conn().execute(sql, params).fetchall()
        truncated = len(rows) > limit
        return [json.loads(r["content"]) for r in rows[:limit]], truncated

    # -- Case operations --

    def put_case(self, case: dict[str, Any], *, recorded_by: str | None = None) -> str:
        with self.write_transaction() as conn:
            self._insert_case(conn, case, recorded_by)
        return case["id"]

    @staticmethod
    def _insert_case(
        conn: sqlite3.Connection, case: dict[str, Any], recorded_by: str | None
    ) -> None:
        conn.execute(
            """INSERT INTO cases (id, kind, priority, state, created_at,
               underlying_verdict, service, briefing, recorded_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                case["id"],
                case["kind"],
                case["priority"],
                case.get("state", "pending"),
                _time_key(case["created_at"]),
                case["underlying_verdict"],
                case.get("service"),
                case.get("briefing"),
                recorded_by,
            ),
        )
        _record_event(conn, EVENT_KIND_CASE, case["id"], EVENT_CREATED)

    def acquire_lease(
        self, case_id: str, holder: str, expires_at: str, *, recorded_by: str | None = None,
    ) -> bool:
        """Atomic lease acquisition. Returns True if lease acquired.

        A lease can be acquired if the case is pending (no holder) or if
        the existing lease has expired (lease_expires_at <= now).
        ``recorded_by`` (the principal that took it) is kept beside
        ``lease_holder`` and cleared with it.
        """
        now = _now_key()
        with self.write_transaction() as conn:
            result = conn.execute(
                """UPDATE cases SET lease_holder = ?, lease_expires_at = ?,
                   lease_recorded_by = ?, state = 'leased'
                   WHERE id = ? AND state IN ('pending', 'leased')
                   AND (lease_holder IS NULL OR lease_expires_at <= ?)""",
                (holder, _time_key(expires_at), recorded_by, case_id, now),
            )
            if result.rowcount == 0:
                return False
            _record_event(conn, EVENT_KIND_CASE, case_id, EVENT_UPDATED)
            return True

    def release_lease(self, case_id: str) -> bool:
        """Release a lease. Only releases if case is in 'leased' state. Returns True if released."""
        with self.write_transaction() as conn:
            result = conn.execute(
                "UPDATE cases SET lease_holder = NULL, lease_expires_at = NULL, lease_recorded_by = NULL, "
                "state = 'pending' WHERE id = ? AND state = 'leased'",
                (case_id,),
            )
            if result.rowcount == 0:
                return False
            _record_event(conn, EVENT_KIND_CASE, case_id, EVENT_UPDATED)
            return True

    def resolve_case(
        self, case_id: str, resolution_id: str, *, recorded_by: str | None = None,
    ) -> bool:
        """Resolve a case. Returns True if resolved, False if already resolved or not found."""
        with self.write_transaction() as conn:
            result = conn.execute(
                "UPDATE cases SET state = 'resolved', resolution_id = ?, resolution_recorded_by = ?, "
                "lease_holder = NULL, lease_expires_at = NULL, lease_recorded_by = NULL "
                "WHERE id = ? AND state != 'resolved'",
                (resolution_id, recorded_by, case_id),
            )
            if result.rowcount == 0:
                return False
            _record_event(conn, EVENT_KIND_CASE, case_id, EVENT_UPDATED)
            return True

    # -- Named leases (opensrm-s85o) --

    def acquire_named_lease(
        self, name: str, holder: str, ttl_seconds: int, *, recorded_by: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Take or renew the lease ``name`` for ``ttl_seconds`` from now.

        One write transaction from the read to the write: LEASE_GRANTED when
        no one holds it (none, or expired), LEASE_RENEWED when ``holder``
        already does (``acquired_at`` kept), LEASE_HELD with the current row,
        unchanged, when someone else does. Expiry is the server's clock plus
        the TTL, so no caller's clock decides who holds a lease.
        """
        now = datetime.now(timezone.utc)
        now_key = utc_key(now.isoformat())
        expires_key = utc_key((now + timedelta(seconds=ttl_seconds)).isoformat())
        with self.write_transaction() as conn:
            row = conn.execute("SELECT * FROM leases WHERE name = ?", (name,)).fetchone()
            live = row is not None and row["expires_at"] > now_key
            if live and row["holder"] != holder:
                return LEASE_HELD, dict(row)
            if live:
                conn.execute(
                    "UPDATE leases SET renewed_at = ?, expires_at = ?, recorded_by = ? WHERE name = ?",
                    (now_key, expires_key, recorded_by, name),
                )
                result = LEASE_RENEWED
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO leases"
                    " (name, holder, acquired_at, renewed_at, expires_at, recorded_by)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (name, holder, now_key, now_key, expires_key, recorded_by),
                )
                result = LEASE_GRANTED
            stored = conn.execute("SELECT * FROM leases WHERE name = ?", (name,)).fetchone()
        return result, dict(stored)

    def release_named_lease(self, name: str, holder: str) -> tuple[str, dict[str, Any] | None]:
        """Give up the lease ``name``: LEASE_RELEASED when ``holder`` held it,
        LEASE_HELD (with the row, unchanged) when someone else does,
        LEASE_NOT_FOUND when no one does (none, or expired)."""
        now_key = _now_key()
        with self.write_transaction() as conn:
            row = conn.execute("SELECT * FROM leases WHERE name = ?", (name,)).fetchone()
            if row is None or row["expires_at"] <= now_key:
                return LEASE_NOT_FOUND, None
            if row["holder"] != holder:
                return LEASE_HELD, dict(row)
            conn.execute("DELETE FROM leases WHERE name = ?", (name,))
            return LEASE_RELEASED, None

    def get_named_lease(self, name: str) -> dict[str, Any] | None:
        """The lease ``name`` while someone holds it; None once it expired."""
        return self._live_lease(self._get_conn(), name)

    @staticmethod
    def _live_lease(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
        """The lease's row while someone holds it. The clock is read here, so
        a caller in a write transaction judges expiry under its lock."""
        row = conn.execute("SELECT * FROM leases WHERE name = ?", (name,)).fetchone()
        if row is None or row["expires_at"] <= _now_key():
            return None
        return dict(row)

    # -- Change feed (opensrm-8fn6) --

    def events_after(
        self, after: int, *, kinds: tuple[str, ...] | None = None, limit: int = 100,
    ) -> list[dict[str, Any]]:
        """The feed rows with seq > ``after``, oldest first, at most ``limit``;
        ``kinds`` (a subset of EVENT_KINDS) narrows them. Each is
        ``{seq, kind, id, op, at}``: a reference, so a consumer reads the
        record through its own route, or with feed_records, and sees reads'
        derived view."""
        sql = "SELECT seq, kind, record_id, op, at FROM events WHERE seq > ?"
        params: list[Any] = [after]
        if kinds:
            sql += f" AND kind IN ({', '.join('?' for _ in kinds)})"
            params.extend(kinds)
        sql += " ORDER BY seq LIMIT ?"
        params.append(limit)
        rows = self._get_conn().execute(sql, params).fetchall()
        return [
            {"seq": r["seq"], "kind": r["kind"], "id": r["record_id"], "op": r["op"], "at": r["at"]}
            for r in rows
        ]

    def feed_records(self, rows: list[dict[str, Any]]) -> list[dict[str, Any] | None]:
        """The record each of ``rows`` (from events_after) names, as get_verdict,
        get_assessment or get_case returns it now, not as it was at that seq;
        None for one that is gone, of a kind this core does not know (a newer
        one wrote it, then was rolled back), or that no JSON response could
        carry, which would otherwise fail every page that holds it and stop a
        follower there for good. One batch of queries per kind
        [opensrm-ppv4y]."""
        tables = {EVENT_KIND_VERDICT: "verdicts", EVENT_KIND_ASSESSMENT: "assessments",
                  EVENT_KIND_CASE: "cases"}
        ids: dict[str, list[str]] = {}
        for row in rows:
            if row["kind"] in tables:
                ids.setdefault(row["kind"], []).append(row["id"])
        found: dict[tuple[str, str], dict[str, Any]] = {}
        unsendable: set[tuple[str, str]] = set()
        for kind, wanted in ids.items():
            stored = self._get_conn().execute(
                f"SELECT * FROM {tables[kind]} WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(wanted),),
            ).fetchall()
            if kind == EVENT_KIND_CASE:
                records = [(r["id"], self._apply_effective_state(dict(r))) for r in stored]
            else:
                records, left_out = self._sendable(stored, derive=kind == EVENT_KIND_VERDICT)
                unsendable.update((kind, record_id) for record_id in left_out)
            # By the row's id, as the feed names it: a record's own can be a
            # number (POST /outcome keeps the id it is sent).
            found.update(((kind, record_id), record) for record_id, record in records)
        for row in rows:
            if (row["kind"], row["id"]) in unsendable:
                _log.warning("core_feed_record_unsendable",
                             seq=row["seq"], kind=row["kind"], id=row["id"])
        return [found.get((row["kind"], row["id"])) for row in rows]

    def last_seq(self) -> int:
        """The newest seq assigned, 0 for an empty feed."""
        return self._last_seq(self._get_conn())

    def get_case(self, case_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        return self._apply_effective_state(result)

    @staticmethod
    def _apply_effective_state(case: dict[str, Any], *, now: str | None = None) -> dict[str, Any]:
        """Compute effective state: expired leases revert to pending. ``now``
        is a ``_now_key`` reading; query_cases passes the one it filtered by.
        Its filter states this same rule in SQL: change both together."""
        if case["state"] == "leased" and case["lease_expires_at"] is not None:
            # Both sides utc_key text [opensrm-s85o]: acquire_lease keys the
            # column and 1.10.0 re-keyed rows written before it. now is keyed
            # too: a bare isoformat() drops the microseconds on a whole
            # second, and "…00+00:00" sorts before "…00.000000+00:00".
            if case["lease_expires_at"] <= (now or _now_key()):
                case["state"] = "pending"
                case["lease_holder"] = None
                case["lease_expires_at"] = None
                case["lease_recorded_by"] = None
        return case

    def query_cases(
        self,
        *,
        state: str | None = None,
        priority: str | None = None,
        service: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Cases by priority, oldest first. ``state`` is the effective one, as
        the rows give it: a case whose lease expired is pending, not leased
        [opensrm-r544r]. ``open`` is not a state: it matches every case that
        is not resolved, in one read, because a case that changes state
        between a read of pending and one of leased can be in neither
        [opensrm-m1kgg]."""
        conn = self._get_conn()
        now = _now_key()
        clauses: list[str] = []
        params: list[Any] = []

        if state == "open":
            # The stored state is enough: a lapse only turns leased into
            # pending. Not an IN list: POST /cases stores any state text, and
            # only resolved closes a case. No index on state serves a !=, so
            # this walks idx_cases_priority, or idx_cases_service with a
            # service.
            clauses.append("state != 'resolved'")
        elif state is not None:
            # The CASE is _apply_effective_state's rule: change both together.
            # The IN changes no result (a stored state is the effective one,
            # or leased); it is there so the query can use idx_cases_state.
            clauses.append(
                "state IN (?, 'leased') AND CASE WHEN state = 'leased' "
                "AND lease_expires_at <= ? THEN 'pending' ELSE state END = ?")
            params.extend((state, now, state))
        if priority is not None:
            clauses.append("priority = ?")
            params.append(priority)
        if service is not None:
            clauses.append("service = ?")
            params.append(service)

        where = " AND ".join(clauses) if clauses else "1=1"
        sql = f"SELECT * FROM cases WHERE {where} ORDER BY priority, created_at LIMIT ?"
        params.append(limit)

        rows = conn.execute(sql, params).fetchall()
        return [self._apply_effective_state(dict(r), now=now) for r in rows]

    # -- Change freeze operations --

    def put_change_freeze(self, freeze: dict[str, Any]) -> str:
        with self.write_transaction() as conn:
            conn.execute(
                """INSERT INTO change_freezes
                   (name, declared_by, declared_at, active_from, active_until, content)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    freeze["name"],
                    freeze["declared_by"],
                    freeze["declared_at"],
                    freeze["active_from"],
                    freeze["active_until"],
                    json.dumps(freeze),
                ),
            )
        return freeze["name"]

    def lift_change_freeze(
        self, name: str, lifted_by: str, *, recorded_by: str | None = None,
    ) -> bool:
        """Lift a change freeze. Returns True if freeze existed and was not already lifted.

        ``lifted_by`` is who the body names; ``recorded_by`` the principal core
        authenticated, kept beside it as ``lifted_recorded_by``.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self.write_transaction() as conn:
            result = conn.execute(
                "UPDATE change_freezes SET lifted_at = ?, lifted_by = ?, lifted_recorded_by = ? "
                "WHERE name = ? AND lifted_at IS NULL",
                (now, lifted_by, recorded_by, name),
            )
            return result.rowcount > 0

    def get_active_freezes(self) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT content FROM change_freezes
               WHERE active_from <= ? AND active_until >= ? AND lifted_at IS NULL""",
            (now, now),
        ).fetchall()
        return [json.loads(r["content"]) for r in rows]

    # -- Heartbeat operations --

    def put_heartbeat(
        self, component: str, instance_id: str, state: dict | None = None, *,
        recorded_by: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.write_transaction() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO heartbeats
                   (component, instance_id, last_seen, state, recorded_by)
                   VALUES (?, ?, ?, ?, ?)""",
                (component, instance_id, now, json.dumps(state) if state else None, recorded_by),
            )

    def get_heartbeats(self) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM heartbeats").fetchall()
        return [dict(r) for r in rows]

    def get_heartbeats_with_health(self, degraded_threshold_seconds: int = 30) -> list[dict[str, Any]]:
        """Get heartbeats with computed health status.

        Components with last_seen older than degraded_threshold_seconds are marked degraded.
        """
        now = datetime.now(timezone.utc)
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM heartbeats").fetchall()
        results = []
        for row in rows:
            entry = dict(row)
            last_seen = datetime.fromisoformat(entry["last_seen"])
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            age_seconds = (now - last_seen).total_seconds()
            entry["health"] = "healthy" if age_seconds <= degraded_threshold_seconds else "degraded"
            entry["age_seconds"] = round(age_seconds, 1)
            if entry.get("state"):
                entry["state"] = json.loads(entry["state"])
            results.append(entry)
        return results

    # -- Stuck action_request detection --

    def get_stuck_action_requests(self, threshold_seconds: int = 60) -> list[dict[str, Any]]:
        """Find action_request verdicts that have no corresponding case.

        An action_request is "stuck" if it was created more than threshold_seconds
        ago and no case references it as underlying_verdict.
        """
        cutoff = _time_key(
            (datetime.now(timezone.utc) - timedelta(seconds=threshold_seconds)).isoformat())
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT v.id, v.content FROM verdicts v
               WHERE v.type = 'action_request'
               AND v.created_at <= ?
               AND NOT EXISTS (
                   SELECT 1 FROM cases c WHERE c.underlying_verdict = v.id
               )""",
            (cutoff,),
        ).fetchall()
        return self._sendable_verdicts(rows, derive=False)

    # -- Suppression operations --

    def put_suppression(self, component: str, reason: str, suppressed_verdict_id: str,
                        related_verdict_id: str | None = None,
                        suppressed_at: str | None = None, *,
                        recorded_by: str | None = None) -> int:
        """Record a suppressed verdict with reason."""
        if suppressed_at is None:
            suppressed_at = _time_key(datetime.now(timezone.utc).isoformat())
        else:
            suppressed_at = self._normalise_timestamp(suppressed_at)
        with self.write_transaction() as conn:
            cursor = conn.execute(
                """INSERT INTO suppressions (suppressed_at, component, suppressed_verdict_id, reason,
                   related_verdict_id, recorded_by)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (suppressed_at, component, suppressed_verdict_id, reason, related_verdict_id,
                 recorded_by),
            )
            return cursor.lastrowid

    @staticmethod
    def _normalise_timestamp(ts: str) -> str:
        """A query bound or stored time as _time_key's UTC text.

        Handles URL-decoded '+' (space) in timezone offsets: HTTP query
        strings decode '+' as space, so '2026-04-23T12:00:00+00:00'
        arrives as '2026-04-23T12:00:00 00:00'. We restore the '+' before
        parsing.
        """
        # Restore URL-decoded '+' → space in timezone offset (e.g. " 00:00" → "+00:00")
        ts = re.sub(r" (\d{2}:\d{2})$", r"+\1", ts)
        return _time_key(ts)

    def query_suppressions(self, *, component: str | None = None,
                           created_after: str | None = None,
                           created_before: str | None = None,
                           limit: int = 100) -> list[dict[str, Any]]:
        """Query suppressions with optional filters."""
        conn = self._get_conn()
        conditions = []
        params: list[Any] = []

        if component:
            conditions.append("component = ?")
            params.append(component)
        if created_after:
            conditions.append("suppressed_at >= ?")
            params.append(self._normalise_timestamp(created_after))
        if created_before:
            conditions.append("suppressed_at <= ?")
            params.append(self._normalise_timestamp(created_before))

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = conn.execute(
            f"SELECT * FROM suppressions {where} ORDER BY suppressed_at DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    # -- Component state operations --

    def put_component_state(
        self, component: str, state: dict[str, Any], *, recorded_by: str | None = None,
        lease: tuple[str, str] | None = None,
    ) -> int:
        """Store a component's state, replacing what it stored before, and
        return the stored size in bytes.

        The whole object is kept, whatever its keys (opensrm-youu: only three
        named keys used to be). Raises InvalidComponentState for a state that
        could not be handed back as sent: not an object, carrying the
        ``component`` key that the read adds, nested deeper than
        MAX_COMPONENT_STATE_DEPTH, or not expressible as JSON (NaN,
        Infinity, a non-string key, a value JSON has no form for, text that
        is not valid Unicode such as a lone surrogate). A non-string key is
        refused because json.dumps would write the key 1 as "1".

        ``recorded_by`` goes in its own column, never into the stored body:
        get_component_state hands the body back to the component as sent.

        ``lease`` is ``(name, holder)`` of the named lease the save is made
        under. LeaseNotHeld, writing nothing, when that holder does not have
        it: decided in the write transaction, on the clock read there, so a
        save that waited for the lock is judged as it is written
        [opensrm-3fw1].
        """
        if not isinstance(state, dict):
            raise InvalidComponentState(
                "not_an_object",
                f"component state must be a JSON object, got {type(state).__name__}",
            )
        if COMPONENT_STATE_RESERVED_KEY in state:
            raise InvalidComponentState(
                "reserved_key",
                f"component state must not have a top-level "
                f"'{COMPONENT_STATE_RESERVED_KEY}' key: the read adds it",
            )
        problem = _structure_problem(state)
        if problem is not None:
            raise InvalidComponentState("not_json", problem)
        try:
            # Text is stored as UTF-8, not \u-escaped: a lone surrogate
            # (which a response could not carry either) fails here, as a
            # UnicodeEncodeError, which is a ValueError.
            encoded = json.dumps(state, allow_nan=False, ensure_ascii=False)
            stored_bytes = len(encoded.encode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise InvalidComponentState(
                "not_json", f"component state is not expressible as JSON: {exc}"
            ) from exc
        except RecursionError as exc:
            # Not reachable within MAX_COMPONENT_STATE_DEPTH; kept so a
            # future encoder change cannot turn it into a 500.
            raise InvalidComponentState(
                "not_json", "component state is nested too deeply to store"
            ) from exc
        with self.write_transaction() as conn:
            if lease is not None:
                name, holder = lease
                current = self._live_lease(conn, name)
                if current is None or current["holder"] != holder:
                    raise LeaseNotHeld(name, current)
            conn.execute(
                "INSERT OR REPLACE INTO component_state (component, state, recorded_by) "
                "VALUES (?, ?, ?)",
                (component, encoded, recorded_by),
            )
        return stored_bytes

    def get_component_state(self, component: str) -> dict[str, Any] | None:
        """A component's stored state plus ``component``, or None if it has
        stored none. A row written before core kept the whole body has no
        ``state``: it reads as it did then, as its three named columns."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM component_state WHERE component = ?", (component,)
        ).fetchone()
        if row is None:
            return None
        if row["state"] is not None:
            return {**json.loads(row["state"]), COMPONENT_STATE_RESERVED_KEY: row["component"]}
        legacy = {
            key: row[key]
            for key in (COMPONENT_STATE_RESERVED_KEY, "last_cursor", "hysteresis_state", "dedup_cache")
        }
        if legacy["hysteresis_state"]:
            legacy["hysteresis_state"] = json.loads(legacy["hysteresis_state"])
        if legacy["dedup_cache"]:
            legacy["dedup_cache"] = json.loads(legacy["dedup_cache"])
        return legacy

    # -- Retention maintenance --

    # Default retention windows (days).
    # Excluded tables:
    #   lineage          — rows go with the verdict holding them (descendant)
    #   relations        — rows go with the verdict holding them
    #   component_state  — config data, not time-series
    #   schema_meta      — internal bookkeeping
    #   rekor_anchors    — permanent audit trail, never pruned
    DEFAULT_RETENTION = {
        "verdicts": 365,
        "assessments": 90,
        "cases": 365,
        "change_freezes": 90,  # only lifted freezes pruned; active freezes always preserved
        "heartbeats": 1,
        "suppressions": 90,
    }

    @staticmethod
    def _frontier_steps() -> tuple[str, str]:
        """The two statements one fixpoint pass runs, each bound to
        (next depth, current depth[, retaining kinds...]). Their ``k.depth = ?``
        predicate is what the depth index serves; a test pins the plan."""
        kinds = ", ".join("?" * len(RELATION_KINDS_RETAINING_TARGET))
        lineage_step = """INSERT OR IGNORE INTO temp.retention_kept (id, depth)
               SELECT l.ancestor_id, ? FROM temp.retention_kept k
               JOIN lineage l ON l.descendant_id = k.id
               WHERE k.depth = ?"""
        relation_step = f"""INSERT OR IGNORE INTO temp.retention_kept (id, depth)
               SELECT r.target_id, ? FROM temp.retention_kept k
               JOIN relations r ON r.source_id = k.id
               WHERE k.depth = ? AND r.target_kind = 'verdict'
                 AND r.kind IN ({kinds})"""
        return lineage_step, relation_step

    @staticmethod
    def _mark_kept_verdicts(conn: sqlite3.Connection, cutoff: str) -> None:
        """Fill temp.retention_kept with every verdict id retention keeps.

        Seeds (depth 0): verdicts created at or after ``cutoff``, and the
        verdict each case references. Depth n+1 is the chain ancestors and
        the retaining-relation targets of the ids at depth n, until a depth
        adds nothing. Each id enters once (the primary key), so each pass
        expands only the ids the last one added, and the loop ends after at
        most one pass per id. The depth index keeps each pass to those ids
        rather than a scan of the whole kept set, which held the write lock
        for seconds on a large window with a long relation chain
        (opensrm-lc9h). Plain SQL rather than a recursive CTE with two
        recursive terms, which needs SQLite 3.34; core runs on the
        operator's Python.
        """
        retaining = sorted(RELATION_KINDS_RETAINING_TARGET)
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS retention_kept "
            "(id TEXT PRIMARY KEY NOT NULL, depth INTEGER NOT NULL)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS temp.retention_kept_depth ON retention_kept (depth)"
        )
        conn.execute("DELETE FROM temp.retention_kept")
        conn.execute(
            "INSERT OR IGNORE INTO temp.retention_kept (id, depth) "
            "SELECT id, 0 FROM verdicts WHERE created_at >= ?",
            (cutoff,),
        )
        conn.execute(
            "INSERT OR IGNORE INTO temp.retention_kept (id, depth) "
            "SELECT underlying_verdict, 0 FROM cases WHERE underlying_verdict IS NOT NULL"
        )
        lineage_step, relation_step = Store._frontier_steps()
        current = 0
        while True:
            added = conn.execute(lineage_step, (current + 1, current)).rowcount
            added += conn.execute(relation_step, (current + 1, current, *retaining)).rowcount
            if added == 0:
                return
            current += 1

    def run_retention(self, retention: dict[str, int] | None = None) -> dict[str, int]:
        """Prune expired rows per retention policy. Returns count of deleted rows per table.

        A verdict past its window is pruned unless a kept verdict reaches it
        (verdict-wire-shape.md decision 3 as amended, opensrm-ck42). The kept
        set is a fixpoint (see _mark_kept_verdicts): it starts with the
        verdicts inside the window and those a case references, and takes in
        every chain ancestor (lineage, i.e. parent_ids) of a kept verdict and
        every verdict a kept verdict names by a relation whose kind retains
        its target (common's RELATION_KINDS_RETAINING_TARGET: outcome_of,
        reverses, annotates, cause; evidence and trigger do not). So no kept
        verdict names a pruned one by a retaining kind or by parent_ids.
        Only lifted change freezes are pruned; active freezes are always
        preserved. rekor_anchors are never pruned. A change-feed (events) row
        goes with the record it names, reported as ``events`` [opensrm-inf4].

        After the commit, logs ``core_retention_verdicts_kept`` with what the
        closure kept past the window (opensrm-lc9h).
        """
        ret = retention or self.DEFAULT_RETENTION
        for table, days in ret.items():
            if days < 1:
                raise ValueError(f"Retention window for '{table}' must be >= 1 day, got {days}")
        now = datetime.now(timezone.utc)
        deleted: dict[str, int] = {}

        with self.write_transaction() as conn:
            # Verdicts: delete old rows no kept verdict reaches.
            cutoff = _time_key((now - timedelta(days=ret.get("verdicts", 365))).isoformat())
            self._mark_kept_verdicts(conn, cutoff)
            # What the transitive keep did, before the kept set is dropped:
            # one case or young annotator can pin a long old subgraph, and an
            # operator asking why old verdicts survived needs to see it. Both
            # figures are over stored verdicts past the window: the kept set
            # also holds ids a relation or lineage row names but no verdict
            # row has, which keep nothing.
            kept_past_window, depth = conn.execute(
                """SELECT COUNT(*), COALESCE(MAX(k.depth), 0)
                   FROM temp.retention_kept k
                   JOIN verdicts v ON v.id = k.id WHERE v.created_at < ?""",
                (cutoff,),
            ).fetchone()
            result = conn.execute(
                """DELETE FROM verdicts WHERE created_at < ?
                   AND NOT EXISTS (
                       SELECT 1 FROM temp.retention_kept k WHERE k.id = verdicts.id
                   )""",
                (cutoff,),
            )
            deleted["verdicts"] = result.rowcount
            conn.execute("DROP TABLE temp.retention_kept")
            # `cutoff` is reassigned per table below; the log needs this one.
            verdict_cutoff = cutoff
            # A lineage row goes with the verdict that holds it, its
            # descendant. That is every row a pruned verdict is in: lineage
            # is the transitive closure, and the kept set is closed under it,
            # so a pruned ancestor's descendants are all pruned too. Rows
            # whose ancestor is no verdict stay: it may be an assessment (e.g.
            # the correlation_snapshot that respond's first verdict names in
            # parent_ids; its descendants are the incident's chain), and the
            # holder still names it [opensrm-zg48].
            conn.execute(
                "DELETE FROM lineage WHERE NOT EXISTS (SELECT 1 FROM verdicts WHERE verdicts.id = lineage.descendant_id)"
            )
            # A relation row goes with the verdict that holds it. Rows whose
            # target is gone stay: the target may be an assessment (its own
            # retention), and the holder still names it.
            conn.execute(
                "DELETE FROM relations WHERE NOT EXISTS (SELECT 1 FROM verdicts WHERE verdicts.id = relations.source_id)"
            )

            # Assessments
            cutoff = _time_key((now - timedelta(days=ret.get("assessments", 90))).isoformat())
            result = conn.execute("DELETE FROM assessments WHERE created_at < ?", (cutoff,))
            deleted["assessments"] = result.rowcount

            # Cases
            cutoff = _time_key((now - timedelta(days=ret.get("cases", 365))).isoformat())
            result = conn.execute("DELETE FROM cases WHERE created_at < ?", (cutoff,))
            deleted["cases"] = result.rowcount

            # Change freezes: only lifted ones older than retention
            cutoff = (now - timedelta(days=ret.get("change_freezes", 90))).isoformat()
            result = conn.execute(
                "DELETE FROM change_freezes WHERE lifted_at IS NOT NULL AND lifted_at < ?",
                (cutoff,),
            )
            deleted["change_freezes"] = result.rowcount

            # Heartbeats
            cutoff = (now - timedelta(days=ret.get("heartbeats", 1))).isoformat()
            result = conn.execute("DELETE FROM heartbeats WHERE last_seen < ?", (cutoff,))
            deleted["heartbeats"] = result.rowcount

            # Suppressions
            cutoff = _time_key((now - timedelta(days=ret.get("suppressions", 90))).isoformat())
            result = conn.execute("DELETE FROM suppressions WHERE suppressed_at < ?", (cutoff,))
            deleted["suppressions"] = result.rowcount

            # Change feed: a row is a reference to a record, so it goes with
            # the record it names. Its seq is not reused (AUTOINCREMENT), so
            # a cursor past it reads on [opensrm-inf4].
            result = conn.execute(
                """DELETE FROM events WHERE
                       (kind = 'verdict' AND NOT EXISTS
                           (SELECT 1 FROM verdicts v WHERE v.id = events.record_id))
                    OR (kind = 'assessment' AND NOT EXISTS
                           (SELECT 1 FROM assessments a WHERE a.id = events.record_id))
                    OR (kind = 'case' AND NOT EXISTS
                           (SELECT 1 FROM cases c WHERE c.id = events.record_id))"""
            )
            deleted["events"] = result.rowcount

            # rekor_anchors: NEVER pruned (permanent)

        # Logged after the commit, so a run that rolls back reports nothing.
        _log.info(
            "core_retention_verdicts_kept",
            kept_past_window=kept_past_window,
            depth=depth,
            deleted=deleted["verdicts"],
            cutoff=verdict_cutoff,
        )
        return deleted

    def ping(self) -> None:
        """Raise unless the store answers a read (GET /ready, opensrm-inf4)."""
        self._get_conn().execute("SELECT value FROM schema_meta LIMIT 1").fetchone()

    # -- Table existence check --

    def table_exists(self, name: str) -> bool:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return row is not None

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None


# record_override's results [opensrm-9pz6].
OVERRIDE_RECORDED = "recorded"
OVERRIDE_REPLAYED = "replayed"
OVERRIDE_CONFLICT = "conflict"
OVERRIDE_NOT_OPEN = "not_open"
OVERRIDE_NOT_FOUND = "not_found"

# Store.record_outcome results [opensrm-c4f3].
OUTCOME_RECORDED = "recorded"
OUTCOME_DUPLICATE = "duplicate"
OUTCOME_NOT_OPEN = "not_open"
OUTCOME_NOT_FOUND = "not_found"

# The outcome statuses in effect that an outcome may follow: only pending.
# The same set as common's OPEN_FOR_OVERRIDE today, named apart because it
# answers a different question (D2/A1: an override reverses a decision; an
# outcome resolves one still open) [opensrm-c4f3].
OPEN_FOR_OUTCOME = frozenset({"pending"})


def _outcome_status(verdict: dict[str, Any]) -> Any:
    """The status of a verdict dict's ``outcome``, read as common's from_dict
    reads it: no ``outcome`` (or no ``status`` in it) is ``pending``. An
    ``outcome`` that is not a mapping has no status: None."""
    outcome = verdict.get("outcome", {})
    if not isinstance(outcome, dict):
        return None
    return outcome.get("status", "pending")


def _override_on(verdict: dict[str, Any]) -> Override | None:
    """``outcome.override`` of a stored verdict dict as common's Override,
    field for field as from_dict builds it; None when there is none or it
    does not parse (so it equals no incoming override)."""
    outcome = verdict.get("outcome")
    raw = outcome.get("override") if isinstance(outcome, dict) else None
    if not isinstance(raw, dict) or not raw:
        return None
    at = raw.get("at")
    if at is not None:
        try:
            at = datetime.fromisoformat(at)
        except (TypeError, ValueError):
            return None
    return Override(
        by=raw.get("by"),
        at=at,
        action=raw.get("action"),
        reasoning=raw.get("reasoning"),
        original_action=raw.get("original_action"),
        confidence_at_decision=raw.get("confidence_at_decision"),
        source_system=raw.get("source_system"),
    )


def _stored_status_overridden(verdict: dict[str, Any]) -> bool:
    outcome = verdict.get("outcome")
    return isinstance(outcome, dict) and outcome.get("status") == "overridden"


def _overridden_in_place(
    conn: sqlite3.Connection, verdicts: list[dict[str, Any]]
) -> set[str]:
    """Ids of the verdicts a pre-9pz6 /override mutated in place.

    Stored ``outcome.status`` is ``overridden`` and the verdict names no
    other by ``outcome_of`` or ``reverses``: a child carrying that status
    records an outcome of its target and is not itself reversed. Reads the
    stored outcome, so call it before the outcome in effect is overlaid.
    """
    ids = sorted(
        {
            v["id"]
            for v in verdicts
            if isinstance(v.get("id"), str) and _stored_status_overridden(v)
        }
    )
    if not ids:
        return set()
    children = {
        row["source_id"]
        for row in conn.execute(
            "SELECT DISTINCT source_id FROM relations "
            "WHERE kind IN ('outcome_of', 'reverses') "
            "AND source_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        )
    }
    return set(ids) - children


def _child_timestamp(child: dict[str, Any]) -> datetime | None:
    """An outcome child's Timestamp (C3) as an aware datetime, or None.

    ``created_at`` is the wire name to_dict writes for Verdict.timestamp,
    and put_verdict refuses a verdict without one, so it is the only key
    read. A naive value is read as UTC; one that does not parse (POST
    /verdicts stores it as sent) gives None rather than failing the read.
    """
    raw = child.get("created_at")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


_NO_TIMESTAMP = datetime.min.replace(tzinfo=timezone.utc)


def _receipt_key(child: dict[str, Any], received: int) -> tuple[bool, datetime, int]:
    """Sort key for C3: latest timestamp, then latest receipt (rowid).

    A child whose timestamp is missing or unparseable ranks below every
    child that has one, and among such children receipt order decides.
    """
    ts = _child_timestamp(child)
    return (ts is not None, ts or _NO_TIMESTAMP, received)


def _child_outcome(child: dict[str, Any]) -> dict[str, Any]:
    """The outcome an outcome child records.

    Its ``outcome`` object when it carries one (the canonical child);
    otherwise, for a legacy child written by a core before opensrm-5lo1,
    one built from its top-level ``outcome_status`` and ``resolution``.
    """
    outcome = child.get("outcome")
    if isinstance(outcome, dict):
        return outcome
    return {
        "status": child.get("outcome_status"),
        "resolution": child.get("resolution"),
    }


def _relation_from_entry(entry: Any) -> Relation:
    """One wire entry ``{kind, id, target_kind}`` as a Relation, or ValueError."""
    if not isinstance(entry, dict):
        raise ValueError(
            f"must be a mapping with keys {list(_RELATION_KEYS)}, got {entry!r}"
        )
    missing = [key for key in _RELATION_KEYS if key not in entry]
    if missing:
        raise ValueError(f"is missing {missing}")
    return Relation(kind=entry["kind"], id=entry["id"], target_kind=entry["target_kind"])


def parse_relations(raw: Any) -> list[Relation]:
    """A verdict's ``relations`` as Relations, by the rule common's from_dict
    applies: absent or null is none, otherwise a list whose every entry
    Relation accepts. ValueError names the first bad entry's index."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"'relations' must be a list, got {raw!r}")
    relations = []
    for index, entry in enumerate(raw):
        try:
            relations.append(_relation_from_entry(entry))
        except ValueError as e:
            raise ValueError(f"relations[{index}] {e}") from e
    return relations


def _insert_relation(conn: sqlite3.Connection, source_id: str, relation: Relation) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO relations (source_id, kind, target_id, target_kind)
           VALUES (?, ?, ?, ?)""",
        (source_id, relation.kind, relation.id, relation.target_kind),
    )


def _structure_problem(
    value: Any,
    *,
    what: str = "component state",
    level: int = 1,
    limit: int = MAX_COMPONENT_STATE_DEPTH,
) -> str | None:
    """Why ``what`` could not be stored and read back, or None. ``level`` is
    how deep ``value`` itself is. Walks with a list, not by recursion, and
    stops at ``limit``, so neither the walk nor the interpreter's recursion
    limit (which differs between Python versions) decides what is accepted.
    A structure that contains itself, which only a Python caller can build,
    is deeper than any limit and is refused the same way."""
    pending: list[tuple[Any, int]] = [(value, level)]
    while pending:
        item, depth = pending.pop()
        if not isinstance(item, (dict, list, tuple)):
            continue
        if depth > limit:
            return f"{what} is nested deeper than {limit} levels"
        if isinstance(item, dict):
            if not all(isinstance(key, str) for key in item):
                return f"{what} keys must be strings"
            pending.extend((child, depth + 1) for child in item.values())
        else:
            pending.extend((child, depth + 1) for child in item)
    return None


def unsendable_field(record: dict[str, Any]) -> tuple[str, str] | None:
    """The first field of ``record`` that no JSON response could carry, and
    why; None when there is none [opensrm-68mwp].

    Python's parser accepts three things JSONResponse then fails on: NaN and
    the infinities (1e999 reads as one), a lone surrogate, and nesting past
    the recursion limit. Core refuses them at intake, at the depth a component
    state may have (the record itself is level 1). The field is named in a
    form a response can carry.
    """
    try:
        text = json.dumps(record, allow_nan=False, ensure_ascii=False)
        text.encode("utf-8")
        # A bracket for every level, so few brackets are few levels. Almost
        # every record ends here, spared the walk over its values.
        if text.count("{") + text.count("[") <= MAX_COMPONENT_STATE_DEPTH:
            return None
    except (ValueError, RecursionError):
        pass  # the walk below finds the field
    for field, value in record.items():
        name = field.encode("utf-8", "backslashreplace").decode("utf-8")
        if name != field:
            return name, f"{name}: the field's name is not valid Unicode"
        problem = _structure_problem(value, what=field, level=2)
        if problem is None:
            try:
                json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
            except UnicodeEncodeError:
                problem = f"{field}: not valid Unicode"
            except ValueError:
                problem = f"{field}: holds NaN or Infinity, which JSON has no form for"
        if problem is not None:
            return field, problem
    return None


def column_problem(value: Any) -> str | None:
    """Why SQLite could not hold ``value``, a parsed JSON value, in a column;
    None when it could. Says nothing of whether it is the right type."""
    if isinstance(value, (dict, list)):
        return "must not be an object or array"
    if isinstance(value, int) and not -(2**63) <= value < 2**63:
        return "is an integer beyond 64 bits"
    return None


def unstorable_field(verdict: dict[str, Any]) -> tuple[str, str] | None:
    """The first field of ``verdict`` that _insert_verdict could not write to
    its column, or index as lineage, and why; None when there is none
    [opensrm-jm60b]. The caller has already checked the required fields.

    A value of the wrong type that the row can take is let through: refusing
    those waits for opensrm-8qnc.
    """
    for field in ("service", "pipeline_latency_ms", "chain_depth"):
        problem = column_problem(verdict.get(field))
        if problem is not None:
            return field, f"{field} {problem}"
    parent_ids = verdict.get("parent_ids")
    if parent_ids is None:
        return None
    if not isinstance(parent_ids, list):
        # A string or an object would be indexed by its letters or its keys.
        return "parent_ids", "parent_ids must be a list"
    for index, parent_id in enumerate(parent_ids):
        problem = "must not be null" if parent_id is None else column_problem(parent_id)
        if problem is not None:
            return "parent_ids", f"parent_ids[{index}] {problem}"
    return None


def child_value_problem(field: str, value: Any) -> str | None:
    """Why ``value``, which a response can carry (``unsendable_field``), nests
    too deep to go into a child verdict core builds; None when it does not."""
    return _structure_problem(value, what=field, limit=MAX_CHILD_VALUE_DEPTH)


def _suspect(content: str) -> bool:
    """Whether a stored record's text could hold what no response can carry,
    which spares almost every row ``unsendable_field``. json.dumps wrote it,
    so NaN, Infinity and a surrogate's escape are in it literally, and it has
    a bracket for every level.
    """
    return (
        "NaN" in content or "Infinity" in content or "\\ud" in content
        or content.count("{") + content.count("[") > MAX_COMPONENT_STATE_DEPTH
    )


def _warn_unsendable(kind: str, ids: list[str]) -> None:
    """One line per read, however many it left out: the first ten ids."""
    if ids:
        _log.warning("core_records_unsendable", kind=kind, count=len(ids), ids=ids[:10])
