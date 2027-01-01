"""Core HTTP server.

Starlette ASGI app exposing the core's unified store via HTTP API.
Workers and bench access the store exclusively through these endpoints.

Verdicts are immutable after creation — there is no PUT/PATCH on /verdicts.
Outcome resolution writes a NEW verdict naming the original by an
``outcome_of`` relation, and an override a NEW verdict naming it by both
``reverses`` and ``outcome_of``; reads derive the outcome in effect and
``reversed`` from such children (opensrm-5lo1, opensrm-9pz6).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
import weakref
from datetime import datetime, timezone
from typing import Any

import structlog
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
import uvicorn

from nthlayer_common.api_client import VERDICT_ORDER_HEADER, VERDICT_ORDERS
from nthlayer_common.changes import ChangeValidationError, change_to_dict, parse_change
# build_override: /override must build the Override exactly as common's
# in-place path did (opensrm-9pz6); public since common 5.19.0 (opensrm-dnwp).
from nthlayer_common.overrides import (
    OverrideEvent,
    OverridePrivacyConfig,
    build_override,
)
from nthlayer_common.verdicts.models import (
    VALID_RELATION_KINDS,
    Judgment,
    Outcome,
    Override,
    Producer,
    Relation,
    Subject,
    Verdict,
)
from nthlayer_common.verdicts.serialise import from_dict, to_dict
from nthlayer_core import __version__ as core_version
from nthlayer_core.auth import (
    APPROVAL_ROLES,
    AuthMiddleware,
    forbidden_response,
    get_auth,
    log_auth_mode,
    principal_of,
    resolve_auth,
    set_auth,
)
from nthlayer_core.catalogue import ManifestCatalogue, manifest_to_dict
from nthlayer_core.store import (
    CHILD_RELATION_KINDS,
    CASE_OPTIONAL_STRING_FIELDS,
    CHILD_TYPE,
    COMPONENT_STATE_RESERVED_KEY,
    EVENT_KINDS,
    LEASE_GRANTED,
    LEASE_HELD,
    LEASE_NOT_FOUND,
    LEASE_RENEWED,
    OVERRIDE_CONFLICT,
    OVERRIDE_NOT_FOUND,
    OVERRIDE_NOT_OPEN,
    OUTCOME_DUPLICATE,
    OUTCOME_NOT_FOUND,
    OUTCOME_NOT_OPEN,
    PUT_DUPLICATE,
    RecordConflict,
    ChangeConflict,
    InvalidComponentState,
    LeaseNotHeld,
    Noncanonical,
    Store,
    child_value_problem,
    column_problem,
    parse_relations,
    unsendable_field,
    unstorable_field,
    utc_key,
)

logger = structlog.get_logger()


def _store_error_response(handler: str, exc: Exception, **context) -> JSONResponse:
    """Log a store-layer exception server-side and return a generic 500.

    Raw exception strings (sqlite3 error messages, constraint names) must
    not leak to clients (opensrm-9uow.1). Operators read the structured
    log line; clients receive only ``error="internal_error"``.
    """
    logger.error(
        "core_store_error",
        handler=handler,
        exc_type=type(exc).__name__,
        exc=str(exc),
        **context,
    )
    return JSONResponse(
        {"error": "internal_error", "detail": {"message": "store operation failed"}},
        status_code=500,
    )

# Module-level store instance, initialised on first request or at startup
_store: Store | None = None

# Module-level manifest catalogue
_catalogue: ManifestCatalogue | None = None


def _get_store() -> Store:
    global _store
    if _store is None:
        path = os.environ.get("NTHLAYER_STORE_PATH", "nthlayer.db")
        _store = Store(path)
    return _store


def set_store(store: Store) -> None:
    """Inject a store instance (for testing)."""
    global _store
    _store = store


def _get_catalogue() -> ManifestCatalogue:
    global _catalogue
    if _catalogue is None:
        manifests_dir = os.environ.get("NTHLAYER_MANIFESTS_DIR")
        _catalogue = ManifestCatalogue(manifests_dir)
        _catalogue.load()
    return _catalogue


def set_catalogue(catalogue: ManifestCatalogue) -> None:
    """Inject a catalogue instance (for testing)."""
    global _catalogue
    _catalogue = catalogue


# -- Helpers --

async def _parse_json_body(
    request: Request, *, check_sendable: bool = True,
) -> tuple[dict | None, JSONResponse | None]:
    """Parse request body as JSON. Returns (body, None) on success or (None, error_response) on failure.

    A body no response could carry back (``unsendable_field``) is refused
    here, on every route [opensrm-68mwp]. ``check_sendable=False`` is for a
    route that makes the check itself, to answer with its own error code.
    """
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return None, JSONResponse(
                {"error": "invalid_json", "detail": {"message": "Request body must be a JSON object"}},
                status_code=422,
            )
    except Exception:
        return None, JSONResponse(
            {"error": "invalid_json", "detail": {"message": "Request body must be valid JSON"}},
            status_code=422,
        )
    unsendable = unsendable_field(body) if check_sendable else None
    if unsendable is not None:
        field, message = unsendable
        return None, JSONResponse(
            {"error": "invalid_json", "detail": {"fields": [field], "message": message}},
            status_code=422,
        )
    return body, None


# CloudEvents auto-detect on POST /verdicts and /assessments.
# Body with top-level ``specversion`` -> unwrap envelope before validation;
# without -> treat as raw record (v1.5 back-compat). 400=envelope_invalid,
# 422=verdict_invalid (POST /verdicts) or assessment_invalid
# (POST /assessments), CLAUDE.md hard rule 4; envelope_version
# null|"1.0" lets callers distinguish transport from domain errors.
# See docs/superpowers/decisions/envelope-contract-auto-detect-to-mandatory.md

_ENVELOPE_REQUIRED_ATTRS = ("specversion", "type", "source", "id")


def _looks_like_envelope(body: dict) -> bool:
    """A body with top-level ``specversion`` is treated as a CloudEvents envelope."""
    return "specversion" in body


def _unwrap_envelope(body: dict) -> tuple[dict | None, JSONResponse | None]:
    """Validate envelope attributes and return the inner ``data`` payload.

    Returns (inner_data, None) on success or (None, 400_response) when the
    envelope is malformed. ``data`` must itself be a dict — non-dict data
    is an envelope-level error since it can never produce a valid record.
    """
    missing = [attr for attr in _ENVELOPE_REQUIRED_ATTRS if attr not in body]
    if missing:
        return None, JSONResponse(
            {
                "error": "envelope_invalid",
                "detail": f"missing required CloudEvents attribute(s): {missing}",
                "envelope_version": None,
            },
            status_code=400,
        )
    # Its own attributes; ``data`` is the route's to check. CloudEvents
    # disallows unpaired surrogates in a String attribute (spec v1.0.2,
    # "Type System"), and the rest have no such value either.
    unsendable = unsendable_field({k: v for k, v in body.items() if k != "data"})
    if unsendable is not None:
        return None, JSONResponse(
            {"error": "envelope_invalid", "detail": unsendable[1], "envelope_version": None},
            status_code=400,
        )
    if body.get("specversion") != "1.0":
        return None, JSONResponse(
            {
                "error": "envelope_invalid",
                "detail": f"unsupported CloudEvents specversion: {body['specversion']}",
                "envelope_version": None,
            },
            status_code=400,
        )
    data = body.get("data")
    if not isinstance(data, dict):
        return None, JSONResponse(
            {
                "error": "envelope_invalid",
                "detail": "envelope 'data' must be a JSON object",
                "envelope_version": None,
            },
            status_code=400,
        )
    return data, None


def _missing_strings(record: dict, required: tuple[str, ...]) -> list[str]:
    """The *required* fields of *record* that are absent, null, not a string,
    or blank (empty or whitespace only).

    Every required field at intake is a string; a null one reached the
    insert's NOT NULL constraint as a 500 [opensrm-22dt], and an empty id
    stored a row no path can address [opensrm-h45f]. A non-blank value is
    kept exactly as sent."""
    return [f for f in required
            if not isinstance(record.get(f), str) or not record[f].strip()]


def _validate_record(
    record: dict,
    required: tuple[str, ...],
    *,
    error_code: str,
    envelope_version: str | None,
) -> JSONResponse | None:
    """Check the inner record: its required fields, then that a response could
    carry it back. Returns 422 naming what fails.

    A field that is null, not a string or blank counts as missing
    (_missing_strings)."""
    missing = _missing_strings(record, required)
    if missing:
        return JSONResponse(
            {
                "error": error_code,
                "detail": {"fields": missing},
                "envelope_version": envelope_version,
            },
            status_code=422,
        )
    unsendable = unsendable_field(record)
    if unsendable is not None:
        field, message = unsendable
        return JSONResponse(
            {
                "error": error_code,
                "detail": {"fields": [field], "message": message},
                "envelope_version": envelope_version,
            },
            status_code=422,
        )
    return None


#: Server-side cap on ``limit`` query params across paginated GET endpoints
#: (opensrm-tu04.1.2.2). Callers requesting more receive the cap silently —
#: rationale: backward-compatible (no 422 on existing too-large clients),
#: bounds the DoS surface, and the docs at docs/api/openapi.json publish
#: the value as ``maximum: 1000`` on each affected parameter. Bump in lockstep
#: with the spec ``maximum`` annotations.
LIMIT_CAP = 1000

#: The kinds ``GET /verdicts/{id}/referrers`` takes, in the order its 422 names them.
RELATION_KINDS = tuple(sorted(VALID_RELATION_KINDS))


def _parse_int_param(
    params,
    name: str,
    default: int,
    *,
    max_value: int | None = None,
) -> tuple[int, JSONResponse | None]:
    """Parse an integer query parameter. Returns (value, None) or (0, error_response).

    Negative values are rejected with 422 ``invalid_parameter``. When
    ``max_value`` is supplied and the request exceeds it, the value is
    silently clamped to ``max_value`` (NOT rejected) — a deliberately
    permissive contract that the OpenAPI spec advertises via
    ``maximum: N`` on each annotated parameter. See ``LIMIT_CAP`` for
    the canonical cap used by paginated GET endpoints.

    The ``default`` is clamped to ``max_value`` too: a caller that ever
    sets ``default > max_value`` would otherwise silently bypass the
    cap when the query param is absent. ``max_value`` must be positive
    when supplied — SQLite interprets ``LIMIT -1`` as "no limit",
    inverting the cap contract, so we refuse the malformed cap up front.
    """
    if max_value is not None and max_value <= 0:
        raise ValueError(f"_parse_int_param: max_value must be positive (got {max_value!r})")
    raw = params.get(name)
    if raw is None:
        if max_value is not None and default > max_value:
            return max_value, None
        return default, None
    try:
        value = int(raw)
        if value < 0:
            return 0, JSONResponse(
                {"error": "invalid_parameter", "detail": {"param": name, "message": "must be non-negative"}},
                status_code=422,
            )
        if max_value is not None and value > max_value:
            value = max_value
        return value, None
    except ValueError:
        return 0, JSONResponse(
            {"error": "invalid_parameter", "detail": {"param": name, "message": "must be an integer"}},
            status_code=422,
        )


# -- Health --

async def health(request: Request) -> JSONResponse:
    """Liveness: the process answers. Touches nothing; GET /ready does."""
    return JSONResponse({"status": "ok"})


async def ready(request: Request) -> JSONResponse:
    """Readiness: core can serve, so a load balancer may send it traffic.

    The store must answer a read; 503 ``not_ready`` when it does not, the
    cause logged and not sent (CLAUDE.md rule 5). The catalogue is
    reported, never failed: an unset or missing manifests directory is a
    valid configuration (docs/deploying.md) [opensrm-inf4].
    """
    try:
        await asyncio.to_thread(_get_store().ping)
    except Exception as e:
        logger.error("core_not_ready", check="store", error=str(e))
        return JSONResponse(
            {"status": "not_ready", "checks": {"store": "failed"}}, status_code=503)
    catalogue = _get_catalogue()
    return JSONResponse({
        "status": "ready",
        "checks": {
            "store": "ok",
            "catalogue": {"manifests": len(catalogue.list_all()),
                          "directory": None if catalogue.directory is None
                          else str(catalogue.directory)},
        },
    })


async def whoami(request: Request) -> JSONResponse:
    """The caller as core authenticated it [opensrm-xgm4].

    ``auth`` is ``token``, ``open`` (loopback, no tokens file) or
    ``insecure-no-auth``; in the last two every caller is ``anonymous`` with
    every role, so a client can tell a real operator from the open default.
    """
    principal = principal_of(request.scope)
    return JSONResponse({
        "principal": principal.name,
        "roles": sorted(principal.roles),
        "auth": get_auth().mode.value,
    })


def _child_field(record: dict) -> str | None:
    """The field that makes ``record`` an outcome or reversal child, or None.
    Its relations have already been checked as a list of Relation entries."""
    if record.get("type") == CHILD_TYPE:
        return "type"
    for entry in record.get("relations") or []:
        if entry.get("kind") in CHILD_RELATION_KINDS:
            return "relations"
    return None


def _conflict_response(conflict: RecordConflict) -> JSONResponse:
    """The id is stored with different content: 409 ``duplicate``, the answer
    it always was, which learn and respond read as already written. An
    identical repeat is 200 instead [opensrm-rmf9]. Logged with the id, as
    ``change_conflict`` is, so the operator can find the sender."""
    logger.info("record_conflict", kind=conflict.kind, record_id=conflict.record_id)
    return JSONResponse(
        {"error": "duplicate", "detail": {"id": conflict.record_id}}, status_code=409)


def _stamped(record: dict, request: Request) -> dict:
    """``record`` with core's ``recorded_by``: the authenticated principal.

    Set by core, never the sender: a ``recorded_by`` in the body is replaced.
    It sits alongside any producer field (``producer``, ``source``,
    ``declared_by``), which stays as sent [D3 decision §1].
    """
    return {**record, "recorded_by": _principal_name(request)}


def _principal_name(request: Request) -> str:
    """The authenticated principal's name: what core records as
    ``recorded_by``, in a body or, for rows with none, a column
    [opensrm-gzbq]."""
    return principal_of(request.scope).name


async def openapi_json(request: Request) -> JSONResponse:
    """Serve the OpenAPI 3.1 spec.

    Source of truth lives in nthlayer_core.openapi_spec.OPENAPI; the
    checked-in artefact at docs/api/openapi.json is regenerated by
    scripts/regen_openapi.py.
    """
    from nthlayer_core.openapi_spec import OPENAPI
    return JSONResponse(OPENAPI)


# -- Verdicts --

# The verdict type of an approval record (D2 rule 1, opensrm-mleh).
APPROVAL_TYPE = "approval"


async def post_verdict(request: Request) -> JSONResponse:
    """Create a verdict. Immutable after creation.

    Accepts either a CloudEvents v1.0 envelope (auto-detected by
    ``specversion``) or a raw verdict dict. Envelopes are unwrapped before
    validation. See ``_unwrap_envelope`` for the error contract.
    """
    body, err = await _parse_json_body(request, check_sendable=False)
    if err:
        return err

    if _looks_like_envelope(body):
        record, env_err = _unwrap_envelope(body)
        if env_err:
            return env_err
        envelope_version: str | None = "1.0"
    else:
        record = body
        envelope_version = None

    err = _validate_record(
        record, ("id", "type", "created_at"),
        error_code="verdict_invalid",
        envelope_version=envelope_version,
    )
    if err:
        return err

    # D2 rule 1 [opensrm-mleh]: an approval counts only if an operator wrote
    # it, so core refuses one from any other role. The record's own ``type``
    # is what respond matches an approval by (workers respond/approval.py).
    if record["type"] == APPROVAL_TYPE:
        principal = principal_of(request.scope)
        if not principal.roles & APPROVAL_ROLES:
            logger.info(
                "core_auth_refused", status=403, method=request.method,
                path=request.url.path, principal=principal.name,
                verdict_type=APPROVAL_TYPE,
            )
            return forbidden_response(APPROVAL_ROLES)

    # [opensrm-gz58] relations are indexed for lineage reads and retention,
    # so one the index cannot hold is refused rather than stored unindexed.
    try:
        parse_relations(record.get("relations"))
    except ValueError as e:
        return _verdict_invalid("relations", str(e), envelope_version)

    unstorable = unstorable_field(record)
    if unstorable is not None:
        return _verdict_invalid(*unstorable, envelope_version)

    # [opensrm-bjlu] Reads take an outcome child's outcome as the one in
    # effect, and a reverses child as a reversal, so a child stored here
    # would skip the checks /outcome and /override make in their write
    # transaction (CLAUDE.md rules 2 and 3). Refused: those routes write
    # every such child.
    field = _child_field(record)
    if field is not None:
        logger.info("verdict_child_refused", verdict_id=record.get("id"), field=field)
        return _verdict_invalid(
            field,
            "outcome and reversal children are written by "
            "POST /verdicts/{id}/outcome and /override",
            envelope_version,
        )

    record = _stamped(record, request)
    noncanonical = _noncanonical(record, body if envelope_version else None)
    try:
        result = _get_store().put_verdict_once(record, noncanonical=noncanonical)
    except RecordConflict as conflict:
        return _conflict_response(conflict)
    except Exception as e:
        return _store_error_response("post_verdict", e, verdict_id=record.get("id"))
    if noncanonical is not None:
        logger.info(
            "verdict_noncanonical", verdict_id=record["id"],
            producer=noncanonical.producer, reason=noncanonical.reason,
        )
    if result == PUT_DUPLICATE:
        return JSONResponse({"id": record["id"], "duplicate": True}, status_code=200)
    return JSONResponse({"id": record["id"]}, status_code=201)


def _verdict_invalid(field: str, message: str, envelope_version: str | None) -> JSONResponse:
    """422 for one field of a verdict sent to POST /verdicts."""
    return JSONResponse(
        {
            "error": "verdict_invalid",
            "detail": {"fields": [field], "message": message},
            "envelope_version": envelope_version,
        },
        status_code=422,
    )


# Longest producer and reason core keeps for the count [opensrm-5gpu].
NONCANONICAL_FIELD_MAX = 256
UNKNOWN_PRODUCER = "unknown"


def _noncanonical(record: dict, envelope: dict | None) -> Noncanonical | None:
    """Why common's from_dict refuses ``record``, and who sent it; None when
    it reads. verdict-wire-shape.md decision 1: core still accepts the body,
    and counts it by producer until enforcement [opensrm-5gpu].

    The producer is the envelope's ``source``, else the body's
    ``producer.system``, else ``unknown``.
    """
    try:
        from_dict(record)
        return None
    except Exception as e:  # any refusal from_dict makes is non-canonical
        reason = f"{type(e).__name__}: {e}"
    producer = envelope.get("source") if envelope is not None else None
    if not isinstance(producer, str) or not producer:
        body_producer = record.get("producer")
        system = body_producer.get("system") if isinstance(body_producer, dict) else None
        producer = system if isinstance(system, str) and system else UNKNOWN_PRODUCER
    return Noncanonical(producer=producer[:NONCANONICAL_FIELD_MAX],
                        reason=reason[:NONCANONICAL_FIELD_MAX])


async def get_noncanonical_verdicts(request: Request) -> JSONResponse:
    """The count of accepted non-canonical POST /verdicts bodies, per producer
    and core release, most recently seen first [opensrm-5gpu]. ``core_version`` is this
    server's release: enforcement (opensrm-8qnc) waits for a release with no
    row."""
    try:
        rows = _get_store().noncanonical_counts()
    except Exception as e:
        return _store_error_response("get_noncanonical_verdicts", e)
    return JSONResponse({"core_version": core_version, "producers": rows})


async def get_verdicts(request: Request) -> JSONResponse:
    """Query verdicts with optional filters."""
    store = _get_store()
    params = request.query_params
    limit, err = _parse_int_param(params, "limit", 100, max_value=LIMIT_CAP)
    if err:
        return err
    # [opensrm-6imd] order=asc|desc, default desc. Every 200 echoes the order
    # applied in X-Verdict-Order: common's client refuses a page without it,
    # so a core older than the parameter is never read as ascending.
    order = params.get("order", "desc")
    if order not in VERDICT_ORDERS:
        return JSONResponse(
            {
                "error": "invalid_parameter",
                "detail": {"param": "order", "message": f"must be one of {sorted(VERDICT_ORDERS)}"},
            },
            status_code=422,
        )
    results = store.query_verdicts(
        service=params.get("service"),
        verdict_type=params.get("type"),
        created_after=params.get("created_after"),
        created_before=params.get("created_before"),
        limit=limit,
        order=order,
    )
    return JSONResponse(results, headers={VERDICT_ORDER_HEADER: order})


async def get_verdict(request: Request) -> JSONResponse:
    """Get a single verdict by ID."""
    vid = request.path_params["verdict_id"]
    try:
        result = _get_store().get_verdict(vid)
        if result is None:
            return JSONResponse(
                {"error": "not_found", "detail": {"id": vid}},
                status_code=404,
            )
        return JSONResponse(result)
    except Exception as e:  # also a stored record that JSONResponse cannot encode
        return _store_error_response("get_verdict", e, verdict_id=vid)


async def get_verdict_ancestors(request: Request) -> JSONResponse:
    """Get ancestors of a verdict via the lineage index."""
    vid = request.path_params["verdict_id"]
    store = _get_store()
    raw_hops = request.query_params.get("max_hops")
    if raw_hops is not None:
        hops, err = _parse_int_param(request.query_params, "max_hops", 0)
        if err:
            return err
        ancestors = store.ancestors_of(vid, max_hops=hops)
    else:
        ancestors = store.ancestors_of(vid)
    return JSONResponse(ancestors)


async def get_verdict_descendants(request: Request) -> JSONResponse:
    """Get descendants of a verdict via the lineage index."""
    vid = request.path_params["verdict_id"]
    store = _get_store()
    descendants = store.descendants_of(vid)
    return JSONResponse(descendants)


async def get_verdict_referrers(request: Request) -> JSONResponse:
    """The verdicts naming this one by a typed relation, oldest first, only
    of ``kinds`` when given [opensrm-62qy]."""
    vid = request.path_params["verdict_id"]
    kinds, err = _parse_names(request.query_params, "kinds", RELATION_KINDS)
    if err:
        return err
    try:
        return JSONResponse(_get_store().referrers_of(vid, kinds))
    except Exception as e:
        return _store_error_response("get_verdict_referrers", e, verdict_id=vid)


# The producer named on the outcome_resolution children core writes.
OUTCOME_PRODUCER_SYSTEM = "nthlayer-core"


def _child_of(
    original_id: str,
    original: dict,
    *,
    child_id: str,
    timestamp: datetime,
    summary: str,
    outcome: Outcome,
    reasoning: str | None,
    relations: list[Relation],
    pipeline_latency_ms: int | None = None,
) -> dict:
    """An outcome_resolution child of ``original`` in the canonical shape.

    [opensrm-5lo1, opensrm-9pz6; verdict-wire-shape.md decisions 1-3] A
    common ``Verdict`` serialised by ``to_dict``, whose ``outcome`` is the
    resolution and whose ``relations`` name the original. It also keeps
    ``parent_ids=[original_id]``, so the child stays a lineage descendant of
    the original. It no longer mirrors the outcome into top-level
    ``outcome_status``, ``resolution`` and ``reasoning`` (opensrm-i0jq,
    Rob's ruling 2026-12-12): learn never read them, and bench reads the
    derived outcome on the original from 1.8.0. ``type``, ``created_at``, ``service``,
    ``chain_depth`` and ``pipeline_latency_ms`` are to_dict's own fields.

    The judgment is not a decision, so it states no confidence: 0.0 keeps
    the child out of any high-confidence sample.
    """
    service = _copyable_or_none(original.get("service"))
    child = Verdict(
        id=child_id,
        version=1,
        timestamp=timestamp,
        producer=Producer(system=OUTCOME_PRODUCER_SYSTEM),
        subject=Subject(type="custom", ref=original_id, summary=summary, service=service),
        judgment=Judgment(action="custom", confidence=0.0, reasoning=reasoning),
        outcome=outcome,
        verdict_type="outcome_resolution",
        pipeline_latency_ms=pipeline_latency_ms,
        chain_depth=_child_depth(original.get("chain_depth")),
        parent_ids=[original_id],
        service=service,
        relations=relations,
    )
    return to_dict(child)


def _child_depth(depth: Any) -> int:
    """One more than ``depth``, the original's stored ``chain_depth``.

    1 when the stored value is not a depth (POST /verdicts takes any value
    the column holds), or when the column could not hold one more: a bad
    value on the original must not stop its child being written
    [opensrm-jm60b]."""
    if isinstance(depth, float) and depth.is_integer():
        depth = int(depth)  # 2.0 is an integer to the contract's JSON Schema
    is_depth = isinstance(depth, int) and not isinstance(depth, bool) and depth >= 0
    if not is_depth or column_problem(depth + 1) is not None:
        return 1
    return depth + 1


def _outcome_child_id(original_id: str, body: dict) -> Any:
    """The id the body asks for, kept as sent even when it is not a string;
    ``out-<id>`` when absent, null or blank: no path can address a blank id
    [opensrm-h45f]."""
    child_id = body.get("id")
    absent = child_id is None or (isinstance(child_id, str) and not child_id.strip())
    return f"out-{original_id}" if absent else child_id


def _outcome_child(original_id: str, original: dict, body: dict, *, child_id: Any) -> dict:
    """The child POST /verdicts/{id}/outcome stores: an ``outcome_of``
    relation, the outcome the body states, timestamped now."""
    now = datetime.now(timezone.utc)
    return _child_of(
        original_id,
        original,
        child_id=child_id,
        timestamp=now,
        summary=f"Outcome of verdict {original_id}",
        outcome=Outcome(
            status=body.get("outcome_status", "confirmed"),
            resolution=body.get("resolution"),
            closed_at=now,
        ),
        reasoning=body.get("reasoning"),
        relations=[Relation(kind="outcome_of", id=original_id, target_kind="verdict")],
        pipeline_latency_ms=body.get("pipeline_latency_ms"),
    )


# The override adapter sidecar is the privacy boundary (CLAUDE.md rule 6):
# its reviewer and reason arrive in their final form and are kept as sent.
OVERRIDE_PRIVACY = OverridePrivacyConfig(pre_redacted=True, exclude_reason=False)


def _override_child(
    original_id: str, original: dict, event: OverrideEvent, override: Override
) -> dict:
    """The child POST /verdicts/{id}/override stores [opensrm-9pz6].

    An ``nthlayer.reversal`` of type human_override (A1 §4.6) recorded as a
    child: a ``reverses`` relation (reads derive ``reversed``, C2) and an
    ``outcome_of`` relation whose outcome is ``overridden`` (reads give it
    as the outcome in effect, C3, so readers of ``outcome`` keep working).
    Timestamped at the reversal's own time, ``event.timestamp``, which C3
    ranks on, written in UTC because core filters, orders and retains on
    ``created_at`` as text (the Override keeps the event's own value).
    ``original`` is the derived read, so ``resolution`` is that of the
    outcome in effect. Deterministic id ``override-<id>``.
    """
    recorded_at = event.timestamp.astimezone(timezone.utc)
    return _child_of(
        original_id,
        original,
        child_id=f"override-{original_id}",
        timestamp=recorded_at,
        summary=f"Override of verdict {original_id}",
        outcome=Outcome(
            status="overridden",
            resolution=_outcome_resolution(original),
            override=override,
            closed_at=recorded_at,
        ),
        reasoning=event.reason,
        relations=[
            Relation(kind="reverses", id=original_id, target_kind="verdict"),
            Relation(kind="outcome_of", id=original_id, target_kind="verdict"),
        ],
    )


def _outcome_resolution(verdict: dict) -> str | None:
    outcome = verdict.get("outcome")
    return _copyable_or_none(outcome.get("resolution")) if isinstance(outcome, dict) else None


def _copyable_or_none(value):
    """``value`` copied from a stored verdict into a new child, or None when
    no response could carry it, or it nests too deep to build the child: a bad
    stored verdict must not make its child unreadable too, nor stop it being
    written [opensrm-68mwp]."""
    bad = unsendable_field({"value": value}) or child_value_problem("value", value)
    return None if bad else value


def _child_values_refusal(body: dict, fields: tuple[str, ...]) -> JSONResponse | None:
    """422 for the first of ``fields``, which go into the child verdict this
    body asks for, that the child could not be built from; else None."""
    for field in fields:
        problem = child_value_problem(field, body.get(field))
        if problem is not None:
            return _field_refusal(field, problem)
    return None


def _field_refusal(field: str, message: str) -> JSONResponse:
    """422 ``invalid_json`` for one field of a body that asks for a child."""
    return JSONResponse(
        {"error": "invalid_json", "detail": {"fields": [field], "message": message}},
        status_code=422,
    )


def _outcome_columns_refusal(body: dict) -> JSONResponse | None:
    """422 for an ``id`` or a ``pipeline_latency_ms`` that the child's row
    could not hold, or a ``pipeline_latency_ms`` that is not a number; else
    None. For both, null counts as absent [opensrm-jm60b]."""
    problem = column_problem(body.get("id"))
    if problem is not None:
        return _field_refusal("id", f"id {problem}")
    latency = body.get("pipeline_latency_ms")
    if latency is None:
        return None
    if isinstance(latency, bool) or not isinstance(latency, (int, float)):
        problem = "must be a number"
    else:
        problem = column_problem(latency)
    if problem is not None:
        return _field_refusal("pipeline_latency_ms", f"pipeline_latency_ms {problem}")
    return None


async def post_verdict_outcome(request: Request) -> JSONResponse:
    """Resolve a verdict's outcome by creating a NEW outcome_resolution verdict.

    The original verdict is NEVER mutated. The child names it by an
    ``outcome_of`` relation (and in ``parent_ids``, a lineage link);
    reads of the original then carry the outcome in effect.
    """
    original_id = request.path_params["verdict_id"]
    store = _get_store()

    original = store.get_verdict(original_id)
    if original is None:
        return JSONResponse(
            {"error": "not_found", "detail": {"id": original_id}},
            status_code=404,
        )

    body, err = await _parse_json_body(request)
    if err:
        return err

    err = (_child_values_refusal(body, ("outcome_status", "resolution", "reasoning"))
           or _outcome_columns_refusal(body))
    if err:
        return err

    child_id = _outcome_child_id(original_id, body)
    try:
        result = store.record_outcome(
            original_id,
            child_id,
            lambda current: _stamped(
                _outcome_child(original_id, current, body, child_id=child_id), request),
        )
    except Exception as e:
        return _store_error_response("post_verdict_outcome", e, verdict_id=child_id)

    if result == OUTCOME_NOT_FOUND:
        # Deleted (retention) between the read above and the write.
        return JSONResponse(
            {"error": "not_found", "detail": {"id": original_id}}, status_code=404)
    if result == OUTCOME_DUPLICATE:
        return JSONResponse(
            {"error": "duplicate", "detail": {"id": child_id}}, status_code=409)
    if result == OUTCOME_NOT_OPEN:
        # The outcome in effect is not pending: an override or another
        # outcome is already in effect, and this one would replace it on
        # every read [opensrm-c4f3]. No detail, as override_not_open.
        logger.warning("outcome_blocked_by_status", verdict_id=original_id)
        return JSONResponse({"error": "outcome_not_open"}, status_code=422)
    return JSONResponse({"id": child_id}, status_code=201)


async def post_verdict_override(request: Request) -> JSONResponse:
    """Record an operator override as a child verdict [opensrm-9pz6].

    The original is never mutated: the override is a child naming it by
    ``reverses`` and ``outcome_of`` (see _override_child), written by
    Store.record_override, which checks and writes in one transaction.
    Used by the override-adapter sidecar.
    """
    verdict_id = request.path_params["verdict_id"]
    body, err = await _parse_json_body(request)
    if err:
        return err

    err = _child_values_refusal(
        body, ("corrected_action", "reviewer", "reason", "source_system"))
    if err:
        return err

    # Coerce ISO timestamp string to datetime so OverrideEvent.__post_init__
    # can validate tzinfo. JSON wire format sends strings; OverrideEvent
    # expects a tz-aware datetime object.
    parsed_body = dict(body)
    if isinstance(parsed_body.get("timestamp"), str):
        try:
            parsed_body["timestamp"] = datetime.fromisoformat(parsed_body["timestamp"])
        except ValueError as exc:
            return JSONResponse(
                {"error": "validation_error", "detail": str(exc)},
                status_code=422,
            )

    try:
        event = OverrideEvent(**parsed_body)
    except (TypeError, ValueError) as exc:
        return JSONResponse(
            {"error": "validation_error", "detail": str(exc)},
            status_code=422,
        )

    store = _get_store()
    original = store.get_verdict(verdict_id)
    if original is None:
        return JSONResponse({"error": "verdict_not_found"}, status_code=404)

    # The path is the verdict id; the body names the decision. That is the
    # verdict's stored decision_id when it has one, else (back-compat) the
    # verdict id itself (ruling 2026-12-08). decision_id never changes once
    # stored, so reading it outside record_override's transaction is safe.
    stored_decision = original.get("decision_id")
    expected = (
        stored_decision
        if isinstance(stored_decision, str) and stored_decision
        else verdict_id
    )
    if event.decision_id != expected:
        return JSONResponse(
            {"error": "decision_id_mismatch",
             "detail": {"path": verdict_id, "body": event.decision_id}},
            status_code=400,
        )

    override = build_override(event, OVERRIDE_PRIVACY)
    try:
        result = store.record_override(
            verdict_id,
            override,
            lambda current: _stamped(
                _override_child(verdict_id, current, event, override), request
            ),
        )
    except Exception as e:
        return _store_error_response("post_verdict_override", e, verdict_id=verdict_id)

    if result == OVERRIDE_NOT_FOUND:
        return JSONResponse({"error": "verdict_not_found"}, status_code=404)
    if result == OVERRIDE_CONFLICT:
        logger.warning(
            "override_conflicts_with_existing",
            verdict_id=verdict_id,
            source_system=event.source_system,
        )
        return JSONResponse({"error": "conflict"}, status_code=409)
    if result == OVERRIDE_NOT_OPEN:
        # Logged as override_blocked_by_status, the name nthlayer-common's
        # override ingestion logs for the same refusal; the wire code below
        # is override_not_open. Grep for either [opensrm-j6n1].
        logger.warning(
            "override_blocked_by_status",
            verdict_id=verdict_id,
            source_system=event.source_system,
        )
        # Its own code, not validation_error: the body was valid, the
        # outcome in effect is not open for override [opensrm-921s].
        return JSONResponse({"error": "override_not_open"}, status_code=422)
    # OVERRIDE_RECORDED, or OVERRIDE_REPLAYED (identical replay, nothing written).
    return JSONResponse({"id": verdict_id, "status": "overridden"}, status_code=200)


# -- Assessments --

async def post_assessment(request: Request) -> JSONResponse:
    """Create an assessment.

    Accepts either a CloudEvents v1.0 envelope (auto-detected by
    ``specversion``) or a raw assessment dict. See ``_unwrap_envelope``
    for the error contract.
    """
    body, err = await _parse_json_body(request, check_sendable=False)
    if err:
        return err

    if _looks_like_envelope(body):
        record, env_err = _unwrap_envelope(body)
        if env_err:
            return env_err
        envelope_version: str | None = "1.0"
    else:
        record = body
        envelope_version = None

    err = _validate_record(
        record, ("id", "service", "kind", "created_at"),
        error_code="assessment_invalid",
        envelope_version=envelope_version,
    )
    if err:
        return err

    record = _stamped(record, request)
    try:
        result = _get_store().put_assessment_once(record)
    except RecordConflict as conflict:
        return _conflict_response(conflict)
    except Exception as e:
        return _store_error_response("post_assessment", e, assessment_id=record.get("id"))
    if result == PUT_DUPLICATE:
        return JSONResponse({"id": record["id"], "duplicate": True}, status_code=200)
    return JSONResponse({"id": record["id"]}, status_code=201)


async def get_assessments(request: Request) -> JSONResponse:
    """Query assessments with optional filters."""
    store = _get_store()
    params = request.query_params
    limit, err = _parse_int_param(params, "limit", 100, max_value=LIMIT_CAP)
    if err:
        return err
    results = store.query_assessments(
        service=params.get("service"),
        kind=params.get("kind"),
        limit=limit,
    )
    return JSONResponse(results)


async def get_assessment(request: Request) -> JSONResponse:
    """Get a single assessment by ID."""
    aid = request.path_params["assessment_id"]
    try:
        result = _get_store().get_assessment(aid)
        if result is None:
            return JSONResponse(
                {"error": "not_found", "detail": {"id": aid}},
                status_code=404,
            )
        return JSONResponse(result)
    except Exception as e:  # also a stored record that JSONResponse cannot encode
        return _store_error_response("get_assessment", e, assessment_id=aid)


# -- Deploy and config changes (opensrm-l6qh.2) --


async def post_change(request: Request) -> JSONResponse:
    """Store a deploy, config, flag or infra change.

    Envelope or raw dict, as POST /assessments. The record is validated by
    nthlayer-common's parse_change (422 ``change_invalid`` naming the
    field); core sets ``received_at``, never the sender. 201 for a new id,
    200 ``duplicate`` for the same id with identical content (a retry),
    409 ``change_conflict`` for the same id with different content.
    """
    body, err = await _parse_json_body(request, check_sendable=False)
    if err:
        return err

    if _looks_like_envelope(body):
        record, env_err = _unwrap_envelope(body)
        if env_err:
            return env_err
        envelope_version: str | None = "1.0"
    else:
        record = body
        envelope_version = None

    try:
        change = change_to_dict(parse_change(record))
    except ChangeValidationError as e:
        return JSONResponse(
            {
                "error": "change_invalid",
                "detail": {"field": e.field, "message": str(e)},
                "envelope_version": envelope_version,
            },
            status_code=422,
        )
    unsendable = unsendable_field(change)
    if unsendable is not None:
        field, message = unsendable
        return JSONResponse(
            {
                "error": "change_invalid",
                "detail": {"field": field, "message": message},
                "envelope_version": envelope_version,
            },
            status_code=422,
        )
    change["received_at"] = datetime.now(timezone.utc).isoformat()
    change = _stamped(change, request)

    try:
        outcome = _get_store().put_change(change)
    except ChangeConflict as e:
        # A sender reusing an id for a different change; the operator needs
        # the id to find the sender [opensrm-8t9x].
        logger.info("change_conflict", change_id=e.change_id)
        return JSONResponse(
            {"error": "change_conflict", "detail": {"id": e.change_id}},
            status_code=409,
        )
    except Exception as e:
        return _store_error_response("post_change", e, change_id=change["id"])
    if outcome == PUT_DUPLICATE:
        return JSONResponse({"id": change["id"], "duplicate": True}, status_code=200)
    return JSONResponse({"id": change["id"]}, status_code=201)


_SQLITE_MAX_INT = 2**63 - 1


def _change_query_invalid(param: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": "change_query_invalid", "detail": {"param": param, "message": message}},
        status_code=422,
    )


async def get_changes(request: Request) -> JSONResponse:
    """Changes to any of the ``service`` params in an inclusive time range.

    ``service`` (repeatable), ``occurred_after`` and ``occurred_before``
    are required. ``limit`` is capped at LIMIT_CAP; ``truncated`` is
    computed against the capped limit, and ``next_offset`` says where the
    next page starts, so no row is dropped without the caller knowing.
    """
    params = request.query_params
    services = [s for s in params.getlist("service") if s]
    environment = params.get("environment")
    if environment == "":
        # common's parse_change refuses an empty environment, so none is
        # stored; an empty filter could only ever match nothing.
        return _change_query_invalid("environment", "must not be empty")
    if not services:
        return _change_query_invalid("service", "at least one service is required")
    bounds: dict[str, str] = {}
    for name in ("occurred_after", "occurred_before"):
        value = params.get(name)
        if not value:
            return _change_query_invalid(name, "required")
        try:
            # The store's own normaliser, so the two cannot disagree on a
            # bound; query_changes normalises again, which leaves a key as is.
            bounds[name] = utc_key(value)
        except ValueError as e:
            return _change_query_invalid(name, str(e))
    limit, err = _parse_int_param(params, "limit", 100, max_value=LIMIT_CAP)
    if err:
        return err
    if limit < 1:
        # limit=0 would report truncated with next_offset == offset, and a
        # caller paging by next_offset would never advance.
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {"param": "limit", "message": "must be at least 1"}},
            status_code=422,
        )
    offset, err = _parse_int_param(params, "offset", 0)
    if err:
        return err
    if offset > _SQLITE_MAX_INT:
        # SQLite integers are 64-bit; a larger offset would be a 500.
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {"param": "offset", "message": "too large"}},
            status_code=422,
        )

    try:
        rows, truncated = _get_store().query_changes(
            services=services,
            occurred_after=bounds["occurred_after"],
            occurred_before=bounds["occurred_before"],
            environment=environment,
            limit=limit,
            offset=offset,
        )
    except Exception as e:
        return _store_error_response("get_changes", e)
    return JSONResponse({
        "changes": rows,
        "truncated": truncated,
        "next_offset": offset + len(rows) if truncated else None,
    })


# -- Change feed (opensrm-8fn6) --

# Longest a GET /events long-poll waits; larger waits are clamped, as limit
# is. Long enough to make an idle consumer cheap, short enough for proxies.
EVENTS_WAIT_CAP = 30
# While waiting, re-read at least this often: a commit the in-process waker
# did not hear about (another Store on the same file) is still seen.
EVENTS_POLL_SECONDS = 1.0


class _FeedWaiters:
    """Wakes GET /events long-polls when a commit moves the feed.

    The store calls ``notify`` on the committing thread, so each waiter is
    woken through its own loop's ``call_soon_threadsafe``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self._stores: weakref.WeakSet[Store] = weakref.WeakSet()

    def attach(self, store: Store) -> None:
        with self._lock:
            if store in self._stores:
                return
            self._stores.add(store)
        store.add_event_listener(self.notify)

    def notify(self) -> None:
        with self._lock:
            waiters = list(self._waiters)
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # that request's loop has closed
                pass

    @contextlib.contextmanager
    def waiter(self):
        entry = (asyncio.get_running_loop(), asyncio.Event())
        with self._lock:
            self._waiters.add(entry)
        try:
            yield entry[1]
        finally:
            with self._lock:
                self._waiters.discard(entry)


_feed_waiters = _FeedWaiters()


def _invalid_parameter(param: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": "invalid_parameter", "detail": {"param": param, "message": message}},
        status_code=422,
    )


def _parse_names(
    params, param: str, allowed: tuple[str, ...],
) -> tuple[tuple[str, ...] | None, JSONResponse | None]:
    """``param`` repeated or comma-separated; None when it is absent."""
    raw = [part.strip() for value in params.getlist(param) for part in value.split(",")]
    if not raw:
        return None, None
    names = tuple(dict.fromkeys(n for n in raw if n))
    if not names:
        return None, _invalid_parameter(param, f"must name at least one of {list(allowed)}")
    unknown = [n for n in names if n not in allowed]
    if unknown:
        return None, _invalid_parameter(
            param, f"unknown {param} {unknown}; allowed: {list(allowed)}")
    return names, None


async def get_events(request: Request) -> JSONResponse:
    """The change feed: rows with seq > ``after``, oldest first.

    With none to return and ``wait`` > 0, long-polls up to ``wait`` seconds
    (capped at EVENTS_WAIT_CAP) and answers as soon as a commit adds one.
    ``next`` is the cursor for the following call: the last row's seq, or
    ``after`` when there are none (workers-event-triggered-reconcilers.md
    item 1). ``last_seq`` is the newest seq assigned, of any kind: a cursor
    past it (a store restored from a backup) is answered at once, without
    waiting, so the caller can tell it from being caught up [opensrm-s11x].
    ``include=record`` adds each row's ``record`` as its own route returns it
    now, or null (see ``Store.feed_records``) [opensrm-ppv4y].
    """
    params = request.query_params
    after, err = _parse_int_param(params, "after", 0)
    if err:
        return err
    if after > _SQLITE_MAX_INT:
        return _invalid_parameter("after", "too large")
    limit, err = _parse_int_param(params, "limit", 100, max_value=LIMIT_CAP)
    if err:
        return err
    if limit < 1:
        return _invalid_parameter("limit", "must be at least 1")
    wait, err = _parse_int_param(params, "wait", 0, max_value=EVENTS_WAIT_CAP)
    if err:
        return err
    kinds, err = _parse_names(params, "kinds", EVENT_KINDS)
    if err:
        return err
    include, err = _parse_names(params, "include", ("record",))
    if err:
        return err

    store = _get_store()

    def read() -> list[dict]:
        return store.events_after(after, kinds=kinds, limit=limit)

    try:
        rows = read()
        if not rows and wait > 0 and after <= store.last_seq():
            _feed_waiters.attach(store)
            deadline = time.monotonic() + wait
            with _feed_waiters.waiter() as woken:
                while True:
                    # Clear, then read: a commit after the read sets the
                    # event again, so no wake-up falls between the two.
                    woken.clear()
                    rows = read()
                    remaining = deadline - time.monotonic()
                    if rows or remaining <= 0:
                        break
                    try:
                        await asyncio.wait_for(
                            woken.wait(), timeout=min(remaining, EVENTS_POLL_SECONDS))
                    except asyncio.TimeoutError:
                        pass
        if include:
            records = store.feed_records(rows)
            rows = [{**row, "record": record}
                    for row, record in zip(rows, records, strict=True)]
        # Read after the rows: seq only grows, so it is never below next.
        last_seq = store.last_seq()
    except Exception as e:
        return _store_error_response("get_events", e)
    return JSONResponse({
        "events": rows, "next": rows[-1]["seq"] if rows else after, "last_seq": last_seq})


# -- Cases --

# Priority derivation: blast_radius × incident context.
# Production with active incident = P0 (immediate human action, real user impact).
# Production without incident = P1 (routine approval, not urgent).
# Staging caps at P1 even during incidents (blast radius bounded to internal testers).
# Dev, ephemeral, or unspecified = P3.
_PRIORITY_MAP = {
    ("production", True): "P0",
    ("production", False): "P1",
    ("staging", True): "P1",
    ("staging", False): "P2",
}
_DEFAULT_PRIORITY = "P3"  # dev, ephemeral, or unspecified


def _derive_priority(blast_radius: str | None, has_active_incident: bool) -> str:
    """Derive case priority from blast_radius and incident context."""
    if blast_radius is None:
        return _DEFAULT_PRIORITY
    return _PRIORITY_MAP.get((blast_radius, has_active_incident), _DEFAULT_PRIORITY)


# The optional fields POST /cases checks when sent, with the JSON type each
# must have: the stored creation strings [opensrm-eq8w], then the priority
# inputs CaseCreate types [opensrm-h45f]. isinstance is exact for these: a
# bool is not a str, and an int is not a bool.
_CASE_OPTIONAL_FIELD_TYPES: dict[str, type] = {
    **{f: str for f in CASE_OPTIONAL_STRING_FIELDS},
    "blast_radius": str,
    "has_active_incident": bool,
}


async def post_case(request: Request) -> JSONResponse:
    """Create a case from an underlying verdict."""
    body, err = await _parse_json_body(request, check_sendable=False)
    if err:
        return err

    # A null, non-string or blank required field is missing, as on POST
    # /verdicts [opensrm-22dt, opensrm-h45f]. An optional creation field, when
    # sent, must be a string too: cases stores them as TEXT, so a number would
    # read back as text and its own repeat would compare as a conflict
    # [opensrm-eq8w]. The priority inputs, when sent, must have the types
    # CaseCreate declares: a list or object blast_radius made the priority
    # lookup raise (unhashable), a 500 [opensrm-h45f].
    required = ("id", "kind", "created_at", "underlying_verdict")
    missing = _missing_strings(body, required)
    if missing:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": missing}},
            status_code=422,
        )
    invalid = [f for f, kind in _CASE_OPTIONAL_FIELD_TYPES.items()
               if body.get(f) is not None and not isinstance(body[f], kind)]
    if invalid:
        return JSONResponse(
            {"error": "case_invalid", "detail": {"fields": invalid}},
            status_code=422,
        )
    unsendable = unsendable_field(body)
    if unsendable is not None:
        field, message = unsendable
        return JSONResponse(
            {"error": "case_invalid", "detail": {"fields": [field], "message": message}},
            status_code=422,
        )

    # Derive priority if not explicitly provided (null counts as not provided,
    # for priority and for either input)
    if body.get("priority") is None:
        body["priority"] = _derive_priority(
            body.get("blast_radius"),
            body.get("has_active_incident") or False,
        )

    try:
        result = _get_store().put_case_once(body, recorded_by=_principal_name(request))
    except RecordConflict as conflict:
        return _conflict_response(conflict)
    except Exception as e:
        return _store_error_response("post_case", e, case_id=body.get("id"))
    if result == PUT_DUPLICATE:
        return JSONResponse(
            {"id": body["id"], "priority": body["priority"], "duplicate": True}, status_code=200)
    return JSONResponse({"id": body["id"], "priority": body["priority"]}, status_code=201)


async def get_cases(request: Request) -> JSONResponse:
    """Query cases with optional filters."""
    store = _get_store()
    params = request.query_params
    limit, err = _parse_int_param(params, "limit", 100, max_value=LIMIT_CAP)
    if err:
        return err
    results = store.query_cases(
        state=params.get("state"),
        priority=params.get("priority"),
        service=params.get("service"),
        limit=limit,
    )
    return JSONResponse(results)


async def get_case(request: Request) -> JSONResponse:
    """Get a single case by ID."""
    cid = request.path_params["case_id"]
    store = _get_store()
    result = store.get_case(cid)
    if result is None:
        return JSONResponse(
            {"error": "not_found", "detail": {"id": cid}},
            status_code=404,
        )
    return JSONResponse(result)


async def put_case_lease(request: Request) -> JSONResponse:
    """Acquire a lease on a case. Atomic — exactly one concurrent request succeeds."""
    cid = request.path_params["case_id"]
    body, err = await _parse_json_body(request)
    if err:
        return err

    holder = body.get("holder")
    expires_at = body.get("expires_at")
    if not holder or not expires_at:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": [f for f in ("holder", "expires_at") if not body.get(f)]}},
            status_code=422,
        )

    # Validate expires_at is in the future
    try:
        lease_expiry = datetime.fromisoformat(expires_at)
        if lease_expiry.tzinfo is None:
            lease_expiry = lease_expiry.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {"param": "expires_at", "message": "must be a valid ISO timestamp"}},
            status_code=422,
        )
    if lease_expiry <= datetime.now(timezone.utc):
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {"param": "expires_at", "message": "must be in the future"}},
            status_code=422,
        )

    store = _get_store()

    # Verify case exists
    case = store.get_case(cid)
    if case is None:
        return JSONResponse(
            {"error": "not_found", "detail": {"id": cid}},
            status_code=404,
        )

    acquired = store.acquire_lease(cid, holder, expires_at, recorded_by=_principal_name(request))
    if acquired:
        return JSONResponse({"leased": True, "holder": holder}, status_code=200)
    return JSONResponse(
        {"error": "lease_conflict", "detail": {"id": cid, "message": "Case already leased by another operator"}},
        status_code=409,
    )


async def delete_case_lease(request: Request) -> JSONResponse:
    """Release a lease on a case. Any caller can release — admin-level operation."""
    cid = request.path_params["case_id"]
    store = _get_store()
    case = store.get_case(cid)
    if case is None:
        return JSONResponse(
            {"error": "not_found", "detail": {"id": cid}},
            status_code=404,
        )
    store.release_lease(cid)
    return JSONResponse({"released": True}, status_code=200)


# -- Named leases (opensrm-s85o) --

# Longest a named lease may be taken for: a crashed holder frees the lease
# within this, so a standby takes over within it (decision item 3).
LEASE_TTL_CAP = 3600
# Longest holder id accepted; a process identity, not free text.
LEASE_HOLDER_MAX = 256
# A lease name's cap, as a holder's [opensrm-s11x]. A name with "/" never
# reaches these routes: Starlette decodes %2F before routing [opensrm-lvbw].
LEASE_NAME_MAX = 256


def _lease_name_error(name: str, param: str = "name") -> JSONResponse | None:
    if len(name) > LEASE_NAME_MAX:
        return _invalid_parameter(param, f"at most {LEASE_NAME_MAX} characters")
    return None


def _lease_view(row: dict, status: str | None = None) -> dict:
    view = {k: row[k] for k in ("name", "holder", "acquired_at", "renewed_at", "expires_at")}
    if status is not None:
        view["status"] = status
    return view


def _lease_held(row: dict) -> JSONResponse:
    return JSONResponse(
        {"error": "lease_held", "detail": {
            "name": row["name"], "holder": row["holder"], "expires_at": row["expires_at"]}},
        status_code=409,
    )


def _lease_not_held(name: str, current: dict | None) -> JSONResponse:
    """A write's claim on ``name`` fails; ``current`` is who holds it, if anyone."""
    row = current or {}
    return JSONResponse(
        {"error": "lease_not_held", "detail": {
            "name": name, "holder": row.get("holder"), "expires_at": row.get("expires_at")}},
        status_code=409,
    )


def _lease_holder_error(holder: object) -> JSONResponse | None:
    if not isinstance(holder, str) or not holder.strip():
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": ["holder"]}}, status_code=422)
    if len(holder) > LEASE_HOLDER_MAX:
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {
                "param": "holder", "message": f"at most {LEASE_HOLDER_MAX} characters"}},
            status_code=422,
        )
    return None


async def post_lease(request: Request) -> JSONResponse:
    """Take or renew the named lease for ``ttl_seconds`` from core's clock.

    200 ``granted`` or ``renewed`` (the same holder again extends it), 409
    ``lease_held`` naming the holder and its expiry when another holds it.
    Any number of workers processes may ask; one holds each lease
    (workers-event-triggered-reconcilers.md item 3)."""
    name = request.path_params["name"]
    err = _lease_name_error(name)
    if err:
        return err
    body, err = await _parse_json_body(request)
    if err:
        return err
    missing = [f for f in ("holder", "ttl_seconds") if body.get(f) in (None, "")]
    if missing:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": missing}}, status_code=422)
    holder = body["holder"]
    err = _lease_holder_error(holder)
    if err:
        return err
    ttl = body["ttl_seconds"]
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= LEASE_TTL_CAP:
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {
                "param": "ttl_seconds", "message": f"must be an integer from 1 to {LEASE_TTL_CAP}"}},
            status_code=422,
        )
    try:
        result, row = _get_store().acquire_named_lease(
            name, holder, ttl, recorded_by=_principal_name(request))
    except Exception as e:
        return _store_error_response("post_lease", e, name=name)
    if result == LEASE_HELD:
        return _lease_held(row)
    status = {LEASE_GRANTED: "granted", LEASE_RENEWED: "renewed"}[result]
    return JSONResponse(_lease_view(row, status), status_code=200)


async def delete_lease(request: Request) -> JSONResponse:
    """Give up the named lease: only its holder may (``holder`` query
    parameter). 200 released, 409 ``lease_held`` when another holds it, 404
    when no one does."""
    name = request.path_params["name"]
    err = _lease_name_error(name)
    if err:
        return err
    holder = request.query_params.get("holder")
    err = _lease_holder_error(holder)
    if err:
        return err
    try:
        result, row = _get_store().release_named_lease(name, holder)
    except Exception as e:
        return _store_error_response("delete_lease", e, name=name)
    if result == LEASE_NOT_FOUND:
        return JSONResponse({"error": "not_found", "detail": {"name": name}}, status_code=404)
    if result == LEASE_HELD:
        return _lease_held(row)
    return JSONResponse({"released": True, "name": name}, status_code=200)


async def get_lease(request: Request) -> JSONResponse:
    """The named lease while someone holds it; 404 once it expired."""
    name = request.path_params["name"]
    err = _lease_name_error(name)
    if err:
        return err
    try:
        row = _get_store().get_named_lease(name)
    except Exception as e:
        return _store_error_response("get_lease", e, name=name)
    if row is None:
        return JSONResponse({"error": "not_found", "detail": {"name": name}}, status_code=404)
    return JSONResponse(_lease_view(row), status_code=200)


async def put_case_resolve(request: Request) -> JSONResponse:
    """Resolve a case with a resolution verdict."""
    cid = request.path_params["case_id"]
    body, err = await _parse_json_body(request)
    if err:
        return err

    resolution_id = body.get("resolution_id")
    if not resolution_id:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": ["resolution_id"]}},
            status_code=422,
        )

    store = _get_store()
    case = store.get_case(cid)
    if case is None:
        return JSONResponse(
            {"error": "not_found", "detail": {"id": cid}},
            status_code=404,
        )

    # Atomic resolve with state guard — prevents race condition and double-resolve
    resolved = store.resolve_case(cid, resolution_id, recorded_by=_principal_name(request))
    if not resolved:
        return JSONResponse(
            {"error": "already_resolved", "detail": {"id": cid, "resolution_id": case.get("resolution_id")}},
            status_code=409,
        )
    return JSONResponse({"resolved": True, "resolution_id": resolution_id}, status_code=200)


# -- Change Freezes --

async def post_change_freeze(request: Request) -> JSONResponse:
    """Declare a change freeze."""
    body, err = await _parse_json_body(request)
    if err:
        return err

    required = ("name", "declared_by", "declared_at", "active_from", "active_until")
    missing = [f for f in required if f not in body]
    if missing:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": missing}},
            status_code=422,
        )

    # Validate temporal ordering
    try:
        from_dt = datetime.fromisoformat(body["active_from"])
        until_dt = datetime.fromisoformat(body["active_until"])
    except (ValueError, TypeError):
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {"message": "active_from and active_until must be valid ISO timestamps"}},
            status_code=422,
        )
    if until_dt <= from_dt:
        return JSONResponse(
            {"error": "invalid_parameter", "detail": {"message": "active_until must be after active_from"}},
            status_code=422,
        )

    body = _stamped(body, request)
    try:
        store = _get_store()
        name = store.put_change_freeze(body)
        return JSONResponse({"name": name}, status_code=201)
    except Exception as e:
        if "UNIQUE constraint" in str(e):
            return JSONResponse(
                {"error": "duplicate", "detail": {"name": body.get("name")}},
                status_code=409,
            )
        return _store_error_response("post_change_freeze", e, freeze_name=body.get("name"))


async def get_change_freezes(request: Request) -> JSONResponse:
    """Get active change freezes."""
    store = _get_store()
    freezes = store.get_active_freezes()
    return JSONResponse(freezes)


async def put_change_freeze_lift(request: Request) -> JSONResponse:
    """Lift a change freeze early."""
    name = request.path_params["freeze_name"]
    body, err = await _parse_json_body(request)
    if err:
        return err

    lifted_by = body.get("lifted_by")
    if not lifted_by:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": ["lifted_by"]}},
            status_code=422,
        )

    store = _get_store()
    lifted = store.lift_change_freeze(name, lifted_by, recorded_by=_principal_name(request))
    if not lifted:
        return JSONResponse(
            {"error": "not_found", "detail": {"name": name}},
            status_code=404,
        )
    return JSONResponse({"lifted": True, "name": name}, status_code=200)


# -- Heartbeats --

async def post_heartbeat(request: Request) -> JSONResponse:
    """Record a heartbeat from a component."""
    body, err = await _parse_json_body(request)
    if err:
        return err

    component = body.get("component")
    instance_id = body.get("instance_id")
    if not component or not instance_id:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": [f for f in ("component", "instance_id") if not body.get(f)]}},
            status_code=422,
        )

    store = _get_store()
    store.put_heartbeat(component, instance_id, body.get("state"), recorded_by=_principal_name(request))
    return JSONResponse({"ok": True}, status_code=200)


async def get_heartbeats(request: Request) -> JSONResponse:
    """Get all heartbeats with computed health status.

    Components with no heartbeat for 30s are marked degraded.
    """
    store = _get_store()
    params = request.query_params
    threshold, err = _parse_int_param(params, "threshold", 30)
    if err:
        return err
    heartbeats = store.get_heartbeats_with_health(degraded_threshold_seconds=threshold)
    return JSONResponse(heartbeats)


async def get_manifests(request: Request) -> JSONResponse:
    """List all loaded manifests."""
    catalogue = _get_catalogue()
    return JSONResponse(catalogue.to_dict_list())


async def get_manifest(request: Request) -> JSONResponse:
    """Get a single manifest by service name."""
    service = request.path_params["service"]
    catalogue = _get_catalogue()
    manifest = catalogue.get(service)
    if manifest is None:
        return JSONResponse(
            {"error": "not_found", "detail": {"service": service}},
            status_code=404,
        )
    return JSONResponse(manifest_to_dict(manifest))


async def post_manifests_reload(request: Request) -> JSONResponse:
    """Trigger a catalogue reload. Returns list of changed service names."""
    catalogue = _get_catalogue()
    changed = catalogue.poll()
    return JSONResponse({"changed": changed, "total": len(catalogue.list_all())})


async def post_suppression(request: Request) -> JSONResponse:
    """Record a suppressed verdict with reason.

    Workers report suppressed verdicts (active_incident, dedup, hysteresis)
    so the suppression audit trail is visible to operators.
    """
    body, err = await _parse_json_body(request)
    if err:
        return err

    required = ("component", "reason", "suppressed_verdict_id")
    missing = [f for f in required if not body.get(f)]
    if missing:
        return JSONResponse(
            {"error": "missing_fields", "detail": {"fields": missing}},
            status_code=422,
        )

    store = _get_store()
    row_id = store.put_suppression(
        component=body["component"],
        reason=body["reason"],
        suppressed_verdict_id=body["suppressed_verdict_id"],
        related_verdict_id=body.get("related_verdict_id"),
        suppressed_at=body.get("suppressed_at"),
        recorded_by=_principal_name(request),
    )
    return JSONResponse({"id": row_id}, status_code=201)


async def get_suppressions(request: Request) -> JSONResponse:
    """Query suppressions with optional filters."""
    store = _get_store()
    params = request.query_params
    limit, err = _parse_int_param(params, "limit", 100, max_value=LIMIT_CAP)
    if err:
        return err
    results = store.query_suppressions(
        component=params.get("component"),
        created_after=params.get("created_after"),
        created_before=params.get("created_before"),
        limit=limit,
    )
    return JSONResponse(results)


def _claimed_lease(params) -> tuple[tuple[str, str] | None, JSONResponse | None]:
    """The ``(lease, holder)`` a save names, or None when it names neither.

    Half a claim is refused, never read as none: that would store the save
    unchecked."""
    if "lease" not in params and "holder" not in params:
        return None, None
    name, holder = params.get("lease"), params.get("holder")
    if name is None or not name.strip():
        return None, JSONResponse(
            {"error": "missing_fields", "detail": {"fields": ["lease"]}}, status_code=422)
    err = _lease_name_error(name, "lease") or _lease_holder_error(holder)
    return (None, err) if err else ((name, holder), None)


async def put_component_state(request: Request) -> JSONResponse:
    """Save a component's processing state: the whole JSON object, as sent.

    Workers persist state after each cycle for crash recovery. A body that
    could not be returned as sent is refused with 422 and the state stored
    before it stays: one that is not an object, has a top-level
    ``component`` key (GET adds it), nests objects and arrays more than
    MAX_COMPONENT_STATE_DEPTH (512) levels, holds NaN or Infinity, or holds
    text that is not valid Unicode (a lone surrogate).

    A save that names its ``lease`` and ``holder`` is refused with 409
    ``lease_not_held`` unless that holder has the lease as the state is
    written [opensrm-3fw1].
    """
    component = request.path_params["component"]
    lease, err = _claimed_lease(request.query_params)
    if err:
        return err
    body, err = await _parse_json_body(request, check_sendable=False)
    if err:
        return err

    store = _get_store()
    try:
        stored_bytes = store.put_component_state(
            component, body, recorded_by=_principal_name(request), lease=lease)
    except LeaseNotHeld as exc:
        logger.warning(
            "component_state_lease_not_held", component=component, lease=exc.name,
            holder=lease[1], held_by=(exc.current or {}).get("holder"))
        return _lease_not_held(exc.name, exc.current)
    except InvalidComponentState as exc:
        if exc.code == "reserved_key":
            return JSONResponse(
                {"error": "reserved_key",
                 "detail": {"key": COMPONENT_STATE_RESERVED_KEY, "message": str(exc)}},
                status_code=422,
            )
        return JSONResponse(
            {"error": "invalid_json", "detail": {"message": str(exc)}}, status_code=422
        )
    except Exception as e:
        return _store_error_response("put_component_state", e, component=component)
    # No size cap (opensrm-youu): the size is logged so one can be chosen.
    logger.info("component_state_stored", component=component, bytes=stored_bytes)
    return JSONResponse({"ok": True, "component": component}, status_code=200)


async def get_component_state(request: Request) -> JSONResponse:
    """Retrieve component processing state.

    Workers restore state on startup to resume from last checkpoint.
    """
    component = request.path_params["component"]
    store = _get_store()
    state = store.get_component_state(component)
    if state is None:
        return JSONResponse(
            {"error": "not_found", "detail": {"component": component}},
            status_code=404,
        )
    return JSONResponse(state)


async def get_stuck_action_requests(request: Request) -> JSONResponse:
    """Get action_request verdicts that have no corresponding case.

    These indicate a failure in the case-creation pipeline.
    Exposed as a monitoring endpoint — check this to detect silent failures.
    """
    store = _get_store()
    params = request.query_params
    threshold, err = _parse_int_param(params, "threshold", 60)
    if err:
        return err
    stuck = store.get_stuck_action_requests(threshold_seconds=threshold)
    return JSONResponse({"count": len(stuck), "stuck": stuck})


# -- Route table --

routes = [
    Route("/health", health, methods=["GET"]),
    Route("/ready", ready, methods=["GET"]),
    Route("/whoami", whoami, methods=["GET"]),
    Route("/openapi.json", openapi_json, methods=["GET"]),
    # Verdicts (immutable — no PUT/PATCH)
    Route("/verdicts", post_verdict, methods=["POST"]),
    Route("/verdicts", get_verdicts, methods=["GET"]),
    Route("/verdicts/-/noncanonical", get_noncanonical_verdicts, methods=["GET"]),
    Route("/verdicts/{verdict_id}", get_verdict, methods=["GET"]),
    Route("/verdicts/{verdict_id}/ancestors", get_verdict_ancestors, methods=["GET"]),
    Route("/verdicts/{verdict_id}/descendants", get_verdict_descendants, methods=["GET"]),
    Route("/verdicts/{verdict_id}/referrers", get_verdict_referrers, methods=["GET"]),
    Route("/verdicts/{verdict_id}/outcome", post_verdict_outcome, methods=["POST"]),
    Route("/verdicts/{verdict_id}/override", post_verdict_override, methods=["POST"]),
    # Assessments
    Route("/assessments", post_assessment, methods=["POST"]),
    Route("/assessments", get_assessments, methods=["GET"]),
    Route("/assessments/{assessment_id}", get_assessment, methods=["GET"]),

    # Deploy and config changes
    Route("/changes", post_change, methods=["POST"]),
    Route("/changes", get_changes, methods=["GET"]),
    # Change feed
    Route("/events", get_events, methods=["GET"]),
    # Named leases
    Route("/leases/{name}", post_lease, methods=["POST"]),
    Route("/leases/{name}", delete_lease, methods=["DELETE"]),
    Route("/leases/{name}", get_lease, methods=["GET"]),
    # Cases
    Route("/cases", post_case, methods=["POST"]),
    Route("/cases", get_cases, methods=["GET"]),
    Route("/cases/{case_id}", get_case, methods=["GET"]),
    Route("/cases/{case_id}/lease", put_case_lease, methods=["PUT"]),
    Route("/cases/{case_id}/lease", delete_case_lease, methods=["DELETE"]),
    Route("/cases/{case_id}/resolve", put_case_resolve, methods=["PUT"]),
    # Change Freezes
    Route("/change-freezes", post_change_freeze, methods=["POST"]),
    Route("/change-freezes", get_change_freezes, methods=["GET"]),
    Route("/change-freezes/{freeze_name}/lift", put_change_freeze_lift, methods=["PUT"]),
    # Heartbeats
    Route("/heartbeats", post_heartbeat, methods=["POST"]),
    Route("/heartbeats", get_heartbeats, methods=["GET"]),
    # Manifests (literal routes before parameterized)
    Route("/manifests", get_manifests, methods=["GET"]),
    Route("/manifests/-/reload", post_manifests_reload, methods=["POST"]),
    Route("/manifests/{service}", get_manifest, methods=["GET"]),
    # Suppressions
    Route("/suppressions", post_suppression, methods=["POST"]),
    Route("/suppressions", get_suppressions, methods=["GET"]),
    # Component State
    Route("/component-state/{component}", put_component_state, methods=["PUT"]),
    Route("/component-state/{component}", get_component_state, methods=["GET"]),
    # Monitoring
    Route("/monitoring/stuck-action-requests", get_stuck_action_requests, methods=["GET"]),
]

RETENTION_INTERVAL_ENV = "NTHLAYER_RETENTION_INTERVAL_SECONDS"
DEFAULT_RETENTION_INTERVAL = 86400
# A year: past it asyncio.sleep can overflow, and the schedule would die
# silently after its first run.
MAX_RETENTION_INTERVAL = 365 * 86400


def retention_interval() -> int:
    """Seconds between retention runs: the environment's, default a day; 0
    turns the schedule off; at most a year. Anything else raises ValueError, which stops
    startup rather than serving a store that is never pruned
    [opensrm-inf4]."""
    # Spelled out, not RETENTION_INTERVAL_ENV: the deploying.md parity test
    # (test_deploying_doc_parity.py) finds env vars by their literal lookup.
    raw = os.environ.get("NTHLAYER_RETENTION_INTERVAL_SECONDS")
    if raw is None:
        return DEFAULT_RETENTION_INTERVAL
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(
            f"{RETENTION_INTERVAL_ENV} must be a whole number of seconds, got {raw!r}"
        ) from None
    if not 0 <= value <= MAX_RETENTION_INTERVAL:
        raise ValueError(
            f"{RETENTION_INTERVAL_ENV} must be 0 (off) to {MAX_RETENTION_INTERVAL}, got {value}")
    return value


async def run_retention_once() -> dict[str, int] | None:
    """One retention run, off the event loop; the deleted counts, or None
    when it failed. A failure is logged, never raised: the next run tries
    again, and serving goes on [opensrm-inf4]."""
    try:
        deleted = await asyncio.to_thread(_get_store().run_retention)
    except Exception as e:
        logger.error("core_retention_failed", error=str(e), error_type=type(e).__name__)
        return None
    logger.info("core_retention_run", deleted=deleted)
    return deleted


async def _retention_loop(interval: int) -> None:
    """Retention at startup, then every *interval* seconds."""
    while True:
        await run_retention_once()
        await asyncio.sleep(interval)


@contextlib.asynccontextmanager
async def _lifespan(_app: Starlette):
    """Resolve authentication before serving, so a tokens file that cannot
    be read stops startup rather than failing every request with a 500
    (an app served by plain ``uvicorn nthlayer_core.server:app``;
    ``nthlayer-core serve`` has already resolved it) [opensrm-xgm4].

    Then schedule store retention, which nothing ran before [opensrm-inf4];
    a bad interval stops startup. The task is cancelled at shutdown."""
    get_auth()
    interval = retention_interval()
    task = asyncio.create_task(_retention_loop(interval)) if interval else None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


app = Starlette(
    routes=routes, middleware=[Middleware(AuthMiddleware)], lifespan=_lifespan,
)


def run_server(host: str = "127.0.0.1", port: int = 8000, insecure_no_auth: bool = False):
    """Resolve authentication for ``host``, then serve.

    Raises AuthConfigError, before binding, when core must not start: an
    unreadable or malformed tokens file, or a non-loopback bind with no
    tokens and no ``--insecure-no-auth`` [opensrm-xgm4].
    """
    config = resolve_auth(host, insecure_no_auth=insecure_no_auth)
    set_auth(config)
    log_auth_mode(config, host)
    uvicorn.run(app, host=host, port=port)
