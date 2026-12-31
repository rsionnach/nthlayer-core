"""OpenAPI spec fragment for /assessments and /cases routes.

Authored for bead opensrm-tu04.1.3. Documents the three assessment routes
(create, query, fetch-by-id) and the six case routes (create, query, fetch-by-id,
acquire-lease, release-lease, resolve). All store-error responses fall
back to the shared ErrorEnvelope with the generic ``internal_error``
code per opensrm-9uow.1.
"""
from __future__ import annotations

PATHS: dict[str, dict] = {
    "/assessments": {
        "post": {
            "summary": "Create an assessment",
            "description": (
                "Persists an assessment record produced by a worker module "
                "(e.g. slo_status, drift_signal). Accepts either a CloudEvents "
                "v1.0 envelope (auto-detected via top-level ``specversion``) or "
                "a raw assessment dict. Returns 400 ``envelope_invalid`` when "
                "the envelope cannot be unwrapped, 422 ``assessment_invalid`` "
                "when the inner record is missing required fields. A repeat of a "
                "stored id with the same content (``recorded_by`` aside) "
                "returns 200 ``duplicate: true``; the same id with different "
                "content returns 409 ``duplicate`` (opensrm-rmf9)."
            ),
            "operationId": "postAssessment",
            "tags": ["assessments"],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "anyOf": [
                                {"$ref": "#/components/schemas/Assessment"},
                                {"$ref": "#/components/schemas/EventEnvelope"},
                            ],
                            "description": (
                                "anyOf rather than oneOf (mirrors "
                                "POST /verdicts): the handler's auto-"
                                "detect uses a non-discriminator sniff "
                                "(presence of ``specversion``); an "
                                "envelope payload may also nominally "
                                "validate against Assessment due to "
                                "``additionalProperties: true``, so "
                                "requiring exactly-one would produce "
                                "false negatives."
                            ),
                        },
                    },
                },
            },
            "responses": {
                "200": {
                    "description": (
                        "Assessment already stored with this content: "
                        "nothing written (opensrm-rmf9)."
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
                    "description": "Assessment created.",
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
                    "description": "Envelope could not be unwrapped.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "409": {
                    "description": "An assessment with this id already exists.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "422": {
                    "description": (
                        "``assessment_invalid``: the inner record lacks a "
                        "required field (id, service, kind, created_at), or "
                        "has one that is null, not a string or blank (empty "
                        "or whitespace only) [opensrm-22dt, opensrm-h45f]; or "
                        "a field holds what no response could carry back, "
                        "named in ``fields`` with a ``message``: NaN or "
                        "Infinity, text that is not valid Unicode (a lone "
                        "surrogate), or objects and arrays that nest the "
                        "record more than 512 levels deep [opensrm-68mwp]."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
        "get": {
            "summary": "Query assessments",
            "description": (
                "Returns assessments matching the optional filters. Filters "
                "compose with AND semantics; omitted filters do not constrain "
                "the result set. The response is a JSON array ordered by the "
                "store's default ordering (newest first). A record an older "
                "core stored that no JSON response can carry is left out, and "
                "the page is filled from the records after it (opensrm-68mwp)."
            ),
            "operationId": "getAssessments",
            "tags": ["assessments"],
            "parameters": [
                {
                    "name": "service",
                    "in": "query",
                    "required": False,
                    "description": "Filter assessments by the service they apply to.",
                    "schema": {"type": "string"},
                },
                {
                    "name": "kind",
                    "in": "query",
                    "required": False,
                    "description": "Filter by assessment kind (e.g. slo_status, drift_signal).",
                    "schema": {"type": "string"},
                },
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Maximum number of assessments to return. "
                        "``limit=0`` is accepted by the handler and "
                        "returns an empty array (matches tu04.1.2 I1 "
                        "fix). The server clamps requests above 1000 "
                        "silently (opensrm-tu04.1.2.2). To read every "
                        "assessment, follow ``GET /events`` with "
                        "``kinds=assessment&include=record``."
                    ),
                    "schema": {"type": "integer", "default": 100, "minimum": 0, "maximum": 1000},
                },
            ],
            "responses": {
                "200": {
                    "description": "Array of matching assessments.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "array",
                                "items": {"$ref": "#/components/schemas/Assessment"},
                            },
                        },
                    },
                },
                "422": {
                    "description": "Invalid query parameter (e.g. non-integer limit).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/assessments/{assessment_id}": {
        "get": {
            "summary": "Fetch a single assessment by id",
            "description": (
                "Returns the assessment as stored. Responds 404 ``not_found`` "
                "for unknown ids (opensrm-ppv4y)."
            ),
            "operationId": "getAssessmentById",
            "tags": ["assessments"],
            "parameters": [
                {
                    "name": "assessment_id",
                    "in": "path",
                    "required": True,
                    "description": "The assessment identifier.",
                    "schema": {"type": "string"},
                },
            ],
            "responses": {
                "200": {
                    "description": "The requested assessment.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/Assessment"},
                        },
                    },
                },
                "404": {
                    "description": "No assessment with this id.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/cases": {
        "post": {
            "summary": "Create a case",
            "description": (
                "Creates a new operator-facing case from an underlying verdict. "
                "Requires ``id``, ``kind``, ``created_at``, and "
                "``underlying_verdict``. When ``priority`` is not supplied it is "
                "derived from ``blast_radius`` and ``has_active_incident`` "
                "(production+incident=P0, production=P1, staging+incident=P1, "
                "staging=P2, anything else=P3). A repeat of a stored id whose "
                "creation fields (kind, priority, created_at as an instant, "
                "underlying_verdict, service, briefing) match returns 200 "
                "``duplicate: true``, whatever the case's state since; other "
                "fields return 409 ``duplicate`` (opensrm-rmf9)."
            ),
            "operationId": "postCase",
            "tags": ["cases"],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/CaseCreate"},
                    },
                },
            },
            "responses": {
                "200": {
                    "description": (
                        "Case already created with these fields: nothing "
                        "written (opensrm-rmf9)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["id", "priority", "duplicate"],
                                "properties": {
                                    "id": {"type": "string"},
                                    "priority": {
                                        "type": "string",
                                        "enum": ["P0", "P1", "P2", "P3"],
                                    },
                                    "duplicate": {"type": "boolean", "const": True},
                                },
                            },
                        },
                    },
                },
                "201": {
                    "description": "Case created. Response echoes id and final priority.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["id", "priority"],
                                "properties": {
                                    "id": {"type": "string"},
                                    "priority": {
                                        "type": "string",
                                        "enum": ["P0", "P1", "P2", "P3"],
                                    },
                                },
                            },
                        },
                    },
                },
                "409": {
                    "description": (
                        "A case with this id already exists with different "
                        "creation fields."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "422": {
                    "description": (
                        "``missing_fields``: a required field is absent, null, "
                        "not a string or blank (empty or whitespace only) "
                        "[opensrm-22dt, opensrm-h45f]. ``case_invalid``: "
                        "``priority``, ``service``, ``briefing`` or "
                        "``blast_radius`` was sent and is not a string, or "
                        "``has_active_incident`` was sent and is not a "
                        "boolean (``detail.fields`` names them; null counts "
                        "as not sent) [opensrm-eq8w, opensrm-h45f]; or a "
                        "field holds what no response could carry back (NaN, "
                        "Infinity, a lone surrogate, more than 512 levels), "
                        "with a ``message`` [opensrm-68mwp]."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
        "get": {
            "summary": "Query cases",
            "description": (
                "Returns cases matching the optional state, priority, and "
                "service filters. Used by the bench TUI to drive the operator "
                "queue. Filters compose with AND semantics."
            ),
            "operationId": "getCases",
            "tags": ["cases"],
            "parameters": [
                {
                    "name": "state",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Filter by case state (pending, leased, resolved), "
                        "as the cases returned give it: one whose lease has "
                        "expired is pending (opensrm-r544r). ``open`` is "
                        "every case not resolved. Use it to find every open "
                        "case, not a read of pending and one of leased: a "
                        "case that changes state between the two can be in "
                        "neither. A full page (``limit`` cases) may not be "
                        "all of them. A core before 5.8.0 answers ``open`` "
                        "with an empty list, so a caller that may meet one "
                        "must not take an empty answer as no open case: read "
                        "pending and leased as well (opensrm-m1kgg)."
                    ),
                    "schema": {
                        "type": "string",
                        "enum": ["pending", "leased", "resolved", "open"],
                    },
                },
                {
                    "name": "priority",
                    "in": "query",
                    "required": False,
                    "description": "Filter by derived or explicit priority.",
                    "schema": {
                        "type": "string",
                        "enum": ["P0", "P1", "P2", "P3"],
                    },
                },
                {
                    "name": "service",
                    "in": "query",
                    "required": False,
                    "description": "Filter cases by the service they concern.",
                    "schema": {"type": "string"},
                },
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Maximum number of cases to return. "
                        "``limit=0`` is accepted by the handler and "
                        "returns an empty array (matches tu04.1.2 I1 "
                        "fix). The server clamps requests above 1000 "
                        "silently (opensrm-tu04.1.2.2). There is no next "
                        "page: narrow the read with the other filters."
                    ),
                    "schema": {"type": "integer", "default": 100, "minimum": 0, "maximum": 1000},
                },
            ],
            "responses": {
                "200": {
                    "description": "Array of matching cases.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "array",
                                "items": {"$ref": "#/components/schemas/Case"},
                            },
                        },
                    },
                },
                "422": {
                    "description": "Invalid query parameter (e.g. non-integer limit).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/cases/{case_id}": {
        "get": {
            "summary": "Fetch a single case by id",
            "description": (
                "Returns the full case record including lease state and "
                "resolution metadata if any. Responds 404 ``not_found`` for "
                "unknown ids."
            ),
            "operationId": "getCaseById",
            "tags": ["cases"],
            "parameters": [
                {
                    "name": "case_id",
                    "in": "path",
                    "required": True,
                    "description": "The case identifier.",
                    "schema": {"type": "string"},
                },
            ],
            "responses": {
                "200": {
                    "description": "The requested case.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/Case"},
                        },
                    },
                },
                "404": {
                    "description": "No case with this id.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/cases/{case_id}/lease": {
        "put": {
            "summary": "Acquire a case lease",
            "description": (
                "Atomically claims ownership of the case for the named holder "
                "until ``expires_at``. Exactly one concurrent caller succeeds; "
                "the loser receives 409 ``lease_conflict``. ``expires_at`` must "
                "be a future ISO-8601 timestamp (naive timestamps are treated "
                "as UTC). Returns 404 if the case does not exist."
            ),
            "operationId": "putCaseLease",
            "tags": ["cases"],
            "parameters": [
                {
                    "name": "case_id",
                    "in": "path",
                    "required": True,
                    "description": "The case identifier.",
                    "schema": {"type": "string"},
                },
            ],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/CaseLeaseAcquire"},
                    },
                },
            },
            "responses": {
                "200": {
                    "description": "Lease acquired.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["leased", "holder"],
                                "properties": {
                                    "leased": {"type": "boolean", "enum": [True]},
                                    "holder": {"type": "string"},
                                },
                            },
                        },
                    },
                },
                "404": {
                    "description": "No case with this id.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "409": {
                    "description": "Case is already leased by another operator.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "422": {
                    "description": "Missing fields or invalid ``expires_at``.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
        "delete": {
            "summary": "Release a case lease",
            "description": (
                "Releases any lease currently held on the case — idempotent and "
                "intentionally admin-level (any caller may release; identity is "
                "not checked). Returns 200 whether or not a lease was held, and "
                "404 only when the case itself does not exist."
            ),
            "operationId": "deleteCaseLease",
            "tags": ["cases"],
            "parameters": [
                {
                    "name": "case_id",
                    "in": "path",
                    "required": True,
                    "description": "The case identifier.",
                    "schema": {"type": "string"},
                },
            ],
            "responses": {
                "200": {
                    "description": "Lease released (idempotent).",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["released"],
                                "properties": {
                                    "released": {"type": "boolean", "enum": [True]},
                                },
                            },
                        },
                    },
                },
                "404": {
                    "description": "No case with this id.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
            },
        },
    },
    "/cases/{case_id}/resolve": {
        "put": {
            "summary": "Resolve a case",
            "description": (
                "Atomically transitions the case to ``resolved`` while binding "
                "the supplied ``resolution_id`` (a verdict id) as the closing "
                "decision. The store guards against double-resolve: a second "
                "attempt returns 409 ``already_resolved`` with the previously "
                "bound resolution id."
            ),
            "operationId": "putCaseResolve",
            "tags": ["cases"],
            "parameters": [
                {
                    "name": "case_id",
                    "in": "path",
                    "required": True,
                    "description": "The case identifier.",
                    "schema": {"type": "string"},
                },
            ],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["resolution_id"],
                            "properties": {
                                "resolution_id": {
                                    "type": "string",
                                    "description": (
                                        "Verdict id representing the resolution "
                                        "decision."
                                    ),
                                },
                            },
                        },
                    },
                },
            },
            "responses": {
                "200": {
                    "description": "Case resolved.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["resolved", "resolution_id"],
                                "properties": {
                                    "resolved": {"type": "boolean", "enum": [True]},
                                    "resolution_id": {"type": "string"},
                                },
                            },
                        },
                    },
                },
                "404": {
                    "description": "No case with this id.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "409": {
                    "description": "Case has already been resolved.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "422": {
                    "description": "Missing ``resolution_id``.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        },
                    },
                },
                "500": {
                    "description": "Store operation failed (opaque per opensrm-9uow.1).",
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
    "Assessment": {
        "type": "object",
        "description": (
            "An assessment record produced by a worker module — a typed "
            "observation about a service's health (e.g. SLO status, drift "
            "signal). Inner shape varies by ``kind``; per-kind detail lives in "
            "the open-ended ``data`` field."
        ),
        "required": ["id", "kind", "service", "created_at"],
        "properties": {
            "id": {
                "type": "string",
                "description": "Unique assessment identifier.",
            },
            "kind": {
                "type": "string",
                "description": "Assessment type discriminator.",
                "examples": ["slo_status", "drift_signal"],
            },
            "service": {
                "type": "string",
                "description": "Service the assessment applies to.",
            },
            "created_at": {
                "type": "string",
                "format": "date-time",
                "description": "ISO-8601 creation timestamp.",
            },
            "data": {
                "type": "object",
                "additionalProperties": True,
                "description": "Kind-specific assessment payload.",
            },
        },
    },
    "Case": {
        "type": "object",
        "description": (
            "An operator-facing investigation derived from an underlying "
            "verdict. Cases progress through ``pending`` → (optionally "
            "``leased``) → ``resolved``. The lease step is not required: "
            "PUT /cases/{id}/resolve accepts a case in ``pending`` state "
            "directly. A lease names the operator currently working the "
            "case; ``null`` means no operator holds it."
        ),
        "required": ["id", "kind", "state", "created_at", "underlying_verdict"],
        "properties": {
            "id": {"type": "string", "description": "Unique case identifier."},
            "kind": {
                "type": "string",
                "description": "Case kind (e.g. correlation_alert).",
            },
            "state": {
                "type": "string",
                "enum": ["pending", "leased", "resolved"],
                "description": "Lifecycle state.",
            },
            "priority": {
                "type": "string",
                "enum": ["P0", "P1", "P2", "P3"],
                "description": (
                    "Derived from blast_radius × incident context if not "
                    "explicitly supplied at creation."
                ),
            },
            "service": {
                "type": "string",
                "description": "Service the case concerns.",
            },
            "blast_radius": {
                "type": "string",
                "description": "Deployment scope (production, staging, dev, ephemeral).",
            },
            "has_active_incident": {
                "type": "boolean",
                "description": "Whether an active incident was in flight at create time.",
            },
            "created_at": {
                "type": "string",
                "format": "date-time",
                "description": "ISO-8601 creation timestamp.",
            },
            "underlying_verdict": {
                "type": "string",
                "description": "Verdict id that originated this case.",
            },
            "resolution_id": {
                "type": "string",
                "description": "Verdict id bound when the case was resolved (resolved state only).",
            },
            "recorded_by": {
                "type": ["string", "null"],
                "description": (
                    "Principal core authenticated for POST /cases "
                    "(opensrm-gzbq); null for a case created before schema "
                    "1.8.0. Set by core; a value in the body is ignored."
                ),
            },
            "lease_recorded_by": {
                "type": ["string", "null"],
                "description": (
                    "Principal core authenticated for the PUT that took the "
                    "current lease (opensrm-gzbq), beside the ``lease_holder`` "
                    "the body named; null when there is no lease or it was "
                    "taken before schema 1.8.0. Set by core."
                ),
            },
            "resolution_recorded_by": {
                "type": ["string", "null"],
                "description": (
                    "Principal core authenticated for the PUT that resolved "
                    "the case (opensrm-gzbq); null while unresolved or for a "
                    "case resolved before schema 1.8.0. Set by core."
                ),
            },
            "lease": {
                "oneOf": [
                    {"type": "null"},
                    {"$ref": "#/components/schemas/CaseLease"},
                ],
                "description": "Current lease, or null when unleased.",
            },
        },
    },
    "CaseLease": {
        "type": "object",
        "description": (
            "An exclusive claim by an operator on a case, bounded by an "
            "expiry timestamp. Acquired via PUT /cases/{id}/lease and released "
            "via DELETE on the same path."
        ),
        "required": ["holder", "expires_at"],
        "properties": {
            "holder": {
                "type": "string",
                "description": "Operator identifier currently holding the lease.",
            },
            "claimed_at": {
                "type": "string",
                "format": "date-time",
                "description": "When the lease was acquired.",
            },
            "expires_at": {
                "type": "string",
                "format": "date-time",
                "description": "When the lease lapses if not refreshed.",
            },
        },
    },
    "CaseCreate": {
        "type": "object",
        "description": (
            "Request body for POST /cases. ``priority`` is optional — when "
            "omitted it is derived from ``blast_radius`` and "
            "``has_active_incident``."
        ),
        "required": ["id", "kind", "created_at", "underlying_verdict"],
        "properties": {
            # Required strings must not be blank [opensrm-h45f]; minLength
            # states the empty case, the handler also refuses whitespace only.
            "id": {"type": "string", "minLength": 1},
            "kind": {"type": "string", "minLength": 1},
            "created_at": {"type": "string", "format": "date-time", "minLength": 1},
            "underlying_verdict": {
                "type": "string",
                "minLength": 1,
                "description": "Verdict id that originated this case.",
            },
            "service": {"type": "string"},
            "priority": {
                "type": "string",
                "enum": ["P0", "P1", "P2", "P3"],
                "description": "Optional explicit priority; otherwise derived.",
            },
            "blast_radius": {
                "type": "string",
                "description": "Deployment scope used for priority derivation.",
            },
            "has_active_incident": {
                "type": "boolean",
                "description": "Incident context used for priority derivation.",
                "default": False,
            },
        },
        "additionalProperties": True,
    },
    "CaseLeaseAcquire": {
        "type": "object",
        "description": "Request body for PUT /cases/{id}/lease.",
        "required": ["holder", "expires_at"],
        "properties": {
            "holder": {
                "type": "string",
                "description": "Operator identifier acquiring the lease.",
            },
            "expires_at": {
                "type": "string",
                "format": "date-time",
                "description": (
                    "Future ISO-8601 timestamp at which the lease lapses. "
                    "Naive timestamps are treated as UTC."
                ),
            },
        },
    },
}
