"""OpenAPI spec fragment for /health.

The simplest endpoint — used as the worked example in tu04.1.1.
"""
from __future__ import annotations

PATHS: dict[str, dict] = {
    "/health": {
        "get": {
            "summary": "Liveness probe",
            "description": (
                "Returns 200 with a fixed payload as long as the ASGI app is "
                "running. Does not check store connectivity: GET /ready does."
            ),
            "operationId": "getHealth",
            "tags": ["meta"],
            "responses": {
                "200": {
                    "description": "Server is running.",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["status"],
                                "properties": {
                                    "status": {"type": "string", "enum": ["ok"]},
                                },
                            },
                            "examples": {
                                "ok": {"value": {"status": "ok"}},
                            },
                        },
                    },
                },
            },
        },
    },
}

PATHS["/ready"] = {
    "get": {
        "summary": "Readiness probe",
        "description": (
            "200 when core can serve: the store answers a read. 503 "
            "`not_ready` when it does not; the cause is logged server-side "
            "(`core_not_ready`), never sent. The catalogue is reported, not "
            "checked: an unset or missing manifests directory is a valid "
            "configuration [opensrm-inf4]. Open, like /health."
        ),
        "operationId": "getReady",
        "tags": ["meta"],
        "responses": {
            "200": {
                "description": "Core is ready to serve.",
                "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Ready"},
                    "examples": {"ready": {"value": {
                        "status": "ready",
                        "checks": {"store": "ok", "catalogue": {
                            "manifests": 3, "directory": "/etc/nthlayer/manifests"}},
                    }}},
                }},
            },
            "503": {
                "description": "The store did not answer.",
                "content": {"application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["status", "checks"],
                        "properties": {
                            "status": {"type": "string", "enum": ["not_ready"]},
                            "checks": {
                                "type": "object",
                                "required": ["store"],
                                "properties": {
                                    "store": {"type": "string", "enum": ["failed"]},
                                },
                                "additionalProperties": False,
                            },
                        },
                        "additionalProperties": False,
                    },
                    "examples": {"not_ready": {"value": {
                        "status": "not_ready", "checks": {"store": "failed"}}}},
                }},
            },
        },
    },
}

PATHS["/whoami"] = {
    "get": {
        "summary": "The caller as core authenticated it",
        "description": (
            "Returns the principal and roles of the caller's bearer token "
            "[opensrm-xgm4]. `auth` says how core admits callers: `token` "
            "(NTHLAYER_CORE_TOKENS_FILE set), `open` (loopback bind, no "
            "tokens file) or `insecure-no-auth` (started with "
            "--insecure-no-auth). In the last two every caller is "
            "`anonymous` with every role."
        ),
        "operationId": "getWhoami",
        "tags": ["meta"],
        "responses": {
            "200": {
                "description": "The authenticated caller.",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/Whoami"},
                        "examples": {
                            "token": {"value": {
                                "principal": "bench-alice", "roles": ["operator"], "auth": "token",
                            }},
                            "open": {"value": {
                                "principal": "anonymous",
                                "roles": ["operator", "reader", "writer"],
                                "auth": "open",
                            }},
                        },
                    },
                },
            },
        },
    },
}

SCHEMAS: dict[str, dict] = {
    "Ready": {
        "type": "object",
        "required": ["status", "checks"],
        "properties": {
            "status": {"type": "string", "enum": ["ready"]},
            "checks": {
                "type": "object",
                "required": ["store", "catalogue"],
                "properties": {
                    "store": {"type": "string", "enum": ["ok"]},
                    "catalogue": {
                        "type": "object",
                        "required": ["manifests", "directory"],
                        "properties": {
                            "manifests": {"type": "integer", "minimum": 0},
                            "directory": {"type": ["string", "null"]},
                        },
                        "additionalProperties": False,
                    },
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
    "Whoami": {
        "type": "object",
        "required": ["principal", "roles", "auth"],
        "properties": {
            "principal": {"type": "string"},
            "roles": {
                "type": "array",
                "items": {"type": "string", "enum": ["operator", "reader", "writer"]},
            },
            "auth": {"type": "string", "enum": ["token", "open", "insecure-no-auth"]},
        },
        "additionalProperties": False,
    },
}
