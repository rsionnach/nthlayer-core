"""OpenAPI spec fragment for /changes (opensrm-l6qh.2).

Deploy and config changes: any tool posts one; correlate queries the
changes shortly before a breach. Not OpenSRM §10 manifest change events.
Spec: nthlayer/docs/superpowers/specs/2026-12-09-change-ingestion-design.md.
"""
from __future__ import annotations

_ERROR = {
    "application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}},
}

PATHS: dict[str, dict] = {
    "/changes": {
        "post": {
            "summary": "Record a deploy or config change",
            "description": (
                "Stores a deploy, config, flag, infra or other change. Accepts "
                "a CloudEvents v1.0 envelope (auto-detected via top-level "
                "``specversion``; type ``io.nthlayer.change.<change_type>.v1``) "
                "or a raw change; the envelope's ``type`` is not checked against "
                "the record's ``change_type``. The record is validated by nthlayer-common's "
                "``parse_change``; core sets ``received_at`` and ignores one "
                "sent by the caller. Re-sending an id with identical content "
                "is a no-op (200); with different content it is 409 "
                "``change_conflict``."
            ),
            "operationId": "postChange",
            "tags": ["changes"],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "anyOf": [
                                {"$ref": "#/components/schemas/Change"},
                                {"$ref": "#/components/schemas/EventEnvelope"},
                            ],
                            "description": (
                                "anyOf rather than oneOf, as POST /assessments: "
                                "the handler sniffs ``specversion``."
                            ),
                        },
                    },
                },
            },
            "responses": {
                "201": {
                    "description": "Change stored.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["id"],
                                "properties": {"id": {"type": "string"}},
                            },
                        },
                    },
                },
                "200": {
                    "description": "Same id with identical content already stored; nothing written.",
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
                "400": {"description": "Envelope could not be unwrapped (``envelope_invalid``).", "content": _ERROR},
                "409": {
                    "description": "Same id with different content (``change_conflict``, detail ``{id}``).",
                    "content": _ERROR,
                },
                "422": {
                    "description": (
                        "Body is not a JSON object (``invalid_json``), or the change "
                        "failed validation (``change_invalid``, detail ``{field, message}``), "
                        "which includes a field no response could carry back (NaN, Infinity, "
                        "a lone surrogate, more than 512 levels; opensrm-68mwp). "
                        "``service``, if written as a ``component:`` ref, must be exactly "
                        "``component:<namespace>/<name>``: lowercase kind, both parts "
                        "non-blank, no surrounding whitespace. A short ``component:checkout`` "
                        "is refused, including a retry of one stored before the refusal."
                    ),
                    "content": _ERROR,
                },
                "500": {"description": "Store operation failed (opaque per opensrm-9uow.1).", "content": _ERROR},
            },
        },
        "get": {
            "summary": "Query deploy and config changes",
            "description": (
                "Changes to any of the given services whose ``occurred_at`` lies "
                "in the inclusive range, newest first, ties by id ascending. "
                "Service names are compared bare: a ``component:<namespace>/`` "
                "prefix is stripped on both sides. Never truncates silently: "
                "``truncated`` says more rows match past this page, computed "
                "against the capped limit, and ``next_offset`` is where the "
                "next page starts. A change stored mid-paging with a newer "
                "``occurred_at`` shifts later pages down by one, so a row can "
                "appear on two pages (never on none): dedupe by ``id``. Each "
                "change's ``service`` is returned as posted, which may be a "
                "ref form; apply nthlayer-common's ``normalize_service_ref`` "
                "before comparing it with a bare name."
            ),
            "operationId": "getChanges",
            "tags": ["changes"],
            "parameters": [
                {
                    "name": "service",
                    "in": "query",
                    "required": True,
                    "description": "Service to include; repeat for a service and its dependencies.",
                    "schema": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "style": "form",
                    "explode": True,
                },
                {
                    "name": "occurred_after",
                    "in": "query",
                    "required": True,
                    "description": "Inclusive lower bound, ISO 8601 with a timezone.",
                    "schema": {"type": "string", "format": "date-time"},
                },
                {
                    "name": "occurred_before",
                    "in": "query",
                    "required": True,
                    "description": "Inclusive upper bound, ISO 8601 with a timezone.",
                    "schema": {"type": "string", "format": "date-time"},
                },
                {
                    "name": "environment",
                    "in": "query",
                    "required": False,
                    "description": "Only changes in this environment; must not be empty.",
                    "schema": {"type": "string"},
                },
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Page size, at least 1 (0 could never advance a page). "
                        "The server clamps requests above 1000 silently."
                    ),
                    "schema": {"type": "integer", "default": 100, "minimum": 1, "maximum": 1000},
                },
                {
                    "name": "offset",
                    "in": "query",
                    "required": False,
                    "description": "Rows to skip; pass the previous page's ``next_offset``.",
                    "schema": {"type": "integer", "default": 0, "minimum": 0},
                },
            ],
            "responses": {
                "200": {
                    "description": "A page of matching changes.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["changes", "truncated", "next_offset"],
                                "properties": {
                                    "changes": {
                                        "type": "array",
                                        "items": {"$ref": "#/components/schemas/Change"},
                                    },
                                    "truncated": {"type": "boolean"},
                                    "next_offset": {"type": ["integer", "null"]},
                                },
                            },
                        },
                    },
                },
                "422": {
                    "description": (
                        "Missing or malformed ``service``/bound (``change_query_invalid``, "
                        "detail ``{param, message}``), or a bad ``limit``/``offset`` "
                        "(``invalid_parameter``)."
                    ),
                    "content": _ERROR,
                },
                "500": {"description": "Store operation failed (opaque per opensrm-9uow.1).", "content": _ERROR},
            },
        },
    },
}

SCHEMAS: dict[str, dict] = {
    "Change": {
        "type": "object",
        "description": (
            "A deploy, config, flag, infra or other change to a running system "
            "(nthlayer-common ``ChangeEvent``)."
        ),
        "required": ["id", "service", "change_type", "occurred_at"],
        "properties": {
            "id": {"type": "string", "description": "Sender-supplied; re-sending it is idempotent."},
            "service": {"type": "string", "description": "Service name as used in manifests."},
            "change_type": {"type": "string", "enum": ["deploy", "config", "flag", "infra", "other"]},
            "occurred_at": {
                "type": "string",
                "format": "date-time",
                "description": "When the change took effect; timezone required.",
            },
            "environment": {"type": "string", "default": "production"},
            "summary": {"type": "string", "maxLength": 500},
            "source": {"type": "string", "description": "Sending tool, e.g. github-actions."},
            "details": {
                "type": "object",
                "additionalProperties": True,
                "description": "Free-form; at most 16384 bytes as compact JSON.",
            },
            "received_at": {
                "type": "string",
                "format": "date-time",
                "description": "Set by core on storage; ignored if sent.",
                "readOnly": True,
            },
        },
    },
}
