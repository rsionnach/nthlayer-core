"""Core's operational surface: scheduled retention and readiness
[opensrm-inf4], and the count of non-canonical verdict bodies [opensrm-5gpu].

Verdict fixtures come from the producers the ruling names
(nthlayer/docs/superpowers/decisions/verdict-wire-shape.md, "Four shapes
reach POST /verdicts"): common's own ``create`` + ``to_dict`` (canonical),
measure's hand-built flat dict wrapped by common's ``wrap_verdict``, and
bench's shape, a raw ``to_dict`` body with no envelope, drifted (``subject``
dropped). No producer the ruling lists sends a raw non-canonical body today:
the ``producer.system`` fallback is defensive, for the day bench's body
drifts, and the bead asks for it.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
import structlog
import yaml
from httpx import ASGITransport, AsyncClient
from jsonschema import Draft202012Validator
from nthlayer_common.cloudevents import wrap_verdict
from nthlayer_common.verdicts.core import create
from nthlayer_common.verdicts.serialise import to_dict
from starlette.testclient import TestClient

import nthlayer_core.store as store_module
from nthlayer_core import __version__
from nthlayer_core.catalogue import ManifestCatalogue
from nthlayer_core.auth import AuthConfig, AuthMode, parse_tokens, set_auth
from nthlayer_core.openapi_spec import OPENAPI
from nthlayer_core.server import (
    DEFAULT_RETENTION_INTERVAL,
    MAX_RETENTION_INTERVAL,
    RETENTION_INTERVAL_ENV,
    app,
    retention_interval,
    set_catalogue,
    run_retention_once,
    set_store,
)
from nthlayer_core.store import Store, utc_key

OLD = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "core.db")
    set_store(s)
    yield s
    s.close()
    set_store(None)


@pytest.fixture
async def client(store):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _schema(name):
    root = {"$ref": f"#/components/schemas/{name}", "components": OPENAPI["components"]}
    return Draft202012Validator(root)


def _canonical() -> dict:
    """A verdict as common builds it: the one wire shape (decision 1)."""
    v = create(
        subject={"type": "agent_output", "ref": "case-1", "summary": "refund approved"},
        judgment={"action": "approve", "confidence": 0.9},
        producer={"system": "nthlayer-respond"},
    )
    v.verdict_type = "action_request"  # as respond sets it before to_dict
    return to_dict(v)


def _measure_flat(vid="vrd-measure-1") -> dict:
    """measure's hand-built flat shape, {id, created_at, type, service,
    parent_ids, data}, wrapped as measure wraps it."""
    return wrap_verdict(
        {"id": vid, "created_at": datetime.now(timezone.utc).isoformat(),
         "type": "evaluation", "service": "payment-api", "parent_ids": [],
         "data": {"score": 0.7}},
        component="measure",
    )


def _no_subject(vid="vrd-raw-1", producer=None) -> dict:
    """bench's raw to_dict body (no envelope) with ``subject`` dropped."""
    body = _canonical()
    body["id"] = vid
    del body["subject"]
    if producer is not None:
        body["producer"] = producer
    return body


# -- Scheduled retention [opensrm-inf4] --


class TestRetentionInterval:
    def test_unset_is_a_day(self, monkeypatch):
        monkeypatch.delenv(RETENTION_INTERVAL_ENV, raising=False)
        assert retention_interval() == DEFAULT_RETENTION_INTERVAL == 86400

    @pytest.mark.parametrize("raw, expected", [("0", 0), ("3600", 3600), (" 60 ", 60)])
    def test_a_whole_number_is_taken(self, monkeypatch, raw, expected):
        monkeypatch.setenv(RETENTION_INTERVAL_ENV, raw)
        assert retention_interval() == expected

    def test_a_year_is_the_most(self, monkeypatch):
        monkeypatch.setenv(RETENTION_INTERVAL_ENV, str(MAX_RETENTION_INTERVAL))
        assert retention_interval() == MAX_RETENTION_INTERVAL == 365 * 86400

    @pytest.mark.parametrize("raw", [
        "-1", "1.5", "daily", "", str(365 * 86400 + 1), "9" * 400])
    def test_anything_else_refuses(self, monkeypatch, raw):
        monkeypatch.setenv(RETENTION_INTERVAL_ENV, raw)
        with pytest.raises(ValueError):
            retention_interval()


def _old_verdict(store, vid="vrd-old"):
    store.put_verdict({"id": vid, "type": "evaluation", "created_at": OLD})


class TestRunRetentionOnce:
    async def test_prunes_and_returns_what_it_deleted(self, store):
        _old_verdict(store)
        with structlog.testing.capture_logs() as logs:
            deleted = await run_retention_once()
        assert deleted["verdicts"] == 1
        assert store.get_verdict("vrd-old") is None
        assert [e["deleted"] for e in logs if e["event"] == "core_retention_run"] == [deleted]

    async def test_a_failure_is_logged_not_raised(self, store, monkeypatch):
        def broken(*_a, **_k):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(store, "run_retention", broken)
        with structlog.testing.capture_logs() as logs:
            assert await run_retention_once() is None
        (failed,) = [e for e in logs if e["event"] == "core_retention_failed"]
        assert failed["error_type"] == "OperationalError"


def _wait_for(predicate, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestRetentionSchedule:
    def test_startup_runs_retention(self, store, monkeypatch):
        monkeypatch.setenv(RETENTION_INTERVAL_ENV, "3600")
        _old_verdict(store)
        with TestClient(app):
            assert _wait_for(lambda: store.get_verdict("vrd-old") is None)

    def test_it_runs_again_after_the_interval(self, store, monkeypatch):
        monkeypatch.setenv(RETENTION_INTERVAL_ENV, "1")
        _old_verdict(store)
        with TestClient(app):
            assert _wait_for(lambda: store.get_verdict("vrd-old") is None)
            _old_verdict(store, "vrd-old-2")
            assert _wait_for(lambda: store.get_verdict("vrd-old-2") is None)

    def test_zero_schedules_nothing(self, store, monkeypatch):
        monkeypatch.setenv(RETENTION_INTERVAL_ENV, "0")
        _old_verdict(store)
        with TestClient(app):
            assert not _wait_for(lambda: store.get_verdict("vrd-old") is None, 0.5)

    def test_a_bad_interval_stops_startup(self, store, monkeypatch):
        monkeypatch.setenv(RETENTION_INTERVAL_ENV, "daily")
        with pytest.raises(ValueError):
            with TestClient(app):
                pass


class TestFeedRetention:
    def test_a_pruned_records_feed_rows_go_with_it(self, store):
        _old_verdict(store, "vrd-old")
        store.put_verdict({"id": "vrd-new", "type": "evaluation",
                           "created_at": datetime.now(timezone.utc).isoformat()})
        before = store.last_seq()
        deleted = store.run_retention()
        assert deleted["events"] == 1
        assert [e["id"] for e in store.events_after(0)] == ["vrd-new"]
        # seq is not reused: the next write is past every cursor handed out.
        store.put_verdict({"id": "vrd-next", "type": "evaluation",
                           "created_at": datetime.now(timezone.utc).isoformat()})
        assert store.events_after(before)[0]["id"] == "vrd-next"
        assert store.events_after(before)[0]["seq"] == before + 1

    @pytest.mark.parametrize("kind", ["assessment", "case"])
    def test_assessment_and_case_rows_go_with_theirs(self, store, kind):
        if kind == "assessment":
            store.put_assessment({"id": "asm-old", "service": "s", "kind": "slo_status",
                                  "created_at": OLD, "data": {}})
        else:
            store.put_case({"id": "case-old", "kind": "approval", "priority": "P1",
                            "created_at": OLD, "underlying_verdict": "v", "service": "s"})
        assert store.run_retention()["events"] == 1
        assert store.events_after(0) == []


# -- Readiness [opensrm-inf4] --


class TestReady:
    async def test_ready_reports_the_store_and_catalogue(self, client):
        resp = await client.get("/ready")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ready"
        assert body["checks"]["store"] == "ok"
        assert set(body["checks"]["catalogue"]) == {"manifests", "directory"}
        assert not list(_schema("Ready").iter_errors(body))

    async def test_ready_counts_the_loaded_manifests(self, client, tmp_path):
        specs = tmp_path / "manifests"
        specs.mkdir()
        for name in ("payment-api", "checkout-svc"):
            (specs / f"{name}.yaml").write_text(yaml.dump({
                "apiVersion": "opensrm.nthlayer.io/v2",
                "kind": "ServiceManifest",
                "metadata": {"name": name, "labels": {"tier": "critical"}},
                "spec": {"owner": {"group": "group:default/payments"},
                         "service": {"name": name, "type": "api"}, "slo": []},
            }))
        catalogue = ManifestCatalogue(specs)
        catalogue.load()
        set_catalogue(catalogue)
        try:
            body = (await client.get("/ready")).json()
        finally:
            set_catalogue(None)
        assert body["checks"]["catalogue"] == {"manifests": 2, "directory": str(specs)}

    async def test_ready_with_no_manifests_directory(self, client):
        set_catalogue(ManifestCatalogue(None))
        try:
            resp = await client.get("/ready")
        finally:
            set_catalogue(None)
        assert resp.status_code == 200
        assert resp.json()["checks"]["catalogue"] == {"manifests": 0, "directory": None}

    async def test_a_store_that_does_not_answer_is_503_and_opaque(
        self, client, store, monkeypatch
    ):
        def broken():
            raise sqlite3.OperationalError("unable to open database file /secret/path")

        monkeypatch.setattr(store, "ping", broken)
        with structlog.testing.capture_logs() as logs:
            resp = await client.get("/ready")
        assert resp.status_code == 503
        assert resp.json() == {"status": "not_ready", "checks": {"store": "failed"}}
        assert [e["check"] for e in logs if e["event"] == "core_not_ready"] == ["store"]

    async def test_ready_is_open_under_token_auth(self, client):
        digest = hashlib.sha256(b"reader-token").hexdigest()
        set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens(
            {"tokens": [{"sha256": digest, "principal": "r", "roles": ["reader"]}]})))
        assert (await client.get("/ready")).status_code == 200
        assert (await client.get("/verdicts/-/noncanonical")).status_code == 401

    def test_ping_reads_the_store(self, store):
        store.ping()
        store.close()
        conn = store._get_conn()
        conn.execute("DROP TABLE schema_meta")
        with pytest.raises(sqlite3.OperationalError):
            store.ping()


# -- Non-canonical verdict count [opensrm-5gpu] --


async def _counts(client):
    resp = await client.get("/verdicts/-/noncanonical")
    assert resp.status_code == 200
    body = resp.json()
    assert not list(_schema("NoncanonicalVerdicts").iter_errors(body))
    return body


class TestNoncanonicalCount:
    async def test_a_canonical_verdict_is_not_counted(self, client):
        assert (await client.post("/verdicts", json=_canonical())).status_code == 201
        body = await _counts(client)
        assert body == {"core_version": __version__, "producers": []}

    async def test_measures_wrapped_flat_shape_counts_under_its_source(self, client):
        envelope = _measure_flat()
        with structlog.testing.capture_logs() as logs:
            assert (await client.post("/verdicts", json=envelope)).status_code == 201
        (row,) = (await _counts(client))["producers"]
        assert row["producer"] == envelope["source"]
        assert row["core_version"] == __version__
        assert row["count"] == 1
        assert row["last_verdict_id"] == "vrd-measure-1"
        assert row["last_reason"].startswith("ValueError: Missing required field")
        (logged,) = [e for e in logs if e["event"] == "verdict_noncanonical"]
        assert (logged["producer"], logged["verdict_id"]) == (envelope["source"], "vrd-measure-1")

    async def test_a_raw_body_counts_under_producer_system(self, client):
        assert (await client.post("/verdicts", json=_no_subject())).status_code == 201
        (row,) = (await _counts(client))["producers"]
        assert row["producer"] == "nthlayer-respond"
        assert row["last_reason"] == "ValueError: Missing required field: 'subject'"

    @pytest.mark.parametrize("producer", [
        pytest.param(None, id="no-producer"),
        pytest.param("respond", id="not-a-mapping"),
        pytest.param({"system": ""}, id="empty-system"),
        pytest.param({"system": 7}, id="system-not-a-string"),
    ])
    async def test_no_usable_producer_counts_as_unknown(self, client, producer):
        body = _no_subject()
        if producer is None:
            del body["producer"]
        else:
            body["producer"] = producer
        assert (await client.post("/verdicts", json=body)).status_code == 201
        (row,) = (await _counts(client))["producers"]
        assert row["producer"] == "unknown"

    async def test_an_empty_envelope_source_falls_back_to_the_body(self, client):
        envelope = wrap_verdict(_no_subject("vrd-env-1"), component="respond")
        envelope["source"] = ""
        assert (await client.post("/verdicts", json=envelope)).status_code == 201
        (row,) = (await _counts(client))["producers"]
        assert row["producer"] == "nthlayer-respond"

    async def test_each_accepted_post_counts_a_repeat_included(self, client):
        body = _no_subject()
        assert (await client.post("/verdicts", json=body)).status_code == 201
        assert (await client.post("/verdicts", json=body)).status_code == 200
        (row,) = (await _counts(client))["producers"]
        assert row["count"] == 2
        assert row["first_seen"] <= row["last_seen"]

    async def test_a_refused_post_counts_nothing(self, client):
        body = _no_subject()
        assert (await client.post("/verdicts", json=body)).status_code == 201
        conflicting = {**body, "judgment": {"action": "reject", "confidence": 0.1}}
        assert (await client.post("/verdicts", json=conflicting)).status_code == 409
        missing = {k: v for k, v in _no_subject("vrd-raw-2").items() if k != "created_at"}
        assert (await client.post("/verdicts", json=missing)).status_code == 422
        (row,) = (await _counts(client))["producers"]
        assert row["count"] == 1

    async def test_a_new_release_counts_apart(self, client, monkeypatch):
        assert (await client.post("/verdicts", json=_no_subject("vrd-a"))).status_code == 201
        monkeypatch.setattr(store_module, "core_version", "99.0.0")
        assert (await client.post("/verdicts", json=_no_subject("vrd-b"))).status_code == 201
        rows = (await _counts(client))["producers"]
        assert sorted((r["core_version"], r["count"]) for r in rows) == sorted([
            ("99.0.0", 1), (__version__, 1)])

    async def test_long_producer_and_reason_are_cut(self, client):
        body = _no_subject(producer={"system": "p" * 1000})
        assert (await client.post("/verdicts", json=body)).status_code == 201
        (row,) = (await _counts(client))["producers"]
        assert row["producer"] == "p" * 256
        assert len(row["last_reason"]) <= 256

    async def test_a_long_reason_is_cut(self, client):
        # from_dict's own refusal, made long: "Unsupported schema version <v>".
        body = {**_canonical(), "version": "v" * 1000}
        assert (await client.post("/verdicts", json=body)).status_code == 201
        (row,) = (await _counts(client))["producers"]
        assert row["last_reason"].startswith("ValueError: Unsupported schema version")
        assert len(row["last_reason"]) == 256

    def test_a_later_post_moves_the_last_fields(self, store, monkeypatch):
        from nthlayer_core.store import Noncanonical

        first, later = utc_key("2026-12-23T10:00:00+00:00"), utc_key("2026-12-23T11:00:00+00:00")
        monkeypatch.setattr(store_module, "_now_key", lambda: first)
        store.put_verdict_once(_no_subject("vrd-1"), noncanonical=Noncanonical("p", "reason one"))
        monkeypatch.setattr(store_module, "_now_key", lambda: later)
        store.put_verdict_once(_no_subject("vrd-2"), noncanonical=Noncanonical("p", "reason two"))
        (row,) = store.noncanonical_counts()
        assert (row["count"], row["first_seen"], row["last_seen"]) == (2, first, later)
        assert (row["last_reason"], row["last_verdict_id"]) == ("reason two", "vrd-2")

    def test_counts_are_newest_first(self, store, monkeypatch):
        from nthlayer_core.store import Noncanonical

        for vid, producer, hour in (("vrd-1", "p-old", 9), ("vrd-2", "p-new", 11),
                                     ("vrd-3", "p-mid", 10)):
            at = utc_key(f"2026-12-23T{hour:02d}:00:00+00:00")
            monkeypatch.setattr(store_module, "_now_key", lambda at=at: at)
            store.put_verdict_once(_no_subject(vid), noncanonical=Noncanonical(producer, "r"))
        assert [r["producer"] for r in store.noncanonical_counts()] == ["p-new", "p-mid", "p-old"]

    def test_the_count_outlives_a_restart(self, store, tmp_path):
        from nthlayer_core.store import Noncanonical

        store.put_verdict_once(_no_subject(), noncanonical=Noncanonical("p", "r"))
        store.close()
        reopened = Store(tmp_path / "core.db")
        try:
            assert [r["count"] for r in reopened.noncanonical_counts()] == [1]
        finally:
            reopened.close()

    def test_the_count_survives_retention(self, store):
        from nthlayer_core.store import Noncanonical

        body = {**_no_subject(), "created_at": OLD}
        store.put_verdict_once(body, noncanonical=Noncanonical("p", "r"))
        assert store.run_retention()["verdicts"] == 1
        assert [r["count"] for r in store.noncanonical_counts()] == [1]

    def test_first_and_last_seen_are_core_utc_keys(self, store):
        from nthlayer_core.store import Noncanonical

        store.put_verdict_once(_no_subject(), noncanonical=Noncanonical("p", "r"))
        (row,) = store.noncanonical_counts()
        assert row["first_seen"] == utc_key(row["first_seen"])
