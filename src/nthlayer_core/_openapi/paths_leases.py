"""OpenAPI spec fragment for /leases/{name}, named leases (opensrm-s85o).

Decision: nthlayer/docs/superpowers/decisions/workers-event-triggered-reconcilers.md
item 3. One holder per name, expiring unless renewed, decided in one write
transaction; expiry comes from core's clock.
"""
from __future__ import annotations

_ERROR = {
    "application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}},
}

_NAME = {
    "name": "name",
    "in": "path",
    "required": True,
    "description": (
        "The lease's name, for example a worker module's (``respond``): at "
        "most 256 characters (``invalid_parameter``, ``param`` ``name``; "
        "opensrm-s11x), with no ``/``. A ``/``, even sent as ``%2F``, is "
        "decoded before routing, so the request reaches no route and gets "
        "the router's plain 404, not ``not_found`` (opensrm-lvbw). The names "
        "``.`` and ``..`` reach no route either: a client normalises them "
        "out of the path."
    ),
    "schema": {"type": "string", "minLength": 1, "maxLength": 256, "pattern": "^[^/]+$"},
}

_LEASE = {
    "type": "object",
    "required": ["name", "holder", "acquired_at", "renewed_at", "expires_at"],
    "properties": {
        "name": {"type": "string"},
        "holder": {"type": "string", "description": "The process holding it, as it named itself."},
        "acquired_at": {"type": "string", "description": "When this holder took it, UTC text."},
        "renewed_at": {"type": "string", "description": "Its latest renewal, UTC text."},
        "expires_at": {
            "type": "string",
            "description": "Core's clock at the latest renewal plus its TTL, UTC text.",
        },
    },
}

_HELD = {
    "description": (
        "``lease_held``: another holder has it; ``detail`` is ``{name, holder, "
        "expires_at}``. Retry after ``expires_at``."
    ),
    "content": _ERROR,
}

_NOT_FOUND = {
    "description": "``not_found``: no one holds the lease (never taken, released or expired).",
    "content": _ERROR,
}

_HOLDER_422 = (
    "``missing_fields`` (``holder`` absent or blank) or ``invalid_parameter`` "
    "(``holder`` or the ``name`` over 256 characters)"
)

SCHEMAS: dict[str, dict] = {"Lease": _LEASE}

PATHS: dict[str, dict] = {
    "/leases/{name}": {
        "post": {
            "summary": "Take or renew a named lease",
            "description": (
                "Takes the lease for ``ttl_seconds`` from core's clock when no one "
                "holds it (never taken, released or expired), or renews it when "
                "``holder`` already does (``acquired_at`` kept). Decided in one "
                "write transaction, so of two processes asking at once exactly "
                "one holds it. A module runs only while it holds its lease and "
                "renews well inside the TTL; a standby takes over within the TTL "
                "after its holder stops (opensrm-s85o)."
            ),
            "operationId": "postLease",
            "tags": ["leases"],
            "parameters": [_NAME],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["holder", "ttl_seconds"],
                            "properties": {
                                "holder": {"type": "string", "minLength": 1, "maxLength": 256},
                                "ttl_seconds": {"type": "integer", "minimum": 1, "maximum": 3600},
                            },
                        },
                    },
                },
            },
            "responses": {
                "200": {
                    "description": "Held by ``holder``: ``status`` says whether it was granted or renewed.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "allOf": [
                                    {"$ref": "#/components/schemas/Lease"},
                                    {
                                        "type": "object",
                                        "required": ["status"],
                                        "properties": {
                                            "status": {"type": "string", "enum": ["granted", "renewed"]},
                                        },
                                    },
                                ],
                            },
                        },
                    },
                },
                "409": _HELD,
                "422": {
                    "description": (
                        "``invalid_json``, " + _HOLDER_422 + ", ``missing_fields`` "
                        "(``ttl_seconds`` absent) or ``invalid_parameter`` "
                        "(``ttl_seconds`` not an integer from 1 to 3600)."
                    ),
                    "content": _ERROR,
                },
                "500": {"description": "``internal_error``.", "content": _ERROR},
            },
        },
        "delete": {
            "summary": "Release a named lease",
            "description": "Gives the lease up; only its holder may.",
            "operationId": "deleteLease",
            "tags": ["leases"],
            "parameters": [
                _NAME,
                {
                    "name": "holder",
                    "in": "query",
                    "required": True,
                    "description": "The holder giving it up.",
                    "schema": {"type": "string", "minLength": 1, "maxLength": 256},
                },
            ],
            "responses": {
                "200": {
                    "description": "Released.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["released", "name"],
                                "properties": {
                                    "released": {"type": "boolean", "const": True},
                                    "name": {"type": "string"},
                                },
                            },
                        },
                    },
                },
                "404": _NOT_FOUND,
                "409": _HELD,
                "422": {"description": _HOLDER_422 + ".", "content": _ERROR},
                "500": {"description": "``internal_error``.", "content": _ERROR},
            },
        },
        "get": {
            "summary": "Read a named lease",
            "description": "The lease while someone holds it.",
            "operationId": "getLease",
            "tags": ["leases"],
            "parameters": [_NAME],
            "responses": {
                "200": {
                    "description": "Held.",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Lease"}}},
                },
                "404": _NOT_FOUND,
                "422": {
                    "description": (
                        "``invalid_parameter``: the ``name`` over 256 characters."),
                    "content": _ERROR,
                },
                "500": {"description": "``internal_error``.", "content": _ERROR},
            },
        },
    },
}
