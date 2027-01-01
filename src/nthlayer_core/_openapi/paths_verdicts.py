"""OpenAPI spec fragment for /verdicts* routes (opensrm-tu04.1.2).

Documents the eight verdict endpoints exposed by nthlayer-core:

- ``POST /verdicts`` — create an immutable verdict (raw or CloudEvents).
- ``GET /verdicts`` — query with optional filters.
- ``GET /verdicts/{verdict_id}`` — fetch one verdict.
- ``GET /verdicts/{verdict_id}/ancestors`` — lineage upward.
- ``GET /verdicts/{verdict_id}/descendants`` — lineage downward.
- ``GET /verdicts/{verdict_id}/referrers`` — the verdicts naming it by a
  typed relation (opensrm-62qy).
- ``POST /verdicts/{verdict_id}/outcome`` — lineage-style resolution
  (creates a NEW ``outcome_resolution`` verdict naming the original by an
  ``outcome_of`` relation; original is never mutated).
- ``POST /verdicts/{verdict_id}/override`` — records an operator
  override as ONE child naming the original by ``reverses`` and
  ``outcome_of`` (opensrm-9pz6); invoked by the override-adapter
  sidecar. The original is never mutated.

Every verdict read (GET /verdicts, /verdicts/{id}, /ancestors,
/descendants, /referrers) returns the outcome in effect and a ``derived`` block
(opensrm-5lo1).

Contributes the ``Verdict`` and ``EventEnvelope`` component schemas.
All 4xx/5xx responses reference the shared ``ErrorEnvelope`` defined
by the orchestrator.
"""
from __future__ import annotations

from nthlayer_common.verdicts.models import VALID_RELATION_KINDS

PATHS: dict[str, dict] = {
    "/verdicts": {
        "post": {
            "summary": "Create a verdict",
            "description": (
                "Creates a new immutable verdict. The request body is "
                "either a raw verdict dict OR a CloudEvents v1.0 envelope "
                "(auto-detected by the presence of a top-level "
                "``specversion`` field); envelopes are unwrapped before "
                "validation. Returns 422 ``invalid_json`` for malformed JSON, "
                "400 ``envelope_invalid`` if an envelope cannot be unwrapped, "
                "and 422 ``verdict_invalid`` if the inner record fails "
                "required-field validation or carries a ``relations`` value "
                "that is not a list of ``{kind, id, target_kind}`` entries "
                "nthlayer-common's Relation accepts, or that is an outcome or "
                "reversal child (an ``outcome_of`` or ``reverses`` relation, or "
                "type ``outcome_resolution``: those are written by the /outcome "
                "and /override routes, opensrm-bjlu). A repeat of a stored id "
                "with the same content (``recorded_by`` aside, compared as "
                "sent, so a timestamp spelled another way differs) returns "
                "200 ``duplicate: true`` and writes nothing; the same id with "
                "different content returns 409 ``duplicate`` (opensrm-rmf9). "
                "A verdict of type ``approval`` needs the ``operator`` role "
                "(403 otherwise). Verdicts are write-once; subsequent "
                "resolution must use POST /verdicts/{id}/outcome or "
                "POST /verdicts/{id}/override."
            ),
            "operationId": "postVerdict",
            "tags": ["verdicts"],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "anyOf": [
                                {"$ref": "#/components/schemas/Verdict"},
                                {"$ref": "#/components/schemas/EventEnvelope"},
                            ],
                            "description": (
                                "anyOf rather than oneOf: the handler's "
                                "auto-detect uses a non-discriminator sniff "
                                "(presence of ``specversion``); an envelope "
                                "payload may also nominally validate against "
                                "Verdict due to ``additionalProperties: "
                                "true``, so requiring exactly-one would "
                                "produce false negatives."
                            ),
                        },
                    },
                },
            },
            "responses": {
                "200": {
                    "description": (
                        "Verdict already stored with this content: nothing "
                        "written (opensrm-rmf9)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["id", "duplicate"],
                                "properties": {
                                    "id": {"type": "string"},
                                    "duplicate": {"type": "boolean", "const": True},
                                },
                            },
                        },
                    },
                },
                "201": {
                    "description": "Verdict created.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["id"],
                                "properties": {
                                    "id": {"type": "string"},
                                },
                            },
                        },
                    },
                },
                "400": {
                    "description": (
                        "``envelope_invalid`` — CloudEvents envelope could "
                        "not be unwrapped (missing specversion/type/source/"
                        "id, or ``data`` is not a dict)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "403": {
                    "description": (
                        "``forbidden`` — the token's roles do not allow a "
                        "write, or the record's ``type`` is ``approval`` and "
                        "the caller lacks the ``operator`` role (D2 rule 1, "
                        "opensrm-mleh). The role is checked before the id, so "
                        "a refused approval never answers 409."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                            "examples": {"approval_needs_operator": {"value": {
                                "error": "forbidden",
                                "detail": {"required_roles": ["operator"]},
                            }}},
                        },
                    },
                },
                "409": {
                    "description": (
                        "``duplicate`` — verdict id already in the store with "
                        "different content."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "422": {
                    "description": (
                        "``invalid_json`` (malformed body / non-object) or "
                        "``verdict_invalid`` (inner record missing required "
                        "fields: id, type, created_at, each absent, null, "
                        "not a string or blank [opensrm-22dt, opensrm-h45f]; "
                        "or a malformed "
                        "``relations``, reported as ``fields: [relations]`` "
                        "with a ``message``; or an outcome or reversal child, "
                        "reported as ``fields: [relations]`` or ``[type]``, "
                        "opensrm-bjlu; or ``service``, "
                        "``pipeline_latency_ms`` or ``chain_depth`` sent as "
                        "an object, an array or an integer beyond 64 bits, "
                        "or ``parent_ids`` that is not a list of ids, named "
                        "in ``fields`` with a ``message``, opensrm-jm60b; "
                        "or a field no response could carry "
                        "back, named in ``fields`` with a ``message``: it "
                        "holds NaN or Infinity, text that is not valid "
                        "Unicode (a lone surrogate), or objects and arrays "
                        "that nest the record more than 512 levels deep, "
                        "opensrm-68mwp). The envelope path "
                        "carries an ``envelope_version`` field on the error "
                        "body to let callers distinguish raw vs unwrapped."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": (
                        "``internal_error`` — opaque store failure. "
                        "Store/SQLite messages are never surfaced to the "
                        "client (opensrm-9uow.1)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
        "get": {
            "summary": "Query verdicts",
            "description": (
                "Returns an array of verdict records matching the supplied "
                "filters. All filters are optional; with no filters the "
                "store returns the most recent ``limit`` verdicts "
                "(``order=asc`` returns the oldest). Time "
                "filters use ISO-8601 timestamps. A record an older core "
                "stored that no JSON response can carry, or whose outcome in "
                "effect none can, is left out, and the page is filled from "
                "the records after it (opensrm-68mwp)."
            ),
            "operationId": "getVerdicts",
            "tags": ["verdicts"],
            "parameters": [
                {
                    "name": "service",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "string"},
                    "description": "Filter by service name (exact match).",
                },
                {
                    "name": "type",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "string"},
                    "description": (
                        "Filter by verdict type (e.g. slo_status, "
                        "drift_signal, outcome_resolution)."
                    ),
                },
                {
                    "name": "created_after",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "string", "format": "date-time"},
                    "description": "Inclusive lower bound on created_at.",
                },
                {
                    "name": "created_before",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "string", "format": "date-time"},
                    "description": "Exclusive upper bound on created_at.",
                },
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "integer", "default": 100, "minimum": 0, "maximum": 1000},
                    "description": (
                        "Maximum number of records to return. "
                        "``limit=0`` is accepted by the handler and "
                        "returns an empty array (the underlying store "
                        "passes the value to SQL ``LIMIT 0``). The "
                        "server clamps requests above 1000 silently "
                        "(opensrm-tu04.1.2.2); paginate via "
                        "``created_after`` for more."
                    ),
                },
                {
                    "name": "order",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "string", "enum": ["asc", "desc"], "default": "desc"},
                    "description": (
                        "Sort by ``created_at`` then ``id``: ``desc`` "
                        "(newest first, the default) or ``asc`` (oldest "
                        "first, so ``limit`` keeps the oldest of the "
                        "window) [opensrm-6imd]."
                    ),
                },
            ],
            "responses": {
                "200": {
                    "description": "Array of verdict records (possibly empty).",
                    "headers": {
                        "X-Verdict-Order": {
                            "description": (
                                "The order applied, ``asc`` or ``desc``; sent "
                                "on every 200, the default included. A client "
                                "that asked for an order and finds this "
                                "missing or different is talking to a core "
                                "that ignored it."
                            ),
                            "schema": {"type": "string", "enum": ["asc", "desc"]},
                        },
                    },
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "array",
                                "items": {"$ref": "#/components/schemas/Verdict"},
                            },
                        },
                    },
                },
                "422": {
                    "description": (
                        "``invalid_parameter`` — query parameter rejected "
                        "(e.g. non-integer or negative ``limit``, or an "
                        "``order`` other than ``asc``/``desc``)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "``internal_error`` — opaque store failure.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/verdicts/-/noncanonical": {
        "get": {
            "summary": "Count of accepted non-canonical verdict bodies",
            "description": (
                "Per producer and core release: how many POST /verdicts bodies "
                "core accepted (201 or a 200 repeat) that nthlayer-common's "
                "`from_dict` refuses (verdict-wire-shape.md decision 1). "
                "Counted in the write's transaction and kept across restarts; "
                "never pruned. Each such POST is also logged as "
                "`verdict_noncanonical`. The producer is the envelope's "
                "`source`, else the body's `producer.system`, else `unknown`. "
                "Enforcement (opensrm-8qnc) waits for a release with no row "
                "[opensrm-5gpu]."
            ),
            "operationId": "getNoncanonicalVerdicts",
            "tags": ["verdicts"],
            "responses": {
                "200": {
                    "description": "The counts, newest last_seen first.",
                    "content": {"application/json": {
                        "schema": {"$ref": "#/components/schemas/NoncanonicalVerdicts"},
                    }},
                },
                "500": {
                    "description": (
                        "``internal_error`` — opaque store failure. "
                        "Store/SQLite messages are never surfaced to the "
                        "client (opensrm-9uow.1)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/verdicts/{verdict_id}": {
        "get": {
            "summary": "Get a verdict by id",
            "description": (
                "Returns the single verdict record with the given id. "
                "The stored record is immutable; its ``outcome`` is the "
                "outcome in effect derived from its outcome children, and "
                "``derived`` carries ``reversed`` and "
                "``outcome_in_effect_id`` (see the Verdict schema). "
                "Returns 404 if the id is unknown."
            ),
            "operationId": "getVerdictById",
            "tags": ["verdicts"],
            "parameters": [
                {
                    "name": "verdict_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": "Unique verdict id.",
                },
            ],
            "responses": {
                "200": {
                    "description": "The verdict record.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/Verdict"},
                        },
                    },
                },
                "404": {
                    "description": "No verdict with the given id.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Opaque internal_error from the store layer.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/verdicts/{verdict_id}/ancestors": {
        "get": {
            "summary": "Get verdict ancestors",
            "description": (
                "Returns the ancestors of a verdict by walking the "
                "``parent_ids`` chain upward via the lineage index. The "
                "optional ``max_hops`` query parameter caps traversal "
                "depth (0 = unlimited). A verdict an older core stored "
                "that no JSON response can carry is left out "
                "(opensrm-68mwp)."
            ),
            "operationId": "getVerdictAncestors",
            "tags": ["verdicts"],
            "parameters": [
                {
                    "name": "verdict_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": "Verdict id whose ancestors are wanted.",
                },
                {
                    "name": "max_hops",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "integer", "minimum": 0},
                    "description": (
                        "Maximum hops to traverse. Omit (or set to 0) for "
                        "unlimited."
                    ),
                },
            ],
            "responses": {
                "200": {
                    "description": (
                        "Array of ancestor verdict records (possibly empty)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "array",
                                "items": {"$ref": "#/components/schemas/Verdict"},
                            },
                        },
                    },
                },
                "422": {
                    "description": (
                        "``invalid_parameter`` — ``max_hops`` query "
                        "parameter rejected (non-integer or negative)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Opaque internal_error from the store layer.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/verdicts/{verdict_id}/descendants": {
        "get": {
            "summary": "Get verdict descendants",
            "description": (
                "Returns the descendants of a verdict by walking the "
                "lineage index downward (verdicts whose ``parent_ids`` "
                "transitively include this id). A verdict an older core "
                "stored that no JSON response can carry is left out "
                "(opensrm-68mwp)."
            ),
            "operationId": "getVerdictDescendants",
            "tags": ["verdicts"],
            "parameters": [
                {
                    "name": "verdict_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": "Verdict id whose descendants are wanted.",
                },
            ],
            "responses": {
                "200": {
                    "description": (
                        "Array of descendant verdict records (possibly empty)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "array",
                                "items": {"$ref": "#/components/schemas/Verdict"},
                            },
                        },
                    },
                },
                "500": {
                    "description": "Opaque internal_error from the store layer.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/verdicts/{verdict_id}/referrers": {
        "get": {
            "summary": "Get the verdicts naming a verdict by a relation",
            "description": (
                "Returns the verdicts whose ``relations`` name this one, "
                "oldest first (``created_at``, then ``id``): an operator's "
                "note by ``annotates``, an outcome by ``outcome_of``, an "
                "override by ``reverses``. One that names it by several kinds "
                "comes once. ``parent_ids`` is not read: that is the chain, "
                "which ``/descendants`` walks. Every one is returned, with no "
                "``limit``, but a verdict an older core stored that no JSON "
                "response can carry, which is left out (opensrm-68mwp). An id "
                "no verdict names, known or not, is an empty list "
                "(opensrm-62qy)."
            ),
            "operationId": "getVerdictReferrers",
            "tags": ["verdicts"],
            "parameters": [
                {
                    "name": "verdict_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": "Verdict id the relations name.",
                },
                {
                    "name": "kinds",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Only relations of these kinds, repeated or "
                        "comma-separated; absent means every kind. An unknown "
                        "kind is 422."
                    ),
                    "schema": {
                        "type": "array",
                        "items": {"type": "string", "enum": sorted(VALID_RELATION_KINDS)},
                    },
                    "style": "form",
                    "explode": True,
                },
            ],
            "responses": {
                "200": {
                    "description": "Array of verdict records (possibly empty).",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "array",
                                "items": {"$ref": "#/components/schemas/Verdict"},
                            },
                        },
                    },
                },
                "422": {
                    "description": "``invalid_parameter``: ``kinds`` names no kind, or an unknown one.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Opaque internal_error from the store layer.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/verdicts/{verdict_id}/outcome": {
        "post": {
            "summary": "Resolve a verdict's outcome (lineage-style)",
            "description": (
                "Creates a NEW verdict with ``type='outcome_resolution'`` "
                "in the canonical ``to_dict`` shape: producer "
                "``nthlayer-core``, ``outcome.status`` from "
                "``outcome_status`` and ``outcome.resolution`` from "
                "``resolution``, and a ``relations`` entry "
                "``{kind: outcome_of, id: <original_id>, target_kind: "
                "verdict}``. It also carries ``parent_ids=[original_id]``, "
                "and since opensrm-i0jq no top-level ``outcome_status``, "
                "``resolution`` or ``reasoning`` mirror. The "
                "original verdict is never mutated; reads of it return "
                "the outcome in effect (opensrm-5lo1). The new verdict id "
                "defaults to ``out-<original_id>`` if not supplied. "
                "Returns 404 if the original verdict does not exist; 409 ``duplicate`` if the synthesized outcome "
                "id is already taken (checked first, so a retry keeps that "
                "answer); 422 ``outcome_not_open`` if the outcome in effect "
                "is not pending, as on /override (opensrm-c4f3). The check "
                "and the write are one transaction."
            ),
            "operationId": "postVerdictOutcome",
            "tags": ["verdicts"],
            "parameters": [
                {
                    "name": "verdict_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": "Id of the original verdict being resolved.",
                },
            ],
            "requestBody": {
                "required": False,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "id": {
                                    "type": ["string", "null"],
                                    "description": (
                                        "Optional explicit id for the new "
                                        "outcome_resolution verdict. "
                                        "Defaults to ``out-<original_id>``, "
                                        "also when null or blank."
                                    ),
                                },
                                "outcome_status": {
                                    "type": "string",
                                    "description": (
                                        "Outcome status label. Defaults "
                                        "to 'confirmed'."
                                    ),
                                },
                                "resolution": {
                                    "type": "string",
                                    "description": "Free-text resolution summary.",
                                },
                                "reasoning": {
                                    "type": "string",
                                    "description": "Free-text reasoning trace.",
                                },
                                "pipeline_latency_ms": {
                                    "type": ["number", "null"],
                                    "description": (
                                        "Optional end-to-end pipeline "
                                        "latency for telemetry."
                                    ),
                                },
                            },
                        },
                    },
                },
            },
            "responses": {
                "201": {
                    "description": "Outcome_resolution verdict created.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["id"],
                                "properties": {
                                    "id": {"type": "string"},
                                },
                            },
                        },
                    },
                },
                "404": {
                    "description": (
                        "``not_found`` — original verdict id is unknown."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "409": {
                    "description": (
                        "``duplicate`` — synthesized outcome verdict id is "
                        "already in the store."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "422": {
                    "description": (
                        "``invalid_json`` — request body is not a valid "
                        "JSON object, or has a field no response could carry "
                        "back (NaN, Infinity, a lone surrogate, more than 512 "
                        "levels; opensrm-68mwp) or that nests more than 256 "
                        "levels and would go into the new verdict; or "
                        "``pipeline_latency_ms`` is not a number, or is an "
                        "integer beyond 64 bits; or ``id`` is an object, an "
                        "array or an integer beyond 64 bits "
                        "(opensrm-jm60b); or "
                        "``outcome_not_open`` with no "
                        "``detail`` — the outcome in effect is not pending "
                        "(an override or another outcome is in effect), "
                        "nothing written (opensrm-c4f3)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "``internal_error`` — opaque store failure.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/verdicts/{verdict_id}/override": {
        "post": {
            "summary": "Record an operator override as a reversal child",
            "description": (
                "Records the override as ONE child verdict, id "
                "``override-{verdict_id}``, naming the original by a "
                "``reverses`` relation and an ``outcome_of`` relation, "
                "with ``outcome.status`` ``overridden`` and the override "
                "in ``outcome.override``, timestamped at the event's "
                "``timestamp`` (opensrm-9pz6; an override is an "
                "``nthlayer.reversal``, OpenSRM A1 §4.6). The original is "
                "never mutated; reads of it then give ``derived.reversed`` "
                "true and the outcome in effect ``overridden``. Intended "
                "for the override-adapter sidecar — the sidecar is the "
                "privacy boundary, so core trusts the wire "
                "(``pre_redacted=True``, reviewer not hashed). The body's "
                "``decision_id`` must equal the verdict's stored "
                "``decision_id`` when it has one, else the path's "
                "``verdict_id``; otherwise 400 ``decision_id_mismatch``. "
                "Decided on the outcome in effect, in one transaction with "
                "the write: an already-reversed verdict answers 200 to an "
                "identical replay (nothing written) and 409 ``conflict`` "
                "to a different override; an outcome in effect that is not "
                "pending is 422."
            ),
            "operationId": "postVerdictOverride",
            "tags": ["verdicts"],
            "parameters": [
                {
                    "name": "verdict_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                    "description": (
                        "Id of the verdict to override. The body's "
                        "decision_id must be its stored decision_id, or "
                        "this id when it has none."
                    ),
                },
            ],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": [
                                "decision_id", "service", "corrected_action", "reviewer",
                            ],
                            "properties": {
                                "decision_id": {
                                    "type": "string",
                                    "description": (
                                        "The decision being overridden: the "
                                        "verdict's stored decision_id, or "
                                        "the path verdict_id when it has none."
                                    ),
                                },
                                "service": {"type": "string"},
                                "corrected_action": {
                                    "type": "string",
                                    "description": "The action the reviewer substituted.",
                                },
                                "reviewer": {
                                    "type": "string",
                                    "description": (
                                        "Operator identifier (already "
                                        "redacted by the sidecar)."
                                    ),
                                },
                                "original_action": {"type": ["string", "null"]},
                                "reason": {
                                    "type": ["string", "null"],
                                    "description": (
                                        "Operator-supplied rationale "
                                        "(already redacted by the sidecar)."
                                    ),
                                },
                                "confidence_at_decision": {
                                    "type": ["number", "null"],
                                    "minimum": 0,
                                    "maximum": 1,
                                },
                                "source_system": {"type": ["string", "null"]},
                                "timestamp": {
                                    "type": "string",
                                    "format": "date-time",
                                    "description": (
                                        "tz-aware ISO-8601 time of the "
                                        "override; defaults to now. Part of "
                                        "the replay identity."
                                    ),
                                },
                            },
                            "additionalProperties": True,
                        },
                    },
                },
            },
            "responses": {
                "200": {
                    "description": (
                        "Override recorded, or an identical replay of the "
                        "one on record (nothing written)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["id", "status"],
                                "properties": {
                                    "id": {"type": "string"},
                                    "status": {
                                        "type": "string",
                                        "enum": ["overridden"],
                                    },
                                },
                            },
                        },
                    },
                },
                "400": {
                    "description": (
                        "``decision_id_mismatch`` — body decision_id is "
                        "not the verdict's stored decision_id (or, when it "
                        "has none, the path verdict_id)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "404": {
                    "description": (
                        "``verdict_not_found`` — path verdict_id is "
                        "unknown."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "409": {
                    "description": (
                        "``conflict`` — the verdict is already reversed "
                        "by a different override (or, before opensrm-9pz6, "
                        "overridden in place), or the child id is taken; "
                        "nothing written."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "422": {
                    "description": (
                        "``invalid_json`` (malformed body, or a field no "
                        "response could carry back, opensrm-68mwp, or that "
                        "nests more than 256 levels and would go into the "
                        "child), "
                        "``validation_error`` with a ``detail`` (override "
                        "event failed construction — bad timestamp, missing "
                        "required fields), or ``override_not_open`` with no "
                        "``detail`` (the body is valid but the outcome in "
                        "effect is not pending; nothing written)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Opaque internal_error from the store layer.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
}


SCHEMAS: dict[str, dict] = {
    "NoncanonicalVerdicts": {
        "type": "object",
        "required": ["core_version", "producers"],
        "properties": {
            "core_version": {
                "type": "string",
                "description": "This server's release.",
            },
            "producers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["producer", "core_version", "count", "first_seen",
                                 "last_seen", "last_reason", "last_verdict_id"],
                    "properties": {
                        "producer": {"type": "string", "maxLength": 256},
                        "core_version": {"type": "string"},
                        "count": {"type": "integer", "minimum": 1},
                        "first_seen": {"type": "string", "format": "date-time"},
                        "last_seen": {"type": "string", "format": "date-time"},
                        "last_reason": {
                            "type": "string", "maxLength": 256,
                            "description": "from_dict's refusal, as `<Error>: <message>`.",
                        },
                        "last_verdict_id": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
            },
        },
        "additionalProperties": False,
    },
    "Verdict": {
        "type": "object",
        "description": (
            "Immutable verdict record. Additional implementation-specific "
            "fields are permitted (the store preserves the JSON blob "
            "verbatim)."
        ),
        "required": ["id", "type", "created_at"],
        "properties": {
            "id": {
                "type": "string",
                "description": "Globally unique verdict id.",
            },
            "type": {
                "type": "string",
                "description": (
                    "Verdict type discriminator. Common values include "
                    "``slo_status``, ``drift_signal``, ``outcome_resolution``."
                ),
                "examples": ["slo_status", "drift_signal", "outcome_resolution"],
            },
            "created_at": {
                "type": "string",
                "format": "date-time",
                "description": "ISO-8601 creation timestamp (tz-aware).",
            },
            "service": {
                "type": "string",
                "description": "Service name this verdict pertains to.",
            },
            "parent_ids": {
                "type": ["array", "null"],
                "items": {"type": "string"},
                "description": (
                    "Lineage parents. Populated on derived verdicts "
                    "(e.g. outcome_resolution); null/absent on roots."
                ),
            },
            "chain_depth": {
                "type": "integer",
                "minimum": 0,
                "description": "Depth in the lineage chain (0 = root).",
            },
            "outcome": {
                "type": ["object", "null"],
                "description": (
                    "Outcome metadata. On reads this is the outcome in "
                    "effect (opensrm-5lo1): when the verdict has outcome "
                    "children (verdicts naming it by an ``outcome_of`` "
                    "relation, or legacy ``outcome_resolution`` children "
                    "naming it in ``parent_ids`` with no ``outcome_of`` "
                    "relation of their own), the outcome of the one "
                    "with the latest ``created_at``, equal timestamps going "
                    "to the one stored last (OpenSRM A1 §4.6 C3); a legacy "
                    "child's is ``{status: outcome_status, resolution}``. "
                    "POST /verdicts/{id}/override writes such a child. With "
                    "no children, the stored outcome (which an /override "
                    "before opensrm-9pz6 may have set in place). The "
                    "stored record is never changed by a read. No enum is "
                    "enforced server-side."
                ),
                "additionalProperties": True,
            },
            "derived": {
                "type": "object",
                "readOnly": True,
                "description": (
                    "Added by core to every verdict it returns; never "
                    "stored (a ``derived`` sent on POST is replaced on "
                    "read). Recomputed from the verdict's children on "
                    "each read (opensrm-5lo1)."
                ),
                "required": ["reversed", "outcome_in_effect_id"],
                "properties": {
                    "reversed": {
                        "type": "boolean",
                        "description": (
                            "True when at least one verdict names this one "
                            "by a ``reverses`` relation (as the POST "
                            "/verdicts/{id}/override child does); further "
                            "reversals do not count it again (A1 §4.6 C2). "
                            "Also true for a verdict an /override before "
                            "opensrm-9pz6 set to ``overridden`` in place "
                            "(stored ``outcome.status`` ``overridden``, the "
                            "verdict naming nothing by ``outcome_of`` or "
                            "``reverses``)."
                        ),
                    },
                    "outcome_in_effect_id": {
                        "type": ["string", "null"],
                        "description": (
                            "Id of the outcome child whose outcome is "
                            "returned in ``outcome``; null when there is "
                            "none and the stored outcome stands."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "outcome_status": {
                "type": "string",
                "description": (
                    "Legacy top-level outcome status, present only on "
                    "outcome_resolution verdicts stored before "
                    "opensrm-i0jq (a mirror of ``outcome.status``) or "
                    "before opensrm-5lo1 (the only status). Children "
                    "written now carry it in ``outcome.status`` alone. No "
                    "enum is enforced server-side."
                ),
            },
            "resolution": {
                "description": (
                    "Legacy top-level resolution detail, present only on "
                    "outcome_resolution verdicts stored before "
                    "opensrm-i0jq; children written now carry it in "
                    "``outcome.resolution``. Shape is caller-defined."
                ),
            },
            "reasoning": {
                "description": (
                    "Legacy top-level reasoning, present only on "
                    "outcome_resolution verdicts stored before "
                    "opensrm-i0jq; children written now carry it in "
                    "``judgment.reasoning``."
                ),
            },
            "pipeline_latency_ms": {
                "type": ["number", "null"],
                "description": (
                    "Optional pipeline-latency annotation. Pass-through "
                    "from the outcome request body."
                ),
            },
        },
        "additionalProperties": True,
    },
    "EventEnvelope": {
        "type": "object",
        "description": (
            "CloudEvents v1.0 envelope. POST /verdicts and POST "
            "/assessments auto-detect this shape via the top-level "
            "``specversion`` field and unwrap before validating the "
            "inner record carried in ``data``. The envelope is reused "
            "across routes; the shape of ``data`` is determined by the "
            "wrapping route (Verdict for /verdicts, Assessment for "
            "/assessments) and validated by that route's handler, not "
            "by this schema."
        ),
        "required": ["specversion", "type", "source", "id", "data"],
        "properties": {
            "specversion": {
                "type": "string",
                "enum": ["1.0"],
                "description": "CloudEvents spec version. Must be '1.0'.",
            },
            "type": {
                "type": "string",
                "description": "Event type (e.g. ``com.nthlayer.verdict.v1``).",
            },
            "source": {
                "type": "string",
                "description": "URI identifying the event producer.",
            },
            "id": {
                "type": "string",
                "description": "Envelope id (independent of the inner record id).",
            },
            "time": {
                "type": "string",
                "format": "date-time",
                "description": "Optional envelope emission timestamp.",
            },
            "datacontenttype": {
                "type": "string",
                "description": (
                    "Optional content type of ``data``. Typically "
                    "``application/json``."
                ),
            },
            "data": {
                "type": "object",
                "additionalProperties": True,
                "description": (
                    "Inner record. Type depends on the wrapping route — "
                    "Verdict for /verdicts, Assessment for "
                    "/assessments. Validated by the route handler "
                    "after unwrap; not constrained at the envelope "
                    "schema layer."
                ),
            },
        },
        "additionalProperties": True,
    },
}
