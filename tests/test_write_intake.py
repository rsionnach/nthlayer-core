"""What core accepts at intake, and how it says no [opensrm-22dt, opensrm-eq8w].

Fixtures come from the producers that send these bodies:

- verdicts: common's ``to_dict(create(...))``, which writes ``"type": null``
  when ``verdict_type`` is unset (the opensrm-22dt case), raw as bench sends
  it and wrapped as respond does (``wrap_verdict``);
- assessments: correlate's snapshot dict (``correlate/worker.py``), wrapped
  with ``wrap_assessment``;
- cases: respond's incident case (``respond/worker.py``
  ``_create_case_for_incident``).

The required fields refused when null are the ones the handlers list and the
tables hold NOT NULL.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.cloudevents import wrap_assessment, wrap_verdict
from nthlayer_common.verdicts.core import create
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_core import server, store as store_module
from nthlayer_core.server import app, set_store
from nthlayer_core.store import (
    PUT_CREATED,
    PUT_DUPLICATE,
    ChangeConflict,
    RecordConflict,
    Store,
    _case_creation,
)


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


def _verdict_without_type() -> dict:
    """common's create + to_dict with verdict_type left unset: ``type`` is None."""
    return to_dict(create(
        subject={"type": "agent_output", "ref": "case-1", "summary": "refund approved"},
        judgment={"action": "approve", "confidence": 0.9},
        producer={"system": "nthlayer-bench"},
    ))


def _correlate_assessment() -> dict:
    now = datetime.now(timezone.utc)
    return {
        "id": f"csn-payment-api-prod-{uuid.uuid4().hex[:8]}",
        "created_at": now.isoformat(),
        "kind": "correlation_snapshot",
        "service": "payment-api",
        "data": {"affected_services": []},
    }


def _respond_case(**overrides) -> dict:
    case = {
        "id": "case-inc-payment-api-1",
        "kind": "incident",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "underlying_verdict": "vrd-1",
        "service": "payment-api",
        # respond passes its environment, "production" unless the verdict
        # names one (correlate/worker.py, respond/worker.py:680).
        "blast_radius": "production",
        "has_active_incident": True,
        "briefing": "payment-api: availability breach",
    }
    case.update(overrides)
    return case


# -- opensrm-22dt: a null required field is a 422, not a 500 --


class TestNullRequiredVerdictField:
    async def test_commons_untyped_verdict_is_422(self, client, store):
        body = _verdict_without_type()
        assert body["type"] is None
        resp = await client.post("/verdicts", json=body)
        assert resp.status_code == 422
        assert resp.json() == {
            "error": "verdict_invalid", "detail": {"fields": ["type"]},
            "envelope_version": None,
        }
        assert store.get_verdict(body["id"]) is None

    async def test_wrapped_it_is_422_with_the_envelope_version(self, client):
        envelope = wrap_verdict(_verdict_without_type(), component="respond")
        resp = await client.post("/verdicts", json=envelope)
        assert resp.status_code == 422
        assert (resp.json()["error"], resp.json()["envelope_version"]) == (
            "verdict_invalid", "1.0")

    @pytest.mark.parametrize("field", ["id", "type", "created_at"])
    @pytest.mark.parametrize("value", [None, 7, ["x"]])
    async def test_any_required_field_null_or_not_a_string(self, client, field, value):
        body = {**_verdict_without_type(), "type": "action_request", field: value}
        resp = await client.post("/verdicts", json=body)
        assert resp.status_code == 422
        assert resp.json()["detail"]["fields"] == [field]


class TestNullRequiredAssessmentField:
    @pytest.mark.parametrize("field", ["id", "service", "kind", "created_at"])
    async def test_a_null_field_is_422(self, client, field):
        envelope = wrap_assessment({**_correlate_assessment(), field: None},
                                   component="correlate")
        resp = await client.post("/assessments", json=envelope)
        assert resp.status_code == 422
        assert resp.json()["error"] == "assessment_invalid"
        assert resp.json()["detail"]["fields"] == [field]

    async def test_correlates_snapshot_is_accepted(self, client):
        envelope = wrap_assessment(_correlate_assessment(), component="correlate")
        assert (await client.post("/assessments", json=envelope)).status_code == 201


# -- opensrm-eq8w item 4 (and 22dt for cases): case intake --


class TestCaseIntake:
    async def test_respond_case_is_accepted_and_repeats(self, client):
        case = _respond_case()
        assert (await client.post("/cases", json=case)).status_code == 201
        resp = await client.post("/cases", json=case)
        assert (resp.status_code, resp.json()["duplicate"]) == (200, True)

    @pytest.mark.parametrize("field", ["id", "kind", "created_at", "underlying_verdict"])
    async def test_a_null_required_field_is_missing(self, client, store, field):
        resp = await client.post("/cases", json=_respond_case(**{field: None}))
        assert resp.status_code == 422
        assert resp.json() == {"error": "missing_fields", "detail": {"fields": [field]}}

    @pytest.mark.parametrize("field", ["priority", "service", "briefing"])
    @pytest.mark.parametrize("value", [3, 1.5, True, {"text": "x"}])
    async def test_a_non_string_optional_field_is_case_invalid(
        self, client, store, field, value
    ):
        resp = await client.post("/cases", json=_respond_case(**{field: value}))
        assert resp.status_code == 422
        assert resp.json() == {"error": "case_invalid", "detail": {"fields": [field]}}
        assert store.get_case("case-inc-payment-api-1") is None

    @pytest.mark.parametrize("field", ["service", "briefing"])
    async def test_a_null_optional_field_is_accepted(self, client, field):
        assert (await client.post(
            "/cases", json=_respond_case(**{field: None}))).status_code == 201

    async def test_a_null_priority_is_derived(self, client):
        resp = await client.post("/cases", json=_respond_case(priority=None))
        assert resp.status_code == 201
        # respond's production + active incident (core's _PRIORITY_MAP)
        assert resp.json()["priority"] == "P0"


# -- opensrm-eq8w items 1-3: one set of intake helpers --


class TestSharedHelpers:
    def test_a_change_conflict_is_a_record_conflict(self):
        conflict = ChangeConflict("chg-1")
        assert isinstance(conflict, RecordConflict)
        assert (conflict.kind, conflict.record_id, conflict.change_id) == (
            "change", "chg-1", "chg-1")

    def test_put_change_answers_the_put_constants(self, store):
        from nthlayer_common.changes import change_to_dict, parse_change

        change = change_to_dict(parse_change({
            "id": "chg-1", "service": "payment-api", "environment": "prod",
            "change_type": "deploy",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
        }))
        first = {**change, "received_at": "2026-12-23T10:00:00+00:00"}
        retry = {**change, "received_at": "2026-12-23T10:05:00+00:00", "recorded_by": "w"}
        assert store.put_change(first) == PUT_CREATED
        assert store.put_change(retry) == PUT_DUPLICATE
        with pytest.raises(ChangeConflict):
            store.put_change({**first, "environment": "staging"})

    def test_case_creation_is_keyed_by_the_creation_fields(self):
        case = _respond_case(priority="P1")
        creation = _case_creation(case)
        assert tuple(creation) == store_module._CASE_CREATION_FIELDS
        assert creation["created_at"] == store_module._time_key(case["created_at"])
        without_optional = {k: v for k, v in case.items() if k not in ("service", "briefing")}
        assert _case_creation(without_optional)["service"] is None
        with pytest.raises(KeyError):
            _case_creation({k: v for k, v in case.items() if k != "kind"})

    def test_the_child_markers_are_the_stores(self):
        assert server.CHILD_TYPE is store_module.CHILD_TYPE == "outcome_resolution"
        assert server.CHILD_RELATION_KINDS is store_module.CHILD_RELATION_KINDS
        assert store_module.CHILD_RELATION_KINDS == {"outcome_of", "reverses"}


# -- opensrm-h45f: priority inputs are typed; a blank required field is missing --


class TestCasePriorityInputs:
    @pytest.mark.parametrize("value", [["prod"], {"env": "prod"}, 3, True])
    async def test_a_non_string_blast_radius_is_case_invalid(self, client, store, value):
        # A list or object used to reach _PRIORITY_MAP's key lookup and raise
        # TypeError (unhashable), answered 500.
        resp = await client.post("/cases", json=_respond_case(blast_radius=value))
        assert resp.status_code == 422
        assert resp.json() == {"error": "case_invalid", "detail": {"fields": ["blast_radius"]}}
        assert store.get_case("case-inc-payment-api-1") is None

    @pytest.mark.parametrize("value", ["yes", 1, 0, ["x"]])
    async def test_a_non_boolean_has_active_incident_is_case_invalid(
        self, client, store, value
    ):
        resp = await client.post("/cases", json=_respond_case(has_active_incident=value))
        assert resp.status_code == 422
        assert resp.json() == {
            "error": "case_invalid", "detail": {"fields": ["has_active_incident"]}}

    async def test_they_are_refused_even_with_an_explicit_priority(self, client):
        resp = await client.post("/cases", json=_respond_case(
            priority="P1", blast_radius=["prod"], has_active_incident="yes"))
        assert resp.status_code == 422
        assert resp.json()["detail"]["fields"] == ["blast_radius", "has_active_incident"]

    @pytest.mark.parametrize("field", ["blast_radius", "has_active_incident"])
    async def test_null_is_not_sent(self, client, field):
        resp = await client.post("/cases", json=_respond_case(**{field: None}))
        assert resp.status_code == 201
        # No blast_radius derives the default P3; no incident flag reads as
        # false, and production without an incident is P1 (_PRIORITY_MAP).
        assert resp.json()["priority"] == {"blast_radius": "P3",
                                           "has_active_incident": "P1"}[field]

    async def test_staging_with_an_incident_is_p1(self, client):
        resp = await client.post("/cases", json=_respond_case(blast_radius="staging"))
        assert resp.json()["priority"] == "P1"


_BLANKS = [pytest.param("", id="empty"), pytest.param("   ", id="spaces"),
           pytest.param("\t\n", id="whitespace")]


class TestBlankRequiredFields:
    @pytest.mark.parametrize("field", ["id", "type", "created_at"])
    @pytest.mark.parametrize("value", _BLANKS)
    async def test_a_blank_verdict_field_is_missing(self, client, store, field, value):
        body = {**_verdict_without_type(), "type": "action_request", field: value}
        resp = await client.post("/verdicts", json=body)
        assert resp.status_code == 422
        assert resp.json()["error"] == "verdict_invalid"
        assert resp.json()["detail"]["fields"] == [field]

    @pytest.mark.parametrize("field", ["id", "service", "kind", "created_at"])
    @pytest.mark.parametrize("value", _BLANKS)
    async def test_a_blank_assessment_field_is_missing(self, client, field, value):
        envelope = wrap_assessment({**_correlate_assessment(), field: value},
                                   component="correlate")
        resp = await client.post("/assessments", json=envelope)
        assert resp.status_code == 422
        assert resp.json()["error"] == "assessment_invalid"
        assert resp.json()["detail"]["fields"] == [field]

    @pytest.mark.parametrize("field", ["id", "kind", "created_at", "underlying_verdict"])
    @pytest.mark.parametrize("value", _BLANKS)
    async def test_a_blank_case_field_is_missing(self, client, store, field, value):
        resp = await client.post("/cases", json=_respond_case(**{field: value}))
        assert resp.status_code == 422
        assert resp.json() == {"error": "missing_fields", "detail": {"fields": [field]}}

    async def test_an_empty_id_leaves_no_row(self, client, store):
        assert (await client.post("/cases", json=_respond_case(id=""))).status_code == 422
        assert store.get_case("") is None

    async def test_a_padded_id_is_kept_as_sent(self, client, store):
        # Not blank, so accepted, and stored exactly as sent.
        resp = await client.post("/cases", json=_respond_case(id=" case-1 "))
        assert resp.status_code == 201
        assert store.get_case(" case-1 ") is not None
