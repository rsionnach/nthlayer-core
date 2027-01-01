"""GET /verdicts/{id}/referrers: the verdicts naming a verdict by a typed
relation [opensrm-62qy].

verdict-wire-shape.md decision 3: ``parent_ids`` is the chain, and an
annotation, an outcome or a reversal names its target by a relation. The
descendants route walks ``parent_ids`` only, so it cannot find them. Relation
entries are built with common's Relation, which refuses a pair the ruling
does not allow.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from itertools import combinations, product

import pytest
import structlog
from httpx import ASGITransport, AsyncClient
from jsonschema import Draft202012Validator
from nthlayer_common.verdicts.models import RELATION_RULES, Relation

from nthlayer_core.openapi_spec import OPENAPI
from nthlayer_core.server import app, set_store
from nthlayer_core.store import Store

# verdict-wire-shape.md decision 3's table, in name order.
ALL_KINDS = ["annotates", "cause", "evidence", "outcome_of", "reverses", "trigger"]
# The same notes, asked for with and without ``kinds``.
EITHER_WAY = ["", "?kinds=annotates"]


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


def _verdict(vid: str, *relations: tuple[str, str], at: str = "2027-01-01T10:00:00+00:00",
             parent_ids: tuple[str, ...] = (), target_kind: str = "verdict",
             type: str = "operator_note", service: str = "checkout") -> dict:
    return {
        "id": vid, "type": type, "service": service, "created_at": at,
        "parent_ids": list(parent_ids),
        "relations": [asdict(Relation(kind=k, id=t, target_kind=target_kind))
                      for k, t in relations],
    }


def _one_of_each_kind(store: Store) -> None:
    store.put_verdict(_verdict("target"))
    for kind in ALL_KINDS:
        store.put_verdict(_verdict(f"by-{kind}", (kind, "target")))


async def _ids(client, url: str, **kwargs) -> list[str]:
    r = await client.get(url, **kwargs)
    assert r.status_code == 200, r.text
    return [v["id"] for v in r.json()]


class TestKinds:
    def test_these_are_all_the_kinds_common_knows(self):
        assert sorted(RELATION_RULES) == ALL_KINDS

    @pytest.mark.parametrize("kind", ALL_KINDS)
    async def test_one_kind_finds_only_the_verdicts_naming_it_so(self, client, store, kind):
        _one_of_each_kind(store)
        assert await _ids(client, f"/verdicts/target/referrers?kinds={kind}") == [f"by-{kind}"]

    @pytest.mark.parametrize("query", [
        "kinds=outcome_of,annotates", "kinds=outcome_of&kinds=annotates",
        "kinds=annotates,,outcome_of,", "kinds=annotates,annotates, outcome_of",
    ])
    async def test_several_kinds(self, client, store, query):
        _one_of_each_kind(store)
        assert await _ids(client, f"/verdicts/target/referrers?{query}") == [
            "by-annotates", "by-outcome_of"]

    async def test_every_kind_without_the_parameter(self, client, store):
        _one_of_each_kind(store)
        assert await _ids(client, "/verdicts/target/referrers") == [
            f"by-{kind}" for kind in ALL_KINDS]

    @pytest.mark.parametrize("query", [
        "kinds=", "kinds=,", "kinds=annotate", "kinds=ANNOTATES", "kinds=annotates,parent",
    ])
    async def test_a_kind_that_is_none_is_422(self, client, store, query):
        _one_of_each_kind(store)
        r = await client.get(f"/verdicts/target/referrers?{query}")
        assert r.status_code == 422
        assert r.json()["error"] == "invalid_parameter"
        assert r.json()["detail"]["param"] == "kinds"


class TestWhichVerdicts:
    async def test_a_parent_id_alone_is_not_a_reference(self, client, store):
        store.put_verdict(_verdict("target"))
        store.put_verdict(_verdict("child", parent_ids=("target",)))
        assert await _ids(client, "/verdicts/target/referrers") == []
        assert await _ids(client, "/verdicts/target/descendants") == ["child"]

    async def test_only_the_verdicts_naming_this_one(self, client, store):
        """Not those naming another, those this one names, or those naming a
        verdict that names it."""
        store.put_verdict(_verdict("named-by-target"))
        store.put_verdict(_verdict("target", ("cause", "named-by-target")))
        store.put_verdict(_verdict("direct", ("cause", "target")))
        store.put_verdict(_verdict("second-hop", ("cause", "direct")))
        store.put_verdict(_verdict("another", ("cause", "target-2")))
        assert await _ids(client, "/verdicts/target/referrers") == ["direct"]

    async def test_one_naming_it_by_two_kinds_comes_once(self, client, store):
        """An override child names its target by reverses and outcome_of."""
        store.put_verdict(_verdict("target"))
        store.put_verdict(_verdict("both", ("reverses", "target"), ("outcome_of", "target")))
        assert await _ids(client, "/verdicts/target/referrers") == ["both"]
        assert await _ids(
            client, "/verdicts/target/referrers?kinds=reverses,outcome_of") == ["both"]

    async def test_an_assessment_of_the_same_id_is_another_target(self, client, store):
        store.put_verdict(_verdict("names-assessment", ("evidence", "x"),
                                   target_kind="assessment"))
        store.put_verdict(_verdict("names-verdict", ("evidence", "x")))
        assert await _ids(client, "/verdicts/x/referrers") == ["names-verdict"]
        assert await _ids(client, "/verdicts/x/referrers?kinds=evidence") == ["names-verdict"]

    async def test_one_relation_must_meet_every_condition(self, client, store):
        """A verdict may hold several relations. It names x as evidence when
        one of them does, not when one names x and another is evidence. Every
        pair of relations of the two kinds that may name an assessment too,
        against the rule read off the verdict itself."""
        each = [Relation(kind=k, id=t, target_kind=tk) for k, t, tk in product(
            ("evidence", "trigger"), ("x", "y"), ("assessment", "verdict"))]
        held = {f"v{n:02}": pair for n, pair in enumerate(combinations(each, 2))}
        assert len(held) == 28
        for vid, pair in held.items():
            store.put_verdict({**_verdict(vid), "relations": [asdict(r) for r in pair]})
        for target, kinds in product(
                ("x", "y"), (("evidence",), ("trigger",), ("evidence", "trigger"), None)):
            expected = [vid for vid, pair in held.items() if any(
                r.id == target and r.target_kind == "verdict"
                and (kinds is None or r.kind in kinds) for r in pair)]
            assert 0 < len(expected) < 28
            query = f"?kinds={','.join(kinds)}" if kinds else ""
            assert await _ids(client, f"/verdicts/{target}/referrers{query}") == expected

    async def test_a_verdict_core_does_not_hold(self, client, store):
        """An evidence relation does not keep its target, so a verdict can
        outlive the one it names: still found, and an unknown id is empty."""
        store.put_verdict(_verdict("kept", ("evidence", "pruned")))
        assert await _ids(client, "/verdicts/pruned/referrers") == ["kept"]
        assert await _ids(client, "/verdicts/never/referrers") == []

    @pytest.mark.parametrize("analyzed", [False, True], ids=["fresh", "analyzed"])
    async def test_oldest_first_then_by_id(self, client, store, analyzed):
        """By instant, not by the text sent: 11:30+02:00 is 09:30 UTC. Of
        whatever type and service, in the one order. SQLite reads a fresh
        table in id order, and one it has statistics for as it was written."""
        store.put_verdict(_verdict("target"))
        for vid, at, type_, service in (
            ("a-late", "2027-01-01T10:00:01+00:00", "operator_note", "checkout"),
            ("c-tie", "2027-01-01T10:00:00+00:00", "autonomy_change", "payments"),
            ("b-tie", "2027-01-01T10:00:00+00:00", "operator_note", "checkout"),
            ("z-early", "2027-01-01T11:30:00+02:00", "remediation", "fraud"),
        ):
            store.put_verdict(_verdict(
                vid, ("annotates", "target"), at=at, type=type_, service=service))
        if analyzed:
            store._get_conn().execute("ANALYZE")
        expected = ["z-early", "b-tie", "c-tie", "a-late"]
        assert await _ids(client, "/verdicts/target/referrers") == expected
        assert await _ids(client, "/verdicts/target/referrers?kinds=annotates") == expected

    @pytest.mark.parametrize("query", EITHER_WAY)
    async def test_none_is_dropped_however_many(self, client, store, query):
        """No limit, so more than a list's default (100) and cap (1000)."""
        store.put_verdict(_verdict("target"))
        for n in range(1001):
            store.put_verdict(_verdict(f"n-{n:04}", ("annotates", "target")))
        assert await _ids(client, f"/verdicts/target/referrers{query}") == [
            f"n-{n:04}" for n in range(1001)]


class TestWhatEachCarries:
    @pytest.mark.parametrize("query", EITHER_WAY)
    async def test_each_is_the_verdict_its_own_route_returns(self, client, store, query):
        """Whole, and with the outcome in effect: an overridden note is one."""
        store.put_verdict(_verdict("target"))
        store.put_verdict(_verdict("note", ("annotates", "target")))
        store.put_verdict(_verdict("plain", ("annotates", "target")))
        r = await client.post("/verdicts/note/outcome", json={"outcome_status": "confirmed"})
        assert r.status_code == 201
        served = (await client.get(f"/verdicts/target/referrers{query}")).json()
        assert [v["id"] for v in served] == ["note", "plain"]
        assert served == [(await client.get(f"/verdicts/{v['id']}")).json() for v in served]
        assert served[0]["outcome"]["status"] == "confirmed"
        assert served[0]["derived"]["outcome_in_effect_id"] is not None

    async def test_core_s_own_children_are_found(self, client, store):
        store.put_verdict(_verdict("confirmed"))
        store.put_verdict(_verdict("overridden"))
        out = await client.post(
            "/verdicts/confirmed/outcome", json={"outcome_status": "confirmed"})
        over = await client.post("/verdicts/overridden/override", json={
            "decision_id": "overridden", "service": "checkout", "corrected_action": "reject",
            "reviewer": "reviewer-hash", "timestamp": "2027-01-01T12:00:00+00:00",
        })
        assert (out.status_code, over.status_code) == (201, 200), over.text
        assert await _ids(client, "/verdicts/confirmed/referrers?kinds=outcome_of") == [
            out.json()["id"]]
        assert await _ids(client, "/verdicts/overridden/referrers?kinds=reverses") == [
            "override-overridden"]

    @pytest.mark.parametrize("query", EITHER_WAY)
    async def test_one_no_response_can_carry_is_left_out(self, client, store, query):
        """As in the other lists: a row an older core stored [opensrm-68mwp]."""
        store.put_verdict(_verdict("target"))
        for vid in ("bad", "good"):
            store.put_verdict(_verdict(vid, ("annotates", "target")))
        content = json.dumps({**_verdict("bad", ("annotates", "target")), "x": float("nan")})
        store._get_conn().execute(
            "UPDATE verdicts SET content = ? WHERE id = 'bad'", (content,))
        assert await _ids(client, f"/verdicts/target/referrers{query}") == ["good"]

    async def test_the_list_validates_against_the_spec(self, client, store):
        _one_of_each_kind(store)
        op = OPENAPI["paths"]["/verdicts/{verdict_id}/referrers"]["get"]
        schema = op["responses"]["200"]["content"]["application/json"]["schema"]
        served = (await client.get("/verdicts/target/referrers")).json()
        assert served
        validator = Draft202012Validator({**schema, "components": OPENAPI["components"]})
        assert not [e.message for e in validator.iter_errors(served)]
        kinds = next(p for p in op["parameters"] if p["name"] == "kinds")
        assert sorted(kinds["schema"]["items"]["enum"]) == ALL_KINDS

    @pytest.mark.parametrize("query", EITHER_WAY)
    @pytest.mark.parametrize("error", [sqlite3.OperationalError, sqlite3.DatabaseError, RuntimeError])
    async def test_a_store_failure_is_core_s_own_500(
            self, client, store, monkeypatch, error, query):
        def boom(*_args, **_kwargs):
            raise error("UNDISCLOSED")

        monkeypatch.setattr(store, "referrers_of", boom)
        with structlog.testing.capture_logs() as logs:
            r = await client.get(f"/verdicts/target/referrers{query}")
        assert [(e["event"], e["handler"], e["verdict_id"]) for e in logs] == [
            ("core_store_error", "get_verdict_referrers", "target")]
        assert r.status_code == 500
        assert r.json() == {"error": "internal_error",
                            "detail": {"message": "store operation failed"}}


class TestStore:
    def test_no_kinds_is_none_and_an_empty_set_matches_nothing(self, store):
        store.put_verdict(_verdict("target"))
        store.put_verdict(_verdict("note", ("annotates", "target")))
        assert [v["id"] for v in store.referrers_of("target")] == ["note"]
        assert store.referrers_of("target", set()) == []

    def test_it_reads_the_target_index(self, store):
        """Not a scan of every relation: a case's timeline asks on each open."""
        seen: list[str] = []
        conn = store._get_conn()
        conn.set_trace_callback(seen.append)
        store.referrers_of("target", {"annotates"})
        conn.set_trace_callback(None)
        (sql,) = [s for s in seen if "relations" in s]
        plan = " ".join(row["detail"] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}"))
        assert "idx_relations_target_kind (target_id=? AND kind=?)" in plan
        assert "SCAN" not in plan
