"""Bearer-token authentication for core [opensrm-xgm4].

Implements parts 1 and 2 of the D3 decision
(nthlayer/docs/superpowers/decisions/authentication-and-identity.md): static
bearer tokens mapped to principals and roles, a loopback default, and no
silent open mode. v2 replaces how a token is checked (Biscuit), not the
principal and role model here.

Tokens file (path from ``NTHLAYER_CORE_TOKENS_FILE``), JSON::

    {"tokens": [
      {"sha256": "<hex digest of the token>", "principal": "workers", "roles": ["writer"]}
    ]}

Only the SHA-256 of each token is stored, so the file is not itself a
credential. Anything malformed refuses startup rather than skipping the bad
entry: a server that guessed at what the operator meant would admit callers,
or refuse them, by a rule nobody wrote down.

Roles: ``reader`` may call read methods (GET, HEAD, OPTIONS); ``writer``
(workers, the adapter) and ``operator`` (a human at Bench) may call every
route. ``/health`` and ``/ready`` are open. One record is operator-only: a verdict of type
``approval`` (D2 rule 1, opensrm-mleh; checked in server.post_verdict, which
is the only place the record's type is known).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

import structlog
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = structlog.get_logger()

TOKENS_FILE_ENV = "NTHLAYER_CORE_TOKENS_FILE"

ROLES: frozenset[str] = frozenset({"reader", "writer", "operator"})
# Roles that may call a route with a method outside READ_METHODS.
WRITE_ROLES: frozenset[str] = frozenset({"writer", "operator"})
READ_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})
# Roles that may write an approval record (D2 rule 1, opensrm-mleh): a writer
# such as workers may not approve the action it proposed.
APPROVAL_ROLES: frozenset[str] = frozenset({"operator"})
# Routes that need no token: liveness probes run without credentials.
OPEN_PATHS: frozenset[str] = frozenset({"/health", "/ready"})

# The principal recorded when core runs without tokens. Reserved: a tokens
# file may not name it, so a stamped "anonymous" always means "no auth".
ANONYMOUS = "anonymous"

# Where the middleware leaves the authenticated principal in the ASGI scope.
SCOPE_KEY = "nthlayer.principal"

_TOKEN_ENTRY_KEYS = frozenset({"sha256", "principal", "roles"})


class AuthMode(str, Enum):
    """How core is admitting callers. Reported by GET /whoami."""

    TOKEN = "token"
    # Loopback bind with no tokens file: today's behaviour, for the demo and
    # local development.
    OPEN = "open"
    # Any bind with no tokens file, chosen explicitly with --insecure-no-auth.
    INSECURE = "insecure-no-auth"


@dataclass(frozen=True)
class Principal:
    name: str
    roles: frozenset[str]


ANONYMOUS_PRINCIPAL = Principal(ANONYMOUS, ROLES)


class AuthConfigError(ValueError):
    """Core must not start: the tokens file or the bind is unsafe or unreadable."""


@dataclass(frozen=True)
class AuthConfig:
    mode: AuthMode
    # SHA-256 hex digest (lower case) -> principal. Empty unless mode is TOKEN.
    tokens: Mapping[str, Principal] = field(default_factory=dict)

    def authenticate(self, token: str) -> Principal | None:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return self.tokens.get(digest)


OPEN_CONFIG = AuthConfig(AuthMode.OPEN)


def _entry_error(index: int, message: str) -> AuthConfigError:
    return AuthConfigError(f"{TOKENS_FILE_ENV}: tokens[{index}]: {message}")


def parse_tokens(data: Any) -> dict[str, Principal]:
    """Validate a decoded tokens file. Raises AuthConfigError on any defect."""
    if not isinstance(data, dict) or set(data) != {"tokens"}:
        raise AuthConfigError(f'{TOKENS_FILE_ENV}: must be an object with only a "tokens" key')
    entries = data["tokens"]
    if not isinstance(entries, list) or not entries:
        # An empty list would lock out every caller while looking configured.
        raise AuthConfigError(f'{TOKENS_FILE_ENV}: "tokens" must be a non-empty list')

    tokens: dict[str, Principal] = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise _entry_error(index, "must be an object")
        if set(entry) != _TOKEN_ENTRY_KEYS:
            # Exact keys: a misspelt "role" must not silently grant nothing.
            raise _entry_error(index, f"keys must be exactly {sorted(_TOKEN_ENTRY_KEYS)}")

        digest = entry["sha256"]
        if not isinstance(digest, str) or len(digest) != 64:
            raise _entry_error(index, "sha256 must be a 64-character hex digest")
        digest = digest.lower()
        if any(c not in "0123456789abcdef" for c in digest):
            raise _entry_error(index, "sha256 must be a 64-character hex digest")
        if digest in tokens:
            raise _entry_error(index, "sha256 repeats an earlier entry")

        name = entry["principal"]
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise _entry_error(index, "principal must be a non-blank string without surrounding space")
        if name == ANONYMOUS:
            raise _entry_error(index, f"principal {ANONYMOUS!r} is reserved")

        roles = entry["roles"]
        if not isinstance(roles, list) or not roles:
            raise _entry_error(index, "roles must be a non-empty list")
        if not all(isinstance(r, str) for r in roles):
            raise _entry_error(index, "every role must be a string")
        unknown = [r for r in roles if r not in ROLES]
        if unknown:
            raise _entry_error(index, f"unknown roles {unknown}; allowed: {sorted(ROLES)}")

        tokens[digest] = Principal(name, frozenset(roles))
    return tokens


def load_tokens_file(path: str | Path) -> dict[str, Principal]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise AuthConfigError(f"{TOKENS_FILE_ENV}: cannot read {path}: {e.strerror or e}") from e
    except UnicodeDecodeError as e:
        raise AuthConfigError(f"{TOKENS_FILE_ENV}: {path} is not UTF-8") from e
    try:
        data = json.loads(text, object_pairs_hook=_refuse_repeated_keys)
    except json.JSONDecodeError as e:
        raise AuthConfigError(f"{TOKENS_FILE_ENV}: {path} is not valid JSON: {e}") from e
    return parse_tokens(data)


def _refuse_repeated_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Refuse a JSON object that names a key twice.

    ``json.loads`` keeps the last value, so a repeated ``roles`` would grant
    whatever came last with no error.
    """
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise AuthConfigError(f"{TOKENS_FILE_ENV}: key {key!r} appears twice in one object")
        obj[key] = value
    return obj


def _token_config(path: str) -> AuthConfig:
    """Token mode from the tokens file at ``path``. A blank value is a
    mistake, not "no tokens": treating it as unset would fail open."""
    if not path.strip():
        raise AuthConfigError(f"{TOKENS_FILE_ENV} is set but empty")
    return AuthConfig(AuthMode.TOKEN, load_tokens_file(path))


def is_loopback(host: str) -> bool:
    """True only for a host that cannot be reached from another machine.

    ``localhost`` or a loopback IP literal. Any other name is treated as
    reachable, since what it resolves to is not known here; ``0.0.0.0`` and
    ``::`` bind every interface.
    """
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def resolve_auth(
    host: str, *, insecure_no_auth: bool, environ: Mapping[str, str] | None = None
) -> AuthConfig:
    """Decide how core admits callers, or refuse to start (AuthConfigError).

    - Tokens file set: token mode. ``--insecure-no-auth`` with it is a
      contradiction and refused.
    - No tokens file, loopback bind: open, as before D3.
    - No tokens file, any other bind: refused unless ``--insecure-no-auth``.
    """
    env = os.environ if environ is None else environ
    path = env.get(TOKENS_FILE_ENV)
    if path is not None:
        if insecure_no_auth:
            raise AuthConfigError(
                f"--insecure-no-auth conflicts with {TOKENS_FILE_ENV}; pass one or the other"
            )
        return _token_config(path)
    if insecure_no_auth:
        return AuthConfig(AuthMode.INSECURE)
    if is_loopback(host):
        return OPEN_CONFIG
    raise AuthConfigError(
        f"refusing to bind {host} without authentication: set {TOKENS_FILE_ENV}, "
        "bind 127.0.0.1, or pass --insecure-no-auth"
    )


def log_auth_mode(config: AuthConfig, host: str) -> None:
    if config.mode is AuthMode.TOKEN:
        logger.info("core_auth_tokens", host=host, tokens=len(config.tokens))
    elif config.mode is AuthMode.INSECURE:
        logger.warning("core_auth_insecure_no_auth", host=host)
    else:
        logger.info("core_auth_open_loopback", host=host)


# -- Active configuration --

_config: AuthConfig | None = None


def set_auth(config: AuthConfig | None) -> None:
    """Install the configuration (None: resolve again from the environment)."""
    global _config
    _config = config


def get_auth() -> AuthConfig:
    """The active configuration.

    ``nthlayer-core serve`` installs one from resolve_auth before binding.
    An app served some other way (``uvicorn nthlayer_core.server:app``) falls
    back to the environment: token mode when the tokens file is set, open
    otherwise. That host is not known here, so the bind check cannot run.
    """
    global _config
    if _config is None:
        # Spelled out, not TOKENS_FILE_ENV: tests/test_deploying_doc_parity.py
        # finds the variables core reads by their literal lookups.
        path = os.environ.get("NTHLAYER_CORE_TOKENS_FILE")
        _config = OPEN_CONFIG if path is None else _token_config(path)
    return _config


def principal_of(scope: Mapping[str, Any]) -> Principal:
    """The authenticated caller of a request. Anonymous on open routes."""
    return scope.get(SCOPE_KEY, ANONYMOUS_PRINCIPAL)


def _bearer_token(scope: Scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == b"authorization":
            # UTF-8, the encoding the token's digest was taken in
            # (``authenticate``); bytes that are not UTF-8 match no token.
            try:
                text = value.decode("utf-8")
            except UnicodeDecodeError:
                return None
            scheme, _, token = text.partition(" ")
            if scheme.lower() != "bearer" or not token or token != token.strip():
                return None
            return token
    return None


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthorized"},
        status_code=401,
        headers={"WWW-Authenticate": 'Bearer realm="nthlayer-core"'},
    )


def forbidden_response(needed: frozenset[str]) -> JSONResponse:
    return JSONResponse(
        {"error": "forbidden", "detail": {"required_roles": sorted(needed)}},
        status_code=403,
    )


class AuthMiddleware:
    """Admit, refuse and record callers of every route but OPEN_PATHS.

    401 for a missing, malformed or unknown token; 403 when the caller's roles
    do not allow the method. In token mode every non-read request is logged
    with its principal and status (``core_write``). Rows with no body to stamp
    ``recorded_by`` on keep it in a column instead (opensrm-gzbq); the log is
    still the only record of a manifest reload or a lease release.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS:
            await self.app(scope, receive, send)
            return

        config = get_auth()
        method = scope["method"]
        if config.mode is AuthMode.TOKEN:
            token = _bearer_token(scope)
            principal = config.authenticate(token) if token is not None else None
            if principal is None:
                logger.info("core_auth_refused", status=401, method=method, path=scope["path"])
                await _unauthorized()(scope, receive, send)
                return
            needed = ROLES if method in READ_METHODS else WRITE_ROLES
            if not principal.roles & needed:
                logger.info(
                    "core_auth_refused", status=403, method=method,
                    path=scope["path"], principal=principal.name,
                )
                await forbidden_response(needed)(scope, receive, send)
                return
        else:
            principal = ANONYMOUS_PRINCIPAL

        scope[SCOPE_KEY] = principal
        # Open and insecure modes have only "anonymous" to record.
        if method in READ_METHODS or config.mode is not AuthMode.TOKEN:
            await self.app(scope, receive, send)
            return

        status: list[int] = []

        async def send_and_capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                status.append(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_and_capture)
        finally:
            logger.info(
                "core_write", method=method, path=scope["path"],
                principal=principal.name, status=status[0] if status else None,
            )
