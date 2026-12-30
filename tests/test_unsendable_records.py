"""A record no JSON response can carry is refused at intake, and one an older
core stored costs a read only itself [opensrm-68mwp, opensrm-3avki,
opensrm-hcmaa].

What makes a record unsendable comes from the encoder, not from core's check.
Starlette's JSONResponse renders with ``json.dumps(ensure_ascii=False,
allow_nan=False).encode("utf-8")``, so it raises for:

- NaN and the infinities, which RFC 8259 section 6 has no form for. Python's
  parser reads the words, and reads a number past the float range (1e999) as
  infinity;
- a lone surrogate, which RFC 8259 section 8.2 lets a text escape but UTF-8
  (RFC 3629 section 3) cannot encode;
- nesting past the interpreter's recursion limit, which differs between Python
  versions, so core sets its own: 512, as for a component state.

``TestTheseBodiesAreUnsendable`` holds the first two kinds to that; the
too-deep cases rest on core's own 512. Bodies are sent as raw text because httpx
will not encode them. Rows an older core stored are written with
``Store.put_verdict`` and ``put_assessment``, which insert the row that core
5.7.0's routes did (``put_verdict_once``, ``put_assessment_once``) from a parsed
body they had not checked.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from nthlayer_common.verdicts.models import (
    Judgment, Outcome, Producer, Relation, Subject, Verdict,
)
from nthlayer_common.verdicts.serialise import to_dict
from starlette.responses import JSONResponse
from structlog.testing import capture_logs

from nthlayer_core.server import app, set_store
from nthlayer_core.store import Store

T0 = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
MAX_DEPTH = 512


def _arrays(levels: int) -> str:
    return "[" * levels + "]" * levels


def _objects(levels: int) -> str:
    return '{"a":' * (levels - 1) + "{}" + "}" * (levels - 1)


# JSON text for one field's value. The record is level 1, so a value of 512
# levels makes a record of 513.
NOT_JSON = [
    pytest.param("NaN", id="nan"),
    pytest.param('{"slo": [1, NaN]}', id="nan-inside"),
    pytest.param("-Infinity", id="minus-infinity"),
    pytest.param("1e999", id="past-the-float-range"),
    pytest.param(r'"\ud800"', id="lone-surrogate"),
    pytest.param(r'{"\udfff": 1}', id="lone-surrogate-key"),
]
UNSENDABLE = [
    *NOT_JSON,
    pytest.param(_arrays(MAX_DEPTH), id="arrays-too-deep"),
    pytest.param(_objects(MAX_DEPTH), id="objects-too-deep"),
]
assert len(UNSENDABLE) == 8
SENDABLE = [
    pytest.param(r'"😀 NaN Infinity"', id="surrogate-pair-and-words"),
    pytest.param("1e308", id="large-float"),
    pytest.param(_arrays(MAX_DEPTH - 1), id="arrays-at-the-limit"),
    pytest.param(_objects(MAX_DEPTH - 1), id="objects-at-the-limit"),
    pytest.param("[" + ",".join(["[]"] * 600) + "]", id="wide-not-deep"),
]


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


def _at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _verdict(vid: str, *, at: datetime = T0, relations=(), outcome=None, **extra) -> dict:
    return {**to_dict(Verdict(
        id=vid, version=1, timestamp=at,
        producer=Producer(system="respond"),
        subject=Subject(type="triage", ref="checkout", summary="error rate up",
                        service="checkout"),
        judgment=Judgment(action="flag", confidence=0.9),
        outcome=outcome or Outcome(status="pending"),
        verdict_type="triage", service="checkout", relations=list(relations),
    )), **extra}


def _snapshot(aid: str, *, at: datetime = T0, **extra) -> dict:
    return {"id": aid, "service": "checkout", "kind": "correlation_snapshot",
            "created_at": at.isoformat(), "data": {"parent_ids": []}, **extra}


def _case(cid: str) -> dict:
    return {"id": cid, "kind": "incident", "created_at": T0.isoformat(),
            "underlying_verdict": "v1", "service": "checkout"}


def _with(record: dict, field: str, value: str) -> str:
    """``record`` as JSON text, with ``field`` holding ``value`` verbatim."""
    fields = [f"{json.dumps(k)}: {json.dumps(v)}" for k, v in record.items() if k != field]
    return "{" + ", ".join([*fields, f'"{field}": {value}']) + "}"


async def _send(client, method: str, path: str, text: str):
    return await client.request(
        method, path, content=text, headers={"content-type": "application/json"})


class TestTheseBodiesAreUnsendable:
    """The fixtures against the parser and the encoder, not core's check."""

    @pytest.mark.parametrize("value", NOT_JSON)
    def test_python_parses_it_and_no_response_can_carry_it(self, value):
        parsed = json.loads(value)
        with pytest.raises(ValueError):
            JSONResponse(parsed)

    @pytest.mark.parametrize("value", SENDABLE)
    def test_a_response_can_carry_these(self, value):
        assert json.loads(JSONResponse(json.loads(value)).body) == json.loads(value)


INTAKE = [
    pytest.param("/verdicts", _verdict("r1"), "verdict_invalid", id="verdict"),
    pytest.param("/assessments", _snapshot("r1"), "assessment_invalid", id="assessment"),
]


class TestRecordIntake:
    @pytest.mark.parametrize("value", UNSENDABLE)
    @pytest.mark.parametrize(("path", "record", "code"), INTAKE)
    async def test_it_is_refused_by_field_and_not_stored(
            self, client, store, path, record, code, value):
        resp = await _send(client, "POST", path, _with(record, "data", value))
        body = resp.json()
        assert (resp.status_code, body["error"], body["envelope_version"]) == (422, code, None)
        assert body["detail"]["fields"] == ["data"]
        assert body["detail"]["message"].startswith("data")
        assert (await client.get(f"{path}/r1")).status_code == 404
        assert store.last_seq() == 0

    @pytest.mark.parametrize(("path", "record", "code"), INTAKE)
    async def test_so_is_one_in_an_envelope(self, client, path, record, code):
        inner = _with(record, "data", "NaN")
        resp = await _send(client, "POST", path, (
            '{"specversion": "1.0", "type": "t", "source": "respond", "id": "e1", '
            f'"data": {inner}}}'))
        body = resp.json()
        assert (resp.status_code, body["error"], body["envelope_version"]) == (422, code, "1.0")
        assert body["detail"]["fields"] == ["data"]

    @pytest.mark.parametrize("value", SENDABLE)
    @pytest.mark.parametrize(("path", "record", "code"), INTAKE)
    async def test_what_can_be_sent_is_stored_and_every_read_returns_it(
            self, client, path, record, code, value):
        assert (await _send(client, "POST", path, _with(record, "data", value))
                ).status_code == 201
        by_id = await client.get(f"{path}/r1")
        assert (by_id.status_code, by_id.json()["data"]) == (200, json.loads(value))
        assert [r["data"] for r in (await client.get(path)).json()] == [json.loads(value)]
        feed = (await client.get("/events?include=record")).json()["events"]
        assert [r["record"]["data"] for r in feed] == [json.loads(value)]

    @pytest.mark.parametrize(("path", "record", "code"), INTAKE)
    async def test_an_id_that_is_not_unicode_is_422_not_500(self, client, path, record, code):
        resp = await _send(client, "POST", path, _with(record, "id", r'"\ud800"'))
        assert (resp.status_code, resp.json()["detail"]["fields"]) == (422, ["id"])

    async def test_a_field_name_that_is_not_unicode_is_named_escaped(self, client):
        resp = await _send(client, "POST", "/assessments",
                           _with(_snapshot("a1"), r"x\ud800", "1"))
        assert (resp.status_code, resp.json()["detail"]["fields"]) == (422, ["x\\ud800"])

    @pytest.mark.parametrize("levels", [900, 5000, 9000, 200_000])
    async def test_any_depth_past_the_limit_is_422(self, client, store, levels):
        """Whether Python's parser gives up first (invalid_json) or core's
        limit does depends on the Python version; neither is a 500."""
        resp = await _send(client, "POST", "/assessments",
                           _with(_snapshot("a1"), "data", _arrays(levels)))
        assert resp.status_code == 422
        assert resp.json()["error"] in ("assessment_invalid", "invalid_json")
        assert store.last_seq() == 0

    @pytest.mark.parametrize(("value", "why"), [
        pytest.param(r'{"x": "\ud800"}', "details: not valid Unicode", id="lone-surrogate"),
        pytest.param(_objects(MAX_DEPTH), "details is nested deeper than 512 levels",
                     id="too-deep"),
    ])
    async def test_a_change_says_the_field_and_why(self, client, value, why):
        """common's parse_change refuses NaN itself; these two reach core's check."""
        change = {"id": "c1", "service": "checkout", "environment": "prod",
                  "change_type": "deploy", "occurred_at": T0.isoformat()}
        resp = await _send(client, "POST", "/changes", _with(change, "details", value))
        assert (resp.status_code, resp.json()) == (422, {
            "error": "change_invalid", "envelope_version": None,
            "detail": {"field": "details", "message": why}})

    @pytest.mark.parametrize("path", ["/verdicts", "/assessments", "/changes"])
    @pytest.mark.parametrize("attr", ["specversion", "source", "ext"])
    @pytest.mark.parametrize("value", UNSENDABLE)
    async def test_an_envelope_attribute_is_envelope_invalid(
            self, client, store, path, attr, value):
        """CloudEvents v1.0.2 "Type System" has no such attribute value: a
        String excludes unpaired surrogates, and there is no float or array."""
        envelope = {"specversion": "1.0", "type": "t", "source": "s", "id": "e1",
                    "data": {**_verdict("r1"), **_snapshot("r1")}}
        resp = await _send(client, "POST", path, _with(envelope, attr, value))
        body = resp.json()
        assert (resp.status_code, body["error"], body["envelope_version"]) == (
            400, "envelope_invalid", None)
        assert body["detail"].startswith(attr) and body["detail"] != attr
        assert store.last_seq() == 0


class TestCaseIntake:
    @pytest.mark.parametrize("field", ["id", "kind", "underlying_verdict", "service",
                                       "briefing", "priority", "state"])
    async def test_text_that_is_not_unicode_is_case_invalid(self, client, field):
        resp = await _send(client, "POST", "/cases", _with(_case("c1"), field, r'"\ud800"'))
        body = resp.json()
        assert (resp.status_code, body) == (422, {"error": "case_invalid", "detail": {
            "fields": [field], "message": f"{field}: not valid Unicode"}})
        assert (await client.get("/cases")).json() == []

    async def test_one_with_an_emoji_is_stored(self, client):
        resp = await _send(client, "POST", "/cases",
                           _with(_case("c1"), "briefing", r'"😀"'))
        assert resp.status_code == 201
        assert (await client.get("/cases/c1")).json()["briefing"] == "\U0001f600"


FREEZE = {"name": "f1", "declared_by": "ops", "declared_at": T0.isoformat(),
          "active_from": "2026-01-01T00:00:00+00:00",
          "active_until": "2099-01-01T00:00:00+00:00"}
OVERRIDE = {"decision_id": "v1", "service": "checkout", "corrected_action": "reject",
            "reviewer": "op", "timestamp": T0.isoformat()}
OTHER_ROUTES = [
    pytest.param("POST", "/verdicts/v1/outcome", {}, "resolution", id="outcome"),
    pytest.param("POST", "/verdicts/v1/override", OVERRIDE, "reason", id="override"),
    pytest.param("POST", "/change-freezes", FREEZE, "reason", id="freeze"),
    pytest.param("PUT", "/change-freezes/f0/lift", {}, "lifted_by", id="freeze-lift"),
    pytest.param("POST", "/heartbeats", {"component": "correlate", "instance_id": "i1"},
                 "state", id="heartbeat"),
    pytest.param("POST", "/suppressions",
                 {"component": "respond", "suppressed_verdict_id": "v1"},
                 "reason", id="suppression"),
    pytest.param("POST", "/leases/n1", {"ttl_seconds": 30}, "holder", id="lease"),
    pytest.param("PUT", "/cases/c1/lease", {"lease_seconds": 30}, "holder", id="case-lease"),
    pytest.param("PUT", "/cases/c1/resolve", {}, "resolution_id", id="case-resolve"),
]


class TestEveryOtherBody:
    """Each of these is stored too: an outcome is read back on the verdict it
    resolves, a heartbeat's state and a freeze in their lists."""

    @pytest.mark.parametrize("value", UNSENDABLE)
    @pytest.mark.parametrize(("method", "path", "rest", "field"), OTHER_ROUTES)
    async def test_it_is_not_json_core_takes(self, client, store, method, path, rest, field,
                                             value):
        store.put_verdict(_verdict("v1"))
        store.put_case({**_case("c1"), "priority": "P1"})
        store.put_change_freeze({**FREEZE, "name": "f0"})
        resp = await _send(client, method, path, _with(rest, field, value))
        body = resp.json()
        assert (resp.status_code, body["error"], body["detail"]["fields"]) == (
            422, "invalid_json", [field])
        assert body["detail"]["message"].startswith(field)
        assert store.last_seq() == 2  # nothing past the two rows above
        for read in ("/verdicts", "/cases", "/heartbeats", "/change-freezes", "/suppressions"):
            assert (await client.get(read)).status_code == 200

    async def test_an_outcome_that_can_be_sent_is_recorded(self, client, store):
        store.put_verdict(_verdict("v1"))
        resp = await _send(client, "POST", "/verdicts/v1/outcome",
                           _with({}, "resolution", r'"😀"'))
        assert resp.status_code == 201
        assert (await client.get("/verdicts/v1")).json()["outcome"]["resolution"] == "\U0001f600"


# What an older core could have stored, as the parsed value it held.
STORED_NOT_JSON = [
    pytest.param(float("nan"), id="nan"),
    pytest.param([float("-inf")], id="infinity"),
    pytest.param("\ud800", id="lone-surrogate"),
]
STORED = [
    *STORED_NOT_JSON,
    pytest.param(json.loads(_arrays(MAX_DEPTH)), id="too-deep"),
]
assert len(STORED) == 4


def _unsendable_logs(logs) -> list[tuple]:
    return [(e["kind"], e["ids"]) for e in logs if e["event"] == "core_records_unsendable"]


class TestStoredRowsInLists:
    @pytest.mark.parametrize("bad", STORED)
    async def test_an_assessment_list_leaves_it_out_and_says_so(self, client, store, bad):
        store.put_assessment(_snapshot("a1", at=_at(1)))
        store.put_assessment(_snapshot("a2", at=_at(2), data={"x": bad}))
        store.put_assessment(_snapshot("a3", at=_at(3)))
        with capture_logs() as logs:
            resp = await client.get("/assessments")
        assert (resp.status_code, [r["id"] for r in resp.json()]) == (200, ["a3", "a1"])
        assert _unsendable_logs(logs) == [("assessment", ["a2"])]

    @pytest.mark.parametrize("bad", STORED)
    @pytest.mark.parametrize(("order", "ids"), [("asc", ["v1", "v3"]), ("desc", ["v3", "v1"])])
    async def test_a_verdict_list_does_too(self, client, store, bad, order, ids):
        store.put_verdict(_verdict("v1", at=_at(1)))
        store.put_verdict(_verdict("v2", at=_at(2), metadata={"x": bad}))
        store.put_verdict(_verdict("v3", at=_at(3)))
        with capture_logs() as logs:
            resp = await client.get(f"/verdicts?order={order}")
        assert (resp.status_code, [r["id"] for r in resp.json()]) == (200, ids)
        assert resp.headers["X-Verdict-Order"] == order
        assert _unsendable_logs(logs) == [("verdict", ["v2"])]

    @pytest.mark.parametrize("path", ["/verdicts?order=asc&limit=3", "/assessments?limit=3"])
    async def test_a_page_is_filled_past_them(self, client, store, path):
        """learn (learn/worker.py) and bench (sre/track_record.py) read a page
        shorter than the limit as the last one."""
        kinds = {"verdicts": (store.put_verdict, _verdict),
                 "assessments": (store.put_assessment, _snapshot)}
        put, record = kinds[path[1:].split("?")[0]]
        for i in range(20):
            put(record(f"bad{i:02}", at=_at(100 + i), x=float("nan")))
        for i in range(4):
            put(record(f"old{i}", at=_at(i)))
            put(record(f"new{i}", at=_at(200 + i)))
        resp = await client.get(path)
        assert [r["id"] for r in resp.json()] == (
            ["old0", "old1", "old2"] if "asc" in path else ["new3", "new2", "new1"])
        resp = await client.get(path.replace("limit=3", "limit=6"))
        assert [r["id"] for r in resp.json()] == (
            ["old0", "old1", "old2", "old3", "new0", "new1"] if "asc" in path
            else ["new3", "new2", "new1", "new0", "old3", "old2"])
        resp = await client.get(path.replace("limit=3", "limit=100"))
        assert len(resp.json()) == 8

    async def test_a_store_of_nothing_else_is_an_empty_list(self, client, store):
        for i in range(5):
            store.put_assessment(_snapshot(f"a{i}", at=_at(i), x=float("nan")))
        resp = await client.get("/assessments?limit=2")
        assert (resp.status_code, resp.json()) == (200, [])

    async def test_no_warning_when_nothing_is_left_out(self, client, store):
        store.put_assessment(_snapshot("a1", data={"text": "NaN \U0001f600"}))
        with capture_logs() as logs:
            assert len((await client.get("/assessments")).json()) == 1
        assert _unsendable_logs(logs) == []

    async def test_one_warning_however_many_naming_ten(self, client, store):
        for i in range(12):
            store.put_assessment(_snapshot(f"a{i:02}", at=_at(-i), x=float("nan")))
        with capture_logs() as logs:
            assert (await client.get("/assessments")).json() == []
        (line,) = [e for e in logs if e["event"] == "core_records_unsendable"]
        assert (line["count"], line["ids"]) == (12, [f"a{i:02}" for i in range(10)])

    async def test_lists_with_nothing_to_leave_out_do_not_warn(self, client, store):
        store.put_verdict(_verdict("root"))
        store.put_verdict(_verdict("leaf", parent_ids=["root"], type="action_request"))
        with capture_logs() as logs:
            assert len((await client.get("/verdicts/leaf/ancestors")).json()) == 1
            assert (await client.get("/monitoring/stuck-action-requests")).status_code == 200
        assert _unsendable_logs(logs) == []

    async def test_filters_combine(self, client, store):
        store.put_assessment(_snapshot("a1"))
        store.put_assessment(_snapshot("a2", kind="slo_status"))
        store.put_assessment(_snapshot("a3", service="search"))
        resp = await client.get("/assessments?service=checkout&kind=correlation_snapshot")
        assert [r["id"] for r in resp.json()] == ["a1"]

    @pytest.mark.parametrize("path", ["/verdicts", "/assessments"])
    async def test_a_page_is_100_by_default(self, client, store, path):
        put, record = ((store.put_verdict, _verdict) if path == "/verdicts"
                       else (store.put_assessment, _snapshot))
        for i in range(101):
            put(record(f"r{i}", at=_at(i)))
        assert len((await client.get(path)).json()) == 100

    @pytest.mark.parametrize("bad", STORED)
    async def test_lineage_and_stuck_requests(self, client, store, bad):
        store.put_verdict(_verdict("root", at=_at(1)))
        store.put_verdict(_verdict("mid", at=_at(2), parent_ids=["root"], x=bad))
        store.put_verdict(_verdict("leaf", at=_at(3), parent_ids=["mid"]))
        with capture_logs() as logs:
            up = await client.get("/verdicts/leaf/ancestors")
        assert _unsendable_logs(logs) == [("verdict", ["mid"])]
        assert (up.status_code, [r["id"] for r in up.json()]) == (200, ["root"])
        up = await client.get("/verdicts/leaf/ancestors?max_hops=1")
        assert (up.status_code, up.json()) == (200, [])
        down = await client.get("/verdicts/root/descendants")
        assert (down.status_code, [r["id"] for r in down.json()]) == (200, ["leaf"])
        old = datetime(2026, 1, 1, tzinfo=timezone.utc)
        store.put_verdict(_verdict("s1", at=old, type="action_request"))
        store.put_verdict(_verdict("s2", at=old, type="action_request", x=bad))
        with capture_logs() as logs:
            stuck = await client.get("/monitoring/stuck-action-requests")
        assert _unsendable_logs(logs) == [("verdict", ["s2"])]
        assert (stuck.status_code, [r["id"] for r in stuck.json()["stuck"]]) == (200, ["s1"])
        assert "derived" not in stuck.json()["stuck"][0]  # the stored record, as ever

    @pytest.mark.parametrize("bad", STORED)
    async def test_a_verdict_whose_outcome_cannot_be_sent(self, client, store, bad):
        """Its outcome in effect cannot be told, so it is left out like one
        that is itself unsendable, never shown with an outcome that is not in
        effect."""
        store.put_verdict(_verdict("v1", at=_at(1)))
        store.put_verdict(_verdict("v2", at=_at(2)))
        child = _verdict("out-v1", at=_at(3), outcome=Outcome(status="confirmed"),
                         relations=[Relation(kind="outcome_of", id="v1", target_kind="verdict")])
        child["outcome"]["resolution"] = bad
        store.put_verdict(child)
        with capture_logs() as logs:
            resp = await client.get("/verdicts")
        assert (resp.status_code, [r["id"] for r in resp.json()]) == (200, ["v2"])
        assert _unsendable_logs(logs) == [("verdict", ["out-v1", "v1"])]


    async def test_only_the_outcome_in_effect_matters(self, client, store):
        """An older child that cannot be sent, or one whose bad field is not
        its outcome, says nothing false about the verdict: it stays."""
        def child(cid, target, minutes, status="confirmed", **extra):
            return _verdict(cid, at=_at(minutes), outcome=Outcome(status=status), relations=[
                Relation(kind="outcome_of", id=target, target_kind="verdict")], **extra)

        store.put_verdict(_verdict("v1", at=_at(1)))
        bad = child("out-v1", "v1", 3)
        bad["outcome"]["resolution"] = float("nan")
        store.put_verdict(bad)
        store.put_verdict(child("later-v1", "v1", 4, status="overridden"))
        store.put_verdict(_verdict("v2", at=_at(2)))
        store.put_verdict(child("out-v2", "v2", 5, metadata={"x": float("nan")}))
        rows = {r["id"]: r for r in (await client.get("/verdicts")).json()}
        assert set(rows) == {"v1", "later-v1", "v2"}
        assert (rows["v1"]["outcome"]["status"], rows["v1"]["derived"]["outcome_in_effect_id"]
                ) == ("overridden", "later-v1")
        assert rows["v2"]["outcome"]["status"] == "confirmed"

    async def test_a_child_too_deep_to_read_at_all(self, client, store):
        """9990 levels, about the deepest a core on Python 3.12 took
        (opensrm-hcmaa); one on 3.11 cannot parse it."""
        store.put_verdict(_verdict("v1", at=_at(1)))
        store.put_verdict(_verdict("v2", at=_at(2)))
        store.put_verdict(_verdict("out-v1", at=_at(3), relations=[
            Relation(kind="outcome_of", id="v1", target_kind="verdict")]))
        with store.write_transaction() as conn:
            conn.execute("UPDATE verdicts SET content = ? WHERE id = 'out-v1'",
                         (_with(_verdict("out-v1"), "x", _arrays(9990)),))
        with capture_logs() as logs:
            store.query_verdicts()
        ((kind, ids),) = _unsendable_logs(logs)
        assert (kind, sorted(ids)) == ("verdict", ["out-v1", "v1"])
        resp = await client.get("/verdicts")
        assert (resp.status_code, [r["id"] for r in resp.json()]) == (200, ["v2"])
        with capture_logs() as logs:
            assert (await client.get("/verdicts/v1")).status_code == 500
        assert [(e["handler"], e["exc_type"]) for e in logs
                if e["event"] == "core_store_error"] == [("get_verdict", "RecursionError")]


    @pytest.mark.parametrize("bad", STORED)
    async def test_an_outcome_that_replaces_a_bad_one_brings_it_back(self, client, store, bad):
        """What a read returns is judged, not the stored outcome it replaces."""
        verdict = _verdict("v1", at=_at(1))
        verdict["outcome"]["resolution"] = bad
        store.put_verdict(verdict)
        assert (await client.get("/verdicts")).json() == []
        assert (await client.post("/verdicts/v1/outcome", json={})).status_code == 201
        rows = {r["id"]: r for r in (await client.get("/verdicts")).json()}
        assert set(rows) == {"v1", "out-v1"}
        assert rows["v1"] == (await client.get("/verdicts/v1")).json()
        feed = (await client.get("/events?include=record")).json()["events"]
        assert [r["record"]["id"] for r in feed] == ["v1", "out-v1"]

    @pytest.mark.parametrize("bad", STORED)
    async def test_an_override_does_not_copy_a_bad_resolution(self, client, store, bad):
        verdict = _verdict("v1", at=_at(1))
        verdict["outcome"]["resolution"] = bad
        store.put_verdict(verdict)
        assert (await client.post("/verdicts/v1/override", json=OVERRIDE)).status_code == 200
        rows = {r["id"]: r for r in (await client.get("/verdicts")).json()}
        assert set(rows) == {"v1", "override-v1"}
        assert (rows["v1"]["outcome"]["status"], rows["v1"]["outcome"].get("resolution")) == (
            "overridden", None)

    @pytest.mark.parametrize("field", ["service", "chain_depth"])
    async def test_nor_does_a_child_copy_a_bad_service_or_depth(self, client, store, field):
        store.put_verdict({**_verdict("v1"), field: float("nan")})
        assert (await client.post("/verdicts/v1/outcome", json={})).status_code == 201
        resp = await client.get("/verdicts/out-v1")
        assert resp.status_code == 200
        assert resp.json().get(field) == {"service": None, "chain_depth": 1}[field]

    @pytest.mark.parametrize(("levels", "kept"), [(256, True), (257, False), (500, False)])
    async def test_an_override_copies_a_resolution_up_to_256_levels(
            self, client, levels, kept):
        """Past about 480 levels common's to_dict cannot build the child."""
        verdict = _verdict("v1")
        verdict["outcome"]["resolution"] = json.loads(_arrays(levels))
        assert (await client.post("/verdicts", json=verdict)).status_code == 201
        assert (await client.post("/verdicts/v1/override", json=OVERRIDE)).status_code == 200
        child = (await client.get("/verdicts/override-v1")).json()
        assert child["outcome"].get("resolution") == (json.loads(_arrays(levels)) if kept else None)

    @pytest.mark.parametrize("field", ["outcome_status", "resolution", "reasoning"])
    @pytest.mark.parametrize(("levels", "status"), [(256, 201), (257, 422), (511, 422)])
    async def test_an_outcome_takes_a_value_up_to_256_levels(
            self, client, store, field, levels, status):
        store.put_verdict(_verdict("v1"))
        resp = await client.post("/verdicts/v1/outcome", json={field: json.loads(_arrays(levels))})
        assert resp.status_code == status
        if status == 422:
            assert resp.json() == {"error": "invalid_json", "detail": {
                "fields": [field], "message": f"{field} is nested deeper than 256 levels"}}
            assert store.last_seq() == 1

    @pytest.mark.parametrize(
        "field", ["corrected_action", "reviewer", "reason", "source_system"])
    @pytest.mark.parametrize(("levels", "status"), [(256, 200), (257, 422), (511, 422)])
    async def test_an_override_takes_a_value_up_to_256_levels(
            self, client, store, field, levels, status):
        store.put_verdict(_verdict("v1"))
        resp = await client.post(
            "/verdicts/v1/override", json={**OVERRIDE, field: json.loads(_arrays(levels))})
        assert resp.status_code == status
        if status == 422:
            assert resp.json() == {"error": "invalid_json", "detail": {
                "fields": [field], "message": f"{field} is nested deeper than 256 levels"}}
            assert store.last_seq() == 1

    async def test_a_child_keeps_the_good_ones(self, client, store):
        store.put_verdict({**_verdict("v1", outcome=Outcome(status="pending", resolution="r")),
                           "chain_depth": 2})
        assert (await client.post("/verdicts/v1/override", json=OVERRIDE)).status_code == 200
        child = (await client.get("/verdicts/override-v1")).json()
        assert (child["service"], child["chain_depth"], child["outcome"]["resolution"]) == (
            "checkout", 3, "r")


class TestNegativeLimit:
    """SQLite's LIMIT -1 is no limit; only a Python caller can ask for it."""

    @pytest.mark.parametrize("bad", [False, True])
    def test_every_sendable_row(self, store, bad):
        for n in (1, 2, 3):
            store.put_verdict(_verdict(f"v{n}", at=_at(n)))
            store.put_assessment(_snapshot(f"a{n}", at=_at(n)))
        if bad:
            store.put_verdict({**_verdict("bad"), "x": float("nan")})
        assert {v["id"] for v in store.query_verdicts(limit=-1)} == {"v1", "v2", "v3"}
        assert len(store.query_assessments(limit=-1)) == 3


class TestStoredRowsById:
    @pytest.mark.parametrize("bad", STORED_NOT_JSON)
    async def test_a_verdict_is_core_s_own_500(self, client, store, bad):
        store.put_verdict(_verdict("v1", x=bad))
        with capture_logs() as logs:
            resp = await client.get("/verdicts/v1")
        assert (resp.status_code, resp.json()["error"]) == (500, "internal_error")
        assert [(e["handler"], e["verdict_id"]) for e in logs
                if e["event"] == "core_store_error"] == [("get_verdict", "v1")]


    async def test_an_unknown_verdict_is_404(self, client):
        resp = await client.get("/verdicts/nope")
        assert (resp.status_code, resp.json()) == (
            404, {"error": "not_found", "detail": {"id": "nope"}})


class TestStoredRowsInTheFeed:
    async def test_a_page_of_one_and_the_default_page(self, client, store):
        for i in range(101):
            store.put_assessment(_snapshot(f"a{i}"))
        one = (await client.get("/events?include=record&limit=1")).json()
        assert ([r["record"]["id"] for r in one["events"]], one["next"]) == (["a0"], 1)
        assert len((await client.get("/events?include=record")).json()["events"]) == 100

    @pytest.mark.parametrize("bad", STORED)
    async def test_the_row_stays_and_its_record_is_null(self, client, store, bad):
        store.put_assessment(_snapshot("a1", data={"x": bad}))
        store.put_verdict(_verdict("v1", x=bad))
        store.put_assessment(_snapshot("a2"))
        with capture_logs() as logs:
            resp = await client.get("/events?include=record")
        rows = resp.json()["events"]
        assert resp.status_code == 200
        assert [(r["seq"], r["id"], r["record"] and r["record"]["id"]) for r in rows] == [
            (1, "a1", None), (2, "v1", None), (3, "a2", "a2")]
        assert [(e["seq"], e["kind"], e["id"]) for e in logs
                if e["event"] == "core_feed_record_unsendable"] == [
            (1, "assessment", "a1"), (2, "verdict", "v1")]

    async def test_an_id_that_is_a_number_is_found_by_its_row(self, client, store):
        """POST /outcome keeps the id it is sent; the row's is its text."""
        store.put_verdict(_verdict("v1"))
        resp = await client.post("/verdicts/v1/outcome", json={"id": 7})
        assert resp.status_code == 201
        rows = (await client.get("/events?include=record")).json()["events"]
        assert [(r["id"], r["record"]["id"]) for r in rows] == [("v1", "v1"), ("7", 7)]

    async def test_whatever_depth_an_older_core_took(self, client, store):
        """Every level from 900 to 1000, because on Python 3.11 only a few just
        under the recursion limit decode and then fail to encode, and which
        depends on the depth of the call. Written as text: 3.11 cannot write
        the deepest, and a core on 3.12 could have (opensrm-hcmaa: about 9990)."""
        store.put_assessment(_snapshot("a1"))
        store.put_assessment(_snapshot("a2"))
        for levels in (*range(900, 1001), 5000, 9000, 9990):
            with store.write_transaction() as conn:
                conn.execute("UPDATE assessments SET content = ? WHERE id = 'a1'",
                             (_with(_snapshot("a1"), "data", _arrays(levels)),))
            feed = await client.get("/events?include=record")
            page = await client.get("/assessments")
            assert (levels, feed.status_code, page.status_code) == (levels, 200, 200)
            assert (levels, [r["record"] and r["record"]["id"] for r in feed.json()["events"]],
                    [r["id"] for r in page.json()]) == (levels, [None, "a2"], ["a2"])
