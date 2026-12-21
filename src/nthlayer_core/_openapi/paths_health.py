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
                "running. Does not check store connectivity — for that, query "
                "any /verdicts route and rely on the 5xx contract."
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
