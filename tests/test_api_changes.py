"""POST /changes and GET /changes (opensrm-l6qh.2).

The wire contract is the plan's (nthlayer/docs/superpowers/plans/
2026-12-10-change-ingestion.md, Task 4) and the spec's "Core: storage and
routes". Bodies are built as a sending tool would, raw or wrapped by
nthlayer-common's wrap_change, and queried through the published client's
parameter shape (service repeated once per entry).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
import structlog
from httpx import ASGITransport, AsyncClient
from nthlayer_common.changes import change_to_dict, parse_change
from nthlayer_common.cloudevents import wrap_change

from nthlayer_core.server import LIMIT_CAP, app, set_store
from nthlayer_core.store import Store

_RANGE = {"occurred_after": "2026-12-10T00:00:00Z", "occurred_before": "2026-12-11T00:00:00Z"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    set_store(s)
    yield s
    s.close()
    set_store(None)


@pytest.fixture
async def client(store):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _change(cid: str = "chg-1", **fields) -> dict:
    record = {
        "id": cid,
        "service": "checkout",
        "change_type": "deploy",
        "occurred_at": "2026-12-10T10:00:00Z",
    }
    record.update(fields)
    return record


async def _get(client, services=("checkout",), **params):
    query = [("service", s) for s in services]
    query += list({**_RANGE, **params}.items())
    return await client.get("/changes", params=query)


class TestPostChange:
    async def test_post_raw_change_201(self, client):
        resp = await client.post("/changes", json=_change(summary="checkout v2.14.0"))
        assert resp.status_code == 201
        assert resp.json() == {"id": "chg-1"}
        rows = (await _get(client)).json()["changes"]
        assert [r["id"] for r in rows] == ["chg-1"]
        assert rows[0]["summary"] == "checkout v2.14.0"
        assert rows[0]["environment"] == "production"

    async def test_post_envelope_change_201(self, client):
        envelope = wrap_change(change_to_dict(parse_change(_change())), component="ci")
        resp = await client.post("/changes", json=envelope)
        assert resp.status_code == 201
        assert resp.json() == {"id": "chg-1"}
        assert [r["id"] for r in (await _get(client)).json()["changes"]] == ["chg-1"]

    async def test_post_malformed_envelope_400(self, client):
        resp = await client.post("/changes", json={"specversion": "1.0", "data": _change()})
        assert resp.status_code == 400
        assert resp.json()["error"] == "envelope_invalid"

    async def test_post_same_change_twice_200_one_row(self, client, store):
        # Review Focus 2: a CI retry posts the same change again.
        first = await client.post("/changes", json=_change())
        again = await client.post("/changes", json=_change())
        assert first.status_code == 201
        assert again.status_code == 200
        assert again.json() == {"id": "chg-1", "duplicate": True}
        rows, _ = store.query_changes(
            services=["checkout"], **_RANGE, environment=None, limit=10, offset=0
        )
        assert len(rows) == 1

    async def test_same_instant_spelled_differently_is_a_duplicate(self, client):
        await client.post("/changes", json=_change(occurred_at="2026-12-10T10:00:00Z"))
        resp = await client.post("/changes", json=_change(occurred_at="2026-12-10T11:00:00+01:00"))
        assert resp.status_code == 200
        assert resp.json()["duplicate"] is True

    async def test_post_conflicting_change_409(self, client):
        await client.post("/changes", json=_change())
        resp = await client.post("/changes", json=_change(summary="something else"))
        assert resp.status_code == 409
        assert resp.json() == {"error": "change_conflict", "detail": {"id": "chg-1"}}

    async def test_conflict_logs_the_reused_id(self, client):
        """A 409 is a sender reusing an id for a different change: logged at
        info with the id, so an operator can find the sender [opensrm-8t9x]."""
        await client.post("/changes", json=_change())
        with structlog.testing.capture_logs() as logs:
            await client.post("/changes", json=_change(summary="something else"))
        assert logs == [{"event": "change_conflict", "log_level": "info", "change_id": "chg-1"}]

    async def test_new_change_and_retry_log_nothing(self, client):
        with structlog.testing.capture_logs() as logs:
            await client.post("/changes", json=_change())
            await client.post("/changes", json=_change())
        assert logs == []

    @pytest.mark.parametrize(
        ("body", "field"),
        [
            ({k: v for k, v in _change().items() if k != "occurred_at"}, "occurred_at"),
            (_change(change_type="rollout"), "change_type"),
            (_change(occurred_at="2026-12-10T10:00:00"), "occurred_at"),
            (_change(summary="s" * 501), "summary"),
            # opensrm-pmmz: a short ref or a ref with no name (AUTHORING §6.5
            # has only component:<namespace>/<name>) is refused, not stored.
            (_change(service="component:checkout"), "service"),
            (_change(service="component:default/"), "service"),
        ],
        ids=[
            "missing-occurred_at", "unknown-type", "naive-timestamp", "summary-501",
            "short-component-ref", "ref-without-name",
        ],
    )
    async def test_post_invalid_422_names_field(self, client, body, field):
        resp = await client.post("/changes", json=body)
        assert resp.status_code == 422
        payload = resp.json()
        assert payload["error"] == "change_invalid"
        assert payload["detail"]["field"] == field
        assert payload["envelope_version"] is None

    async def test_invalid_change_in_envelope_names_envelope_version(self, client):
        envelope = wrap_change(_change(change_type="rollout"))
        resp = await client.post("/changes", json=envelope)
        assert resp.status_code == 422
        assert resp.json()["detail"]["field"] == "change_type"
        assert resp.json()["envelope_version"] == "1.0"

    async def test_post_non_object_body_rejected(self, client):
        resp = await client.post("/changes", json=["not", "a", "change"])
        assert resp.status_code == 422
        assert resp.json()["error"] == "invalid_json"

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("id", "chg-\ud800"),
            ("service", "checkout\ud800"),
            ("environment", "prod\udfff"),
            ("summary", "deploy \ud800"),
            ("source", "ci\ud800"),
            ("details", {"note": "bad \ud800"}),
            ("details", {"bad \ud800 key": "v"}),
        ],
    )
    async def test_post_lone_surrogate_422_and_get_unharmed(self, client, field, value):
        # Lone surrogates are legal JSON escapes; sent as raw text so the
        # body carries the \\ud800 escape a real sender would.
        body = json.dumps(_change(**{field: value}))
        resp = await client.post("/changes", content=body, headers={"content-type": "application/json"})
        assert resp.status_code == 422
        assert resp.json()["error"] == "change_invalid"
        assert resp.json()["detail"]["field"] == field
        assert (await _get(client)).status_code == 200

    async def test_post_ignores_sender_received_at(self, client):
        before = datetime.now(timezone.utc)
        await client.post("/changes", json=_change(received_at="1999-01-01T00:00:00Z"))
        row = (await _get(client)).json()["changes"][0]
        received = datetime.fromisoformat(row["received_at"])
        assert received.tzinfo is not None
        assert before - timedelta(seconds=1) <= received <= datetime.now(timezone.utc)


class TestServiceRefs:
    """opensrm-pmmz: POST refuses a short component: ref; reads never fail on one."""

    async def test_refused_short_ref_is_not_stored(self, client):
        assert (await client.post("/changes", json=_change(service="component:checkout"))).status_code == 422
        for services in (("checkout",), ("component:checkout",)):
            resp = await _get(client, services=services)
            assert resp.status_code == 200
            assert resp.json()["changes"] == []

    async def test_full_ref_is_stored_and_found_by_bare_name(self, client):
        resp = await client.post("/changes", json=_change(service="component:default/checkout"))
        assert resp.status_code == 201
        found = (await _get(client, services=("checkout",))).json()["changes"]
        assert [c["id"] for c in found] == ["chg-1"]

    async def test_a_retry_of_a_short_ref_stored_before_the_refusal_is_refused(self, client, store):
        # parse_change runs before the duplicate check, so a sender retrying a
        # change core stored before opensrm-pmmz gets 422, not 200 duplicate.
        store.put_change({**_change(service="component:checkout"), "environment": "production",
                          "received_at": "2026-12-10T10:00:01+00:00"})
        resp = await client.post("/changes", json=_change(service="component:checkout"))
        assert resp.status_code == 422
        assert resp.json()["detail"]["field"] == "service"

    async def test_a_short_ref_stored_before_the_refusal_still_reads(self, client, store):
        # A row core accepted before opensrm-pmmz: the query filter
        # (normalize_service_ref, total) must not fail on it.
        store.put_change({**_change(service="component:checkout"), "environment": "production",
                          "received_at": "2026-12-10T10:00:01+00:00"})
        resp = await _get(client, services=("component:checkout",))
        assert resp.status_code == 200
        assert [c["id"] for c in resp.json()["changes"]] == ["chg-1"]


class TestGetChanges:
    @pytest.mark.parametrize("missing", ["service", "occurred_after", "occurred_before"])
    async def test_get_requires_service_and_range(self, client, missing):
        query = {"service": "checkout", **_RANGE}
        del query[missing]
        resp = await client.get("/changes", params=query)
        assert resp.status_code == 422
        assert resp.json()["error"] == "change_query_invalid"
        assert resp.json()["detail"]["param"] == missing

    @pytest.mark.parametrize("bound", ["occurred_after", "occurred_before"])
    @pytest.mark.parametrize(
        ("value", "message"),
        [
            ("2026-12-10T00:00:00", "timezone required"),
            ("yesterday", "not an ISO 8601 timestamp"),
            # 00:00 at +01:00 on 0001-01-01 is the day before UTC's year 1.
            ("0001-01-01T00:00:00+01:00", "out of range in UTC"),
        ],
    )
    async def test_get_rejects_bad_bounds(self, client, bound, value, message):
        """Bounds are validated by store.utc_key, the function the query
        normalises them with, so the handler cannot accept a bound the store
        then refuses as a 500 [opensrm-8t9x]."""
        resp = await _get(client, **{bound: value})
        assert resp.status_code == 422
        assert resp.json() == {
            "error": "change_query_invalid",
            "detail": {"param": bound, "message": message},
        }

    async def test_get_repeated_service_and_environment(self, client):
        await client.post("/changes", json=_change("a"))
        await client.post("/changes", json=_change("b", service="payments", occurred_at="2026-12-10T11:00:00Z"))
        await client.post("/changes", json=_change("c", service="ledger"))
        await client.post("/changes", json=_change("d", environment="staging"))
        body = (await _get(client, services=("checkout", "payments"), environment="production")).json()
        assert [r["id"] for r in body["changes"]] == ["b", "a"]
        assert body["truncated"] is False
        assert body["next_offset"] is None

    async def test_get_pages_with_next_offset(self, client):
        for i in range(5):
            await client.post("/changes", json=_change(f"chg-{i}"))
        first = (await _get(client, limit=2)).json()
        assert first["truncated"] is True
        assert first["next_offset"] == 2
        ids = [r["id"] for r in first["changes"]]
        offset = first["next_offset"]
        while offset is not None:
            page = (await _get(client, limit=2, offset=offset)).json()
            ids += [r["id"] for r in page["changes"]]
            offset = page["next_offset"]
        assert ids == [f"chg-{i}" for i in range(5)]

    async def test_get_truncated_against_capped_limit(self, client, store):
        start = datetime(2026, 12, 10, tzinfo=timezone.utc)
        for i in range(LIMIT_CAP + 1):
            record = change_to_dict(parse_change(_change(
                f"chg-{i:04d}", occurred_at=(start + timedelta(seconds=i)).isoformat()
            )))
            record["received_at"] = "2026-12-10T12:00:00+00:00"
            store.put_change(record)
        body = (await _get(client, limit=5000)).json()
        assert len(body["changes"]) == LIMIT_CAP == 1000
        assert body["truncated"] is True
        assert body["next_offset"] == 1000

    async def test_get_rejects_empty_environment(self, client):
        resp = await _get(client, environment="")
        assert resp.status_code == 422
        assert resp.json()["detail"]["param"] == "environment"

    @pytest.mark.parametrize("limit", [0, -1])
    async def test_get_rejects_limit_below_one(self, client, limit):
        await client.post("/changes", json=_change())
        resp = await _get(client, limit=limit)
        assert resp.status_code == 422
        assert resp.json()["error"] == "invalid_parameter"

    @pytest.mark.parametrize("offset", [-1, 2**63])
    async def test_get_rejects_offset_out_of_range(self, client, offset):
        resp = await _get(client, offset=offset)
        assert resp.status_code == 422
        assert resp.json()["error"] == "invalid_parameter"

    async def test_get_accepts_largest_offset(self, client):
        resp = await _get(client, offset=2**63 - 1)
        assert resp.status_code == 200
        assert resp.json() == {"changes": [], "truncated": False, "next_offset": None}
