"""Tests for the OpenAPI 3.1 spec.

Four primary invariants:
  1. Routes and spec are in sync (parity). XFAIL until tu04.1.2/3/4 land.
  2. The spec is a valid OpenAPI 3.1 document.
  3. The checked-in docs/api/openapi.json matches the OPENAPI dict.
  4. GET /openapi.json serves the dict.
  5. LIMIT_CAP and every GET ``limit`` parameter's ``maximum`` agree, and
     the spec documents ``limit`` on exactly the routes that parse it
     (opensrm-tu04.1.2.2.1).

Three safety-invariant guards (added by R5 P3 review): the duplicate-key
guards in _build_paths/_build_schemas and the assert_parity error
message format are the module's primary defences against fragment
authors silently shadowing existing paths/schemas or against drift
going undiagnosed.

Bead: opensrm-tu04.1.1.
"""
from __future__ import annotations

import json
import pathlib
import types

import pytest
from openapi_spec_validator import validate
from starlette.testclient import TestClient

from nthlayer_core import openapi_spec as openapi_spec_module
from nthlayer_core.openapi_spec import (
    OPENAPI,
    _route_spec_pairs,
    _spec_path_method_pairs,
    assert_parity,
)
from nthlayer_core.server import app

ARTEFACT_PATH = (
    pathlib.Path(__file__).resolve().parent.parent / "docs" / "api" / "openapi.json"
)


def test_route_parity() -> None:
    """Every Starlette route must appear in OPENAPI['paths'] and vice versa.

    Load-bearing as of tu04.1.4 close — Phases 1-4 of tu04.1 have all
    landed, so the parity gap is now empty. Future routes added to
    server.py without a matching paths_*.py fragment fail this test in
    CI.
    """
    spec = _spec_path_method_pairs()
    routes = _route_spec_pairs()
    assert spec == routes, (
        f"In routes but not spec: {sorted(routes - spec)}\n"
        f"In spec but not routes: {sorted(spec - routes)}"
    )


def test_spec_is_valid_openapi_31() -> None:
    """Run openapi-spec-validator against the in-memory OPENAPI dict."""
    # validate() raises on invalid spec; passes through on valid.
    validate(OPENAPI)


def test_checked_in_artefact_matches() -> None:
    """docs/api/openapi.json must match what the dict produces.

    If this fails: `uv run python scripts/regen_openapi.py` and commit.
    """
    assert ARTEFACT_PATH.exists(), (
        f"Missing {ARTEFACT_PATH.relative_to(ARTEFACT_PATH.parent.parent.parent)}. "
        "Run scripts/regen_openapi.py."
    )
    on_disk = json.loads(ARTEFACT_PATH.read_text())
    assert on_disk == OPENAPI, (
        "docs/api/openapi.json is stale. "
        "Run scripts/regen_openapi.py and commit the result."
    )


def test_openapi_endpoint_served() -> None:
    """GET /openapi.json returns the OPENAPI dict."""
    with TestClient(app) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json() == OPENAPI


# -- Safety invariants (R5 P3 — added 2026-06-12) -----------------------------


def test_build_paths_raises_on_duplicate_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """_build_paths must refuse two fragments declaring the same path.

    Without this guard, the second fragment would silently shadow the
    first — a real risk when Phases 2-4 fan-out implementers each add
    a paths_*.py module independently.
    """
    frag_a = types.SimpleNamespace(PATHS={"/dup": {"get": {}}}, SCHEMAS={})
    frag_b = types.SimpleNamespace(PATHS={"/dup": {"post": {}}}, SCHEMAS={})
    monkeypatch.setattr(openapi_spec_module, "_FRAGMENTS", [frag_a, frag_b])
    with pytest.raises(ValueError, match="Duplicate OpenAPI path entry"):
        openapi_spec_module._build_paths()


def test_build_schemas_raises_on_duplicate_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_build_schemas must refuse two fragments declaring the same schema name.

    Symmetric to the path guard. The reserved name ``ErrorEnvelope`` is
    also rejected because _build_schemas seeds it before merging.
    """
    frag_a = types.SimpleNamespace(PATHS={}, SCHEMAS={"Dup": {"type": "object"}})
    frag_b = types.SimpleNamespace(PATHS={}, SCHEMAS={"Dup": {"type": "string"}})
    monkeypatch.setattr(openapi_spec_module, "_FRAGMENTS", [frag_a, frag_b])
    with pytest.raises(ValueError, match="Duplicate OpenAPI schema component"):
        openapi_spec_module._build_schemas()


def test_assert_parity_failure_message_lists_both_diff_sides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """assert_parity must surface BOTH 'in routes' and 'in spec' diffs.

    The message has to be self-contained for the CI log reader — if
    either half is missing, the fix instruction is ambiguous.
    """
    monkeypatch.setattr(
        openapi_spec_module,
        "_spec_path_method_pairs",
        lambda: {("/spec_only", "GET")},
    )
    monkeypatch.setattr(
        openapi_spec_module,
        "_route_spec_pairs",
        lambda: {("/route_only", "POST")},
    )
    with pytest.raises(AssertionError) as exc_info:
        assert_parity()
    msg = str(exc_info.value)
    assert "In routes but not spec: [('/route_only', 'POST')]" in msg
    assert "In spec but not routes: [('/spec_only', 'GET')]" in msg
    assert "src/nthlayer_core/_openapi/paths_*.py" in msg


def test_openapi_lists_changes_paths() -> None:
    """POST/GET /changes are documented with their wire contract (opensrm-l6qh.2)."""
    item = OPENAPI["paths"]["/changes"]
    assert set(item) == {"post", "get"}
    assert set(item["post"]["responses"]) >= {"200", "201", "409", "422"}
    params = {p["name"]: p for p in item["get"]["parameters"]}
    for name in ("service", "occurred_after", "occurred_before"):
        assert params[name]["required"] is True
    assert params["limit"]["schema"]["maximum"] == 1000
    page = item["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert page["required"] == ["changes", "truncated", "next_offset"]
    assert "Change" in OPENAPI["components"]["schemas"]


# -- LIMIT_CAP lockstep [opensrm-tu04.1.2.2.1] --

_EXAMPLE_FOR_FORMAT = {"date-time": "2026-12-10T00:00:00Z"}
# Any non-blank string satisfies a required plain-string query parameter
# (today only /changes' service); the probe needs the handler to get past it.
_PLACEHOLDER_VALUE = "checkout"


def _query_for(operation: dict, limit: str) -> dict[str, str]:
    """The operation's required query parameters with a valid value each,
    plus ``limit``: enough for the handler to reach its limit parse."""
    query = {"limit": limit}
    for p in operation.get("parameters", []):
        if p["in"] != "query" or not p.get("required"):
            continue
        schema = p.get("schema", {})
        if "enum" in schema:
            query[p["name"]] = schema["enum"][0]
        else:
            query[p["name"]] = _EXAMPLE_FOR_FORMAT.get(schema.get("format"), _PLACEHOLDER_VALUE)
    return query


def _get_operations():
    for path, item in OPENAPI["paths"].items():
        if "get" in item:
            yield path, item["get"]


def _has_limit(operation: dict) -> bool:
    return any(p["name"] == "limit" and p["in"] == "query"
               for p in operation.get("parameters", []))


def test_every_limit_parameter_publishes_the_server_cap() -> None:
    """LIMIT_CAP and each spec ``maximum`` must bump together: the source
    dicts in _openapi/paths_*.py carry the number, and regenerating the JSON
    does not change it."""
    from nthlayer_core.server import LIMIT_CAP

    maxima = {
        path: next(p["schema"]["maximum"] for p in op["parameters"] if p["name"] == "limit")
        for path, op in _get_operations() if _has_limit(op)
    }
    assert maxima, "no GET operation documents a limit parameter"
    assert maxima == {path: LIMIT_CAP for path in maxima}


async def test_the_spec_documents_limit_on_exactly_the_routes_that_parse_it(tmp_path) -> None:
    """A handler that parses ``limit`` answers ``limit=-1`` with 422
    invalid_parameter naming it; the spec must document a limit (with its
    maximum) on exactly those GET routes. Path parameters are sent as their
    placeholder names, so a route that answers 404 for an unknown id before
    it parses ``limit`` is not probed: today no GET route with a path
    parameter takes ``limit``, and a documented limit on such a route still
    fails here, because it never answers 422."""
    from httpx import ASGITransport, AsyncClient

    from nthlayer_core.server import app, set_store
    from nthlayer_core.store import Store

    store = Store(tmp_path / "test.db")
    set_store(store)
    parses_limit, documented = set(), set()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            for path, op in _get_operations():
                if _has_limit(op):
                    documented.add(path)
                url = path.replace("{", "").replace("}", "")
                r = await c.get(url, params=_query_for(op, "-1"))
                body = r.json() if r.headers.get("content-type", "").startswith(
                    "application/json") else {}
                if (r.status_code == 422 and isinstance(body, dict)
                        and body.get("error") == "invalid_parameter"
                        and body.get("detail", {}).get("param") == "limit"):
                    parses_limit.add(path)
    finally:
        store.close()
        set_store(None)
    # The six paginated GET routes today: a floor so a probe that stops
    # reaching the parse (both sets empty) cannot pass as agreement.
    assert len(parses_limit) >= 6
    assert parses_limit == documented
