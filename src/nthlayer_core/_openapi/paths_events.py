"""OpenAPI spec fragment for GET /events, the change feed (opensrm-8fn6).

Decision: nthlayer/docs/superpowers/decisions/workers-event-triggered-reconcilers.md
item 1. A transactional outbox: one row per verdict, assessment and case
write, ordered by a seq assigned inside the write.
"""
from __future__ import annotations

_ERROR = {
    "application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}},
}

_EVENT = {
    "type": "object",
    "required": ["seq", "kind", "id", "op", "at"],
    "properties": {
        "seq": {
            "type": "integer",
            "minimum": 1,
            "description": "Commit order across every kind; never reused.",
        },
        "kind": {"type": "string", "enum": ["verdict", "assessment", "case"]},
        "id": {
            "type": "string",
            "description": "The record's id: read it through its route, or with ``include=record``.",
        },
        "op": {
            "type": "string",
            "enum": ["created", "updated"],
            "description": (
                "``created`` for an insert (an outcome or override child is a "
                "verdict insert); ``updated`` for a case's lease, release or "
                "resolve."
            ),
        },
        "at": {
            "type": "string",
            "description": (
                "When core committed the row, as UTC text; for a row backfilled "
                "at the 1.10.0 migration, the record's ``created_at``."
            ),
        },
        "record": {
            "type": ["object", "null"],
            "description": (
                "Only with ``include=record``, and then on every row: the "
                "record as its own route returns it now, which may be later "
                "than this row. Null when it no longer exists, holds what "
                "JSON cannot carry (or nests more than 512 levels, "
                "opensrm-hcmaa), or is of a kind this core does not "
                "know (opensrm-ppv4y). The record's own route tells the "
                "first two apart: 404 when it is gone, 500 when it cannot "
                "be sent."
            ),
        },
    },
}

SCHEMAS: dict[str, dict] = {"Event": _EVENT}

PATHS: dict[str, dict] = {
    "/events": {
        "get": {
            "summary": "Read the change feed",
            "description": (
                "Rows with ``seq`` greater than ``after``, oldest first: one per "
                "verdict, assessment and case insert and per case lease, release "
                "or resolve, numbered in commit order, so a cursor on ``seq`` "
                "never skips a committed row. A row is a reference: read the "
                "record through its own route, or ask for it with "
                "``include=record``. With no rows to return and "
                "``wait`` above 0, the call long-polls up to ``wait`` seconds and "
                "answers as soon as a write adds one. ``next`` is the cursor for "
                "the following call. A store from before schema 1.10.0 is "
                "backfilled with one ``created`` row per record, in "
                "``created_at`` order (opensrm-8fn6)."
            ),
            "operationId": "getEvents",
            "tags": ["events"],
            "parameters": [
                {
                    "name": "after",
                    "in": "query",
                    "required": False,
                    "description": "Return rows with a greater seq; 0 reads from the start.",
                    "schema": {"type": "integer", "default": 0, "minimum": 0},
                },
                {
                    "name": "kinds",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Only these kinds, repeated or comma-separated; absent "
                        "means every kind. An unknown kind is 422."
                    ),
                    "schema": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["verdict", "assessment", "case"]},
                    },
                    "style": "form",
                    "explode": True,
                },
                {
                    "name": "include",
                    "in": "query",
                    "required": False,
                    "description": (
                        "``record`` adds each row's record. A core older than "
                        "the parameter ignores it: its rows have no ``record`` "
                        "key. Any other value is 422."
                    ),
                    "schema": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["record"]},
                    },
                    "style": "form",
                    "explode": True,
                },
                {
                    "name": "wait",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Seconds to wait for a row when there are none; 0 answers "
                        "at once. The server clamps requests above 30 silently."
                    ),
                    "schema": {"type": "integer", "default": 0, "minimum": 0, "maximum": 30},
                },
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "description": (
                        "Most rows to return, at least 1. The server clamps "
                        "requests above 1000 silently."
                    ),
                    "schema": {"type": "integer", "default": 100, "minimum": 1, "maximum": 1000},
                },
            ],
            "responses": {
                "200": {
                    "description": (
                        "The rows (possibly none, when ``wait`` ran out), and "
                        "``next``: the last row's seq, or ``after`` when there "
                        "are none. Fewer rows than ``limit`` means the feed is "
                        "read to its end for now. ``last_seq`` is the newest seq "
                        "assigned, of any kind (0 for an empty feed): ``after`` "
                        "above it means the cursor is ahead of the feed (a store "
                        "restored from a backup), not caught up, and such a call "
                        "is answered at once, without waiting (opensrm-s11x)."
                    ),
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["events", "next", "last_seq"],
                                "properties": {
                                    "events": {
                                        "type": "array",
                                        "items": {"$ref": "#/components/schemas/Event"},
                                    },
                                    "next": {"type": "integer", "minimum": 0},
                                    "last_seq": {"type": "integer", "minimum": 0},
                                },
                            },
                        },
                    },
                },
                "422": {
                    "description": (
                        "``invalid_parameter``: ``after``, ``wait`` or ``limit`` "
                        "not a non-negative integer, ``after`` too large, "
                        "``limit`` 0, or ``kinds`` or ``include`` empty or "
                        "naming an unknown value; ``detail.param`` names it."
                    ),
                    "content": _ERROR,
                },
                "500": {"description": "``internal_error``.", "content": _ERROR},
            },
        },
    },
}
