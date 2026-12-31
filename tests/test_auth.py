"""Bearer-token principals and roles [opensrm-xgm4].

The contract is the D3 decision, nthlayer/docs/superpowers/decisions/
authentication-and-identity.md: a tokens file of SHA-256 token hashes, each
with a principal and roles reader / writer / operator; 401 for a missing or
unknown token, 403 for a role that does not allow the route; /health open;
recorded_by stamped on what core writes, beside the body's producer fields;
GET /whoami; loopback by default; a non-loopback bind with no tokens refused
unless --insecure-no-auth; loopback with no tokens file runs open.

Token hashes here are computed with hashlib, as an operator would with
sha256sum, never with the module under test.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest
import structlog
from httpx import ASGITransport, AsyncClient

from nthlayer_common.verdicts import create as verdict_create
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_core import cli
from nthlayer_core.auth import (
    AuthConfig,
    AuthConfigError,
    AuthMode,
    get_auth,
    is_loopback,
    load_tokens_file,
    parse_tokens,
    resolve_auth,
    set_auth,
)
from nthlayer_core.server import app, set_store
from nthlayer_core.store import Store

READER, WRITER, OPERATOR, BOTH = "tok-reader", "tok-writer", "tok-operator", "tok-both"


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _entry(token: str, principal: str, roles: list[str]) -> dict:
    return {"sha256": _sha(token), "principal": principal, "roles": roles}


TOKENS_FILE = {
    "tokens": [
        _entry(READER, "dashboards", ["reader"]),
        _entry(WRITER, "workers", ["writer"]),
        _entry(OPERATOR, "bench-alice", ["operator"]),
        _entry(BOTH, "adapter", ["reader", "writer"]),
    ]
}


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    set_store(s)
    yield s
    s.close()
    set_store(None)


@pytest.fixture
def token_mode():
    set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens(TOKENS_FILE)))


@pytest.fixture
async def client(store):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _stored_content(store: Store, table: str, key: str, value: str) -> dict:
    conn = sqlite3.connect(store.path)
    try:
        row = conn.execute(f"SELECT content FROM {table} WHERE {key} = ?", (value,)).fetchone()
    finally:
        conn.close()
    assert row is not None, f"no {table} row {value}"
    return json.loads(row[0])


def _verdict(vid: str = "v1", **fields) -> dict:
    record = {
        "id": vid, "type": "action_request", "service": "checkout",
        "created_at": "2026-12-21T10:00:00+00:00", "chain_depth": 0, "parent_ids": [],
        "producer": {"system": "nthlayer-respond"},
    }
    record.update(fields)
    return record


# -- Tokens file --


class TestParseTokens:
    def test_valid_file_maps_hash_to_principal_and_roles(self):
        tokens = parse_tokens(TOKENS_FILE)
        assert {d: (p.name, p.roles) for d, p in tokens.items()} == {
            _sha(READER): ("dashboards", frozenset({"reader"})),
            _sha(WRITER): ("workers", frozenset({"writer"})),
            _sha(OPERATOR): ("bench-alice", frozenset({"operator"})),
            _sha(BOTH): ("adapter", frozenset({"reader", "writer"})),
        }

    def test_upper_case_digest_matches(self):
        """sha256sum prints lower case; an operator may paste upper."""
        tokens = parse_tokens({"tokens": [
            {"sha256": _sha(WRITER).upper(), "principal": "workers", "roles": ["writer"]},
        ]})
        assert AuthConfig(AuthMode.TOKEN, tokens).authenticate(WRITER).name == "workers"

    def test_one_principal_may_hold_two_tokens(self):
        """Rotation: the old and the new token both name the principal."""
        tokens = parse_tokens({"tokens": [
            _entry("old", "workers", ["writer"]), _entry("new", "workers", ["writer"]),
        ]})
        config = AuthConfig(AuthMode.TOKEN, tokens)
        assert config.authenticate("old").name == config.authenticate("new").name == "workers"

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param([], id="not-an-object"),
            pytest.param({}, id="no-tokens-key"),
            pytest.param({"tokens": [], }, id="empty-list"),
            # Non-empty, so only the list rule refuses them.
            pytest.param({"tokens": 5}, id="tokens-not-a-list"),
            pytest.param({"tokens": {"a": 1}}, id="tokens-an-object"),
            pytest.param({"tokens": [_entry("a", "p", ["reader"])], "version": 1}, id="extra-top-key"),
            pytest.param({"tokens": ["abc"]}, id="entry-not-an-object"),
            # An entry that is a list holding a list: set() of it would
            # escape as TypeError, so only the object check refuses it.
            pytest.param({"tokens": [[["x"]]]}, id="entry-a-list-of-lists"),
            pytest.param({"tokens": [{"sha256": _sha("a"), "principal": "p"}]}, id="missing-roles"),
            # Valid roles beside the stray key, so only the exact-keys rule
            # (decision (b), deploying.md "exactly the three keys") refuses it.
            pytest.param({"tokens": [{**_entry("a", "p", ["reader"]), "role": "writer"}]},
                         id="stray-role-key-beside-valid-roles"),
            pytest.param({"tokens": [{**_entry("a", "p", ["reader"]), "comment": "ci"}]},
                         id="any-extra-key"),
            pytest.param({"tokens": [{**_entry("a", "p", ["reader"]), "sha256": _sha("a")[:63]}]},
                         id="digest-too-short"),
            pytest.param({"tokens": [{**_entry("a", "p", ["reader"]), "sha256": "g" * 64}]},
                         id="digest-not-hex"),
            # 64 long, so only the string rule refuses it.
            pytest.param({"tokens": [{**_entry("a", "p", ["reader"]), "sha256": ["a"] * 64}]},
                         id="digest-not-a-string"),
            pytest.param({"tokens": [{**_entry("a", "p", ["reader"]), "sha256": "a"}]},
                         id="plaintext-token-not-a-digest"),
            pytest.param({"tokens": [_entry("a", "p", ["reader"]),
                                     {**_entry("a", "q", ["writer"]),
                                      "sha256": _sha("a").upper()}]},
                         id="digest-repeated-in-another-case"),
            pytest.param({"tokens": [_entry("a", "", ["reader"])]}, id="blank-principal"),
            pytest.param({"tokens": [_entry("a", " p", ["reader"])]}, id="padded-principal"),
            pytest.param({"tokens": [_entry("a", None, ["reader"])]}, id="principal-not-a-string"),
            pytest.param({"tokens": [_entry("a", "anonymous", ["reader"])]}, id="reserved-principal"),
            pytest.param({"tokens": [_entry("a", "p", [])]}, id="no-roles"),
            pytest.param({"tokens": [_entry("a", "p", "writer")]}, id="roles-not-a-list"),
            # Its keys are known roles, so only the list rule refuses it.
            pytest.param({"tokens": [_entry("a", "p", {"reader": True})]}, id="roles-an-object"),
            pytest.param({"tokens": [_entry("a", "p", ["admin"])]}, id="unknown-role"),
            pytest.param({"tokens": [_entry("a", "p", [["writer"]])]}, id="role-a-list"),
            pytest.param({"tokens": [_entry("a", "p", [{"writer": 1}])]}, id="role-an-object"),
        ],
    )
    def test_defect_refuses(self, data):
        with pytest.raises(AuthConfigError):
            parse_tokens(data)


class TestLoadTokensFile:
    def test_reads_json(self, tmp_path):
        path = tmp_path / "tokens.json"
        path.write_text(json.dumps(TOKENS_FILE))
        assert set(load_tokens_file(path)) == {_sha(t) for t in (READER, WRITER, OPERATOR, BOTH)}

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(None, id="missing-file"),
            pytest.param(b"{not json", id="not-json"),
            pytest.param(b"\xff\xfe{}", id="not-utf8"),
            pytest.param(b"", id="empty-file"),
        ],
    )
    def test_unreadable_refuses(self, tmp_path, content):
        path = tmp_path / "tokens.json"
        if content is not None:
            path.write_bytes(content)
        with pytest.raises(AuthConfigError):
            load_tokens_file(path)

    # RFC 8259 §4: names within an object SHOULD be unique; a repeated one is
    # ambiguous, and json.loads would silently keep the last value.
    @pytest.mark.parametrize(
        "text",
        [
            pytest.param(
                '{"tokens": [{"sha256": "%s", "principal": "bench", '
                '"roles": ["reader"], "roles": ["operator"]}]}' % ("a" * 64),
                id="entry-repeats-roles",
            ),
            pytest.param(
                '{"tokens": [], "tokens": [{"sha256": "%s", "principal": "bench", '
                '"roles": ["reader"]}]}' % ("a" * 64),
                id="top-level-repeats-tokens",
            ),
        ],
    )
    def test_repeated_key_refuses(self, tmp_path, text):
        path = tmp_path / "tokens.json"
        path.write_text(text)
        with pytest.raises(AuthConfigError, match="appears twice"):
            load_tokens_file(path)


# -- Which mode core starts in (decision §2) --


class TestIsLoopback:
    @pytest.mark.parametrize("host", ["127.0.0.1", "127.8.9.10", "::1", "[::1]", "localhost", "LocalHost"])
    def test_loopback(self, host):
        assert is_loopback(host)

    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "10.0.0.1", "core.internal", "",
                                      "8.8.8.8", "2001:4860:4860::8888"])
    def test_reachable(self, host):
        assert not is_loopback(host)


class TestResolveAuth:
    @pytest.fixture
    def tokens_path(self, tmp_path):
        path = tmp_path / "tokens.json"
        path.write_text(json.dumps(TOKENS_FILE))
        return str(path)

    @pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
    def test_tokens_file_is_token_mode_on_any_host(self, tokens_path, host):
        config = resolve_auth(host, insecure_no_auth=False,
                              environ={"NTHLAYER_CORE_TOKENS_FILE": tokens_path})
        assert config.mode is AuthMode.TOKEN
        assert config.authenticate(WRITER).name == "workers"

    def test_tokens_file_with_insecure_refuses(self, tokens_path):
        with pytest.raises(AuthConfigError):
            resolve_auth("0.0.0.0", insecure_no_auth=True,
                         environ={"NTHLAYER_CORE_TOKENS_FILE": tokens_path})

    @pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
    def test_loopback_without_tokens_runs_open(self, host):
        assert resolve_auth(host, insecure_no_auth=False, environ={}).mode is AuthMode.OPEN

    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "core.internal"])
    def test_reachable_without_tokens_refuses(self, host):
        with pytest.raises(AuthConfigError):
            resolve_auth(host, insecure_no_auth=False, environ={})

    @pytest.mark.parametrize("host", ["0.0.0.0", "127.0.0.1"])
    def test_insecure_without_tokens_runs_insecure(self, host):
        assert resolve_auth(host, insecure_no_auth=True, environ={}).mode is AuthMode.INSECURE

    @pytest.mark.parametrize("value", ["", "   "])
    def test_blank_tokens_file_value_refuses(self, value):
        """Set but blank is a mistake, not "no tokens": failing open would
        serve a reachable host to anyone."""
        with pytest.raises(AuthConfigError):
            resolve_auth("127.0.0.1", insecure_no_auth=False,
                         environ={"NTHLAYER_CORE_TOKENS_FILE": value})

    def test_unreadable_tokens_file_refuses(self, tmp_path):
        with pytest.raises(AuthConfigError):
            resolve_auth("127.0.0.1", insecure_no_auth=False,
                         environ={"NTHLAYER_CORE_TOKENS_FILE": str(tmp_path / "absent.json")})


class TestGetAuthFromEnvironment:
    """An app served without the CLI (uvicorn nthlayer_core.server:app)."""

    def test_tokens_file_in_environment_is_token_mode(self, tmp_path, monkeypatch):
        path = tmp_path / "tokens.json"
        path.write_text(json.dumps(TOKENS_FILE))
        monkeypatch.setenv("NTHLAYER_CORE_TOKENS_FILE", str(path))
        assert get_auth().mode is AuthMode.TOKEN

    def test_no_tokens_file_is_open(self):
        assert get_auth().mode is AuthMode.OPEN

    async def test_unreadable_tokens_file_serves_nothing(self, tmp_path, monkeypatch, store):
        monkeypatch.setenv("NTHLAYER_CORE_TOKENS_FILE", str(tmp_path / "absent.json"))
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/verdicts")
        assert resp.status_code == 500
        assert store.query_verdicts() == []


    async def test_unreadable_tokens_file_stops_startup(self, tmp_path, monkeypatch):
        """The lifespan resolves auth before serving: a server that cannot
        read its tokens file does not start (and /health never goes green)."""
        monkeypatch.setenv("NTHLAYER_CORE_TOKENS_FILE", str(tmp_path / "absent.json"))
        with pytest.raises(AuthConfigError):
            async with app.router.lifespan_context(app):
                pass


class TestCli:
    def test_default_host_is_loopback(self):
        args = cli.build_parser().parse_args(["serve"])
        assert args.host == "127.0.0.1"
        assert args.insecure_no_auth is False

    def test_reachable_bind_without_tokens_exits_2_before_binding(self, monkeypatch):
        bound = []
        monkeypatch.setattr("nthlayer_core.server.uvicorn.run", lambda *a, **k: bound.append(k))
        monkeypatch.setattr("sys.argv", ["nthlayer-core", "serve", "--host", "0.0.0.0"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        assert bound == []

    def test_insecure_flag_reaches_the_server(self, monkeypatch):
        bound = []
        monkeypatch.setattr("nthlayer_core.server.uvicorn.run", lambda *a, **k: bound.append(k))
        monkeypatch.setattr("sys.argv",
                            ["nthlayer-core", "serve", "--host", "0.0.0.0", "--insecure-no-auth"])
        cli.main()
        assert bound == [{"host": "0.0.0.0", "port": 8000}]
        assert get_auth().mode is AuthMode.INSECURE

    # D3 §2: --insecure-no-auth is logged at startup, loudly.
    @pytest.mark.parametrize("argv,event,level", [
        (["--host", "0.0.0.0", "--insecure-no-auth"], "core_auth_insecure_no_auth", "warning"),
        ([], "core_auth_open_loopback", "info"),
    ], ids=["insecure", "open-loopback"])
    def test_startup_logs_the_mode(self, monkeypatch, argv, event, level):
        monkeypatch.setattr("nthlayer_core.server.uvicorn.run", lambda *a, **k: None)
        monkeypatch.setattr("sys.argv", ["nthlayer-core", "serve", *argv])
        with structlog.testing.capture_logs() as logs:
            cli.main()
        assert [(e["event"], e["log_level"]) for e in logs
                if e["event"].startswith("core_auth_")] == [(event, level)]

    def test_startup_logs_token_mode(self, monkeypatch, tmp_path):
        path = tmp_path / "tokens.json"
        path.write_text(json.dumps(TOKENS_FILE))
        monkeypatch.setenv("NTHLAYER_CORE_TOKENS_FILE", str(path))
        monkeypatch.setattr("nthlayer_core.server.uvicorn.run", lambda *a, **k: None)
        monkeypatch.setattr("sys.argv", ["nthlayer-core", "serve", "--host", "0.0.0.0"])
        with structlog.testing.capture_logs() as logs:
            cli.main()
        assert [(e["event"], e["log_level"]) for e in logs
                if e["event"].startswith("core_auth_")] == [("core_auth_tokens", "info")]

    def test_run_server_defaults_to_loopback(self, monkeypatch):
        import nthlayer_core.server as server_module

        bound = []
        monkeypatch.setattr("nthlayer_core.server.uvicorn.run", lambda *a, **k: bound.append(k))
        server_module.run_server()
        assert bound == [{"host": "127.0.0.1", "port": 8000}]


# -- Requests in token mode (decision §1) --


@pytest.mark.usefixtures("token_mode")
class TestTokenMode:
    async def test_health_needs_no_token(self, client):
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param({}, id="no-header"),
            pytest.param({"Authorization": "Bearer nope"}, id="unknown-token"),
            pytest.param({"Authorization": f"Basic {WRITER}"}, id="wrong-scheme"),
            pytest.param({"Authorization": "Bearer "}, id="empty-token"),
            pytest.param({"Authorization": f"Bearer  {WRITER}"}, id="double-space"),
            pytest.param({"Authorization": f"Bearer {WRITER} "}, id="trailing-space"),
            pytest.param({"Authorization": WRITER}, id="no-scheme"),
            pytest.param({"Authorization": _sha(WRITER)}, id="the-hash-itself"),
            pytest.param({"Authorization": f"Bearer {_sha(WRITER)}"}, id="hash-as-token"),
        ],
    )
    async def test_missing_or_unknown_token_is_401(self, client, store, headers):
        get = await client.get("/verdicts", headers=headers)
        post = await client.post("/verdicts", json=_verdict(), headers=headers)
        assert (get.status_code, post.status_code) == (401, 401)
        assert post.json() == {"error": "unauthorized"}
        assert post.headers["www-authenticate"].startswith("Bearer")
        assert store.get_verdict("v1") is None

    async def test_non_ascii_token_matches_its_utf8_digest(self, client):
        """sha256sum hashes the token's UTF-8 bytes; so does core."""
        set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens(
            {"tokens": [_entry("tökén", "intl", ["reader"])]})))
        resp = await client.get("/whoami", headers={"Authorization": "Bearer tökén".encode()})
        assert resp.status_code == 200
        assert resp.json()["principal"] == "intl"

    async def test_header_that_is_not_utf8_is_401(self, client):
        resp = await client.get("/whoami", headers={"Authorization": b"Bearer \xff\xfe"})
        assert resp.status_code == 401

    @pytest.mark.parametrize("header", [f"Bearer  {WRITER}", f"Bearer {WRITER} "],
                             ids=["double-space", "trailing-space"])
    async def test_padded_token_is_401_even_when_its_digest_is_listed(self, client, header):
        """The token is exactly what follows "Bearer ": a padded value is
        malformed, refused before lookup, not hashed with its spaces."""
        set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens({"tokens": [
            _entry(" " + WRITER, "padded-lead", ["writer"]),
            _entry(WRITER + " ", "padded-trail", ["writer"]),
        ]})))
        resp = await client.get("/whoami", headers={"Authorization": header})
        assert resp.status_code == 401

    async def test_empty_token_is_401_even_when_its_digest_is_listed(self, client):
        """deploying.md hashes with ``printf %s "$TOKEN" | sha256sum``; with
        TOKEN unset that lists sha256 of the empty string, and an empty bearer
        must still be refused before lookup."""
        set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens(
            {"tokens": [_entry("", "unset-token", ["operator"])]})))
        resp = await client.get("/whoami", headers={"Authorization": "Bearer "})
        assert resp.status_code == 401

    async def test_scheme_is_case_insensitive(self, client):
        resp = await client.get("/whoami", headers={"Authorization": f"bearer {WRITER}"})
        assert resp.status_code == 200

    async def test_unknown_route_without_token_is_401(self, client):
        assert (await client.get("/no-such-route")).status_code == 401

    @pytest.mark.parametrize("token", [READER, WRITER, OPERATOR, BOTH])
    async def test_every_role_may_read(self, client, token):
        assert (await client.get("/verdicts", headers=_bearer(token))).status_code == 200

    # Decision (a): GET, HEAD and OPTIONS are reads, open to any role.
    @pytest.mark.parametrize("method", ["head", "options"])
    async def test_reader_may_send_other_read_methods(self, client, method):
        resp = await getattr(client, method)("/verdicts", headers=_bearer(READER))
        assert resp.status_code not in (401, 403)

    async def test_reader_may_not_write(self, client, store):
        resp = await client.post("/verdicts", json=_verdict(), headers=_bearer(READER))
        assert resp.status_code == 403
        assert resp.json() == {"error": "forbidden",
                               "detail": {"required_roles": ["operator", "writer"]}}
        assert store.get_verdict("v1") is None

    @pytest.mark.parametrize(
        "method,path,body",
        [
            ("put", "/component-state/correlate", {"k": 1}),
            ("post", "/heartbeats", {"component": "c", "instance_id": "i"}),
            ("put", "/change-freezes/f/lift", {"lifted_by": "x"}),
            ("delete", "/cases/c1/lease", None),
            ("post", "/manifests/-/reload", None),
        ],
    )
    async def test_reader_refused_on_every_write_method(self, client, method, path, body):
        kwargs = {"headers": _bearer(READER)}
        if body is not None:
            kwargs["json"] = body
        resp = await getattr(client, method)(path, **kwargs)
        assert resp.status_code == 403

    @pytest.mark.parametrize("token,principal", [(WRITER, "workers"), (OPERATOR, "bench-alice"),
                                                 (BOTH, "adapter")])
    async def test_writer_and_operator_may_write(self, client, store, token, principal):
        resp = await client.post("/verdicts", json=_verdict(), headers=_bearer(token))
        assert resp.status_code == 201
        assert _stored_content(store, "verdicts", "id", "v1")["recorded_by"] == principal

    @pytest.mark.parametrize("token,expected", [
        (READER, {"principal": "dashboards", "roles": ["reader"], "auth": "token"}),
        (OPERATOR, {"principal": "bench-alice", "roles": ["operator"], "auth": "token"}),
        (BOTH, {"principal": "adapter", "roles": ["reader", "writer"], "auth": "token"}),
    ])
    async def test_whoami(self, client, token, expected):
        resp = await client.get("/whoami", headers=_bearer(token))
        assert resp.status_code == 200
        assert resp.json() == expected

    async def test_whoami_needs_a_token(self, client):
        assert (await client.get("/whoami")).status_code == 401

    async def test_write_is_logged_with_principal_and_status(self, client):
        with structlog.testing.capture_logs() as logs:
            await client.post("/verdicts", json=_verdict(), headers=_bearer(WRITER))
            await client.get("/verdicts", headers=_bearer(WRITER))
        writes = [e for e in logs if e["event"] == "core_write"]
        assert writes == [{"event": "core_write", "log_level": "info", "method": "POST",
                           "path": "/verdicts", "principal": "workers", "status": 201}]


# -- recorded_by on every stored body (decision §1) --


@pytest.mark.usefixtures("token_mode")
class TestRecordedBy:
    async def test_verdict_body_value_is_replaced_and_producer_kept(self, client, store):
        body = _verdict(recorded_by="someone-else")
        assert (await client.post("/verdicts", json=body, headers=_bearer(WRITER))).status_code == 201
        stored = _stored_content(store, "verdicts", "id", "v1")
        assert stored["recorded_by"] == "workers"
        assert stored["producer"] == {"system": "nthlayer-respond"}
        assert {k: v for k, v in stored.items() if k != "recorded_by"} == {
            k: v for k, v in body.items() if k != "recorded_by"}

    async def test_enveloped_verdict_is_stamped(self, client, store):
        envelope = {"specversion": "1.0", "id": "e1", "source": "nthlayer-respond",
                    "type": "nthlayer.verdict", "data": _verdict()}
        resp = await client.post("/verdicts", json=envelope, headers=_bearer(WRITER))
        assert resp.status_code == 201
        assert _stored_content(store, "verdicts", "id", "v1")["recorded_by"] == "workers"

    async def test_outcome_child_is_stamped(self, client, store):
        store.put_verdict(_verdict())
        resp = await client.post("/verdicts/v1/outcome", json={"outcome_status": "confirmed"},
                                 headers=_bearer(OPERATOR))
        assert resp.status_code == 201
        child = _stored_content(store, "verdicts", "id", "out-v1")
        assert child["recorded_by"] == "bench-alice"
        assert child["producer"]["system"] == "nthlayer-core"

    async def test_override_child_is_stamped(self, client, store):
        store.put_verdict(_verdict())
        body = {"decision_id": "v1", "service": "checkout", "corrected_action": "approve",
                "reviewer": "alice@example.com", "timestamp": "2026-12-21T11:00:00+00:00"}
        resp = await client.post("/verdicts/v1/override", json=body, headers=_bearer(BOTH))
        assert resp.status_code == 200
        assert _stored_content(store, "verdicts", "id", "override-v1")["recorded_by"] == "adapter"

    async def test_assessment_is_stamped(self, client, store):
        body = {"id": "a1", "service": "checkout", "kind": "slo",
                "created_at": "2026-12-21T10:00:00+00:00"}
        assert (await client.post("/assessments", json=body, headers=_bearer(WRITER))).status_code == 201
        assert _stored_content(store, "assessments", "id", "a1")["recorded_by"] == "workers"

    async def test_change_freeze_is_stamped_beside_declared_by(self, client, store):
        body = {"name": "f1", "declared_by": "release-manager",
                "declared_at": "2026-12-21T10:00:00+00:00",
                "active_from": "2026-12-21T10:00:00+00:00",
                "active_until": "2026-12-22T10:00:00+00:00"}
        resp = await client.post("/change-freezes", json=body, headers=_bearer(OPERATOR))
        assert resp.status_code == 201
        stored = _stored_content(store, "change_freezes", "name", "f1")
        assert (stored["recorded_by"], stored["declared_by"]) == ("bench-alice", "release-manager")

    async def test_change_is_stamped_and_a_retry_by_another_principal_is_a_duplicate(
        self, client, store
    ):
        """recorded_by is core's stamp, like received_at: a retry with the
        same content is a duplicate whoever sends it, and keeps the first."""
        body = {"id": "chg-1", "service": "checkout", "change_type": "deploy",
                "occurred_at": "2026-12-21T10:00:00Z"}
        first = await client.post("/changes", json=body, headers=_bearer(WRITER))
        retry = await client.post("/changes", json=body, headers=_bearer(BOTH))
        assert (first.status_code, retry.status_code) == (201, 200)
        assert retry.json() == {"id": "chg-1", "duplicate": True}
        assert _stored_content(store, "changes", "id", "chg-1")["recorded_by"] == "workers"

    async def test_changed_content_still_conflicts(self, client):
        body = {"id": "chg-1", "service": "checkout", "change_type": "deploy",
                "occurred_at": "2026-12-21T10:00:00Z"}
        await client.post("/changes", json=body, headers=_bearer(WRITER))
        resp = await client.post("/changes", json={**body, "summary": "other"},
                                 headers=_bearer(WRITER))
        assert resp.status_code == 409


# -- Open and insecure modes (decision §2) --


class TestOpenMode:
    async def test_no_token_needed_and_whoami_says_open(self, client):
        resp = await client.get("/whoami")
        assert resp.json() == {"principal": "anonymous",
                               "roles": ["operator", "reader", "writer"], "auth": "open"}

    async def test_writes_are_stamped_anonymous(self, client, store):
        body = _verdict(recorded_by="forged")
        assert (await client.post("/verdicts", json=body)).status_code == 201
        assert _stored_content(store, "verdicts", "id", "v1")["recorded_by"] == "anonymous"

    async def test_a_token_sent_anyway_is_ignored(self, client):
        resp = await client.get("/whoami", headers=_bearer("anything"))
        assert resp.json()["principal"] == "anonymous"

    async def test_writes_are_not_logged(self, client):
        with structlog.testing.capture_logs() as logs:
            await client.post("/verdicts", json=_verdict())
        assert [e for e in logs if e["event"] == "core_write"] == []

    async def test_insecure_mode_is_reported(self, client):
        set_auth(AuthConfig(AuthMode.INSECURE))
        resp = await client.get("/whoami")
        assert resp.json()["auth"] == "insecure-no-auth"
        assert resp.json()["principal"] == "anonymous"


# -- Approval records need an operator (D2 rule 1, opensrm-mleh) --


def _approval(vid: str = "approval-rem-1") -> dict:
    """An approval as Bench writes one (nthlayer-bench
    sre/remediation_approve.build_approval_verdict): common's verdict, wire
    ``type`` approval, judgment action approve, parent the remediation. The
    shape respond reads (nthlayer-workers respond/approval._is_approval_of)."""
    verdict = verdict_create(
        subject={"type": "custom", "ref": "rem-1", "summary": "approve restart checkout"},
        judgment={"action": "approve", "confidence": 1.0, "reasoning": ""},
        producer={"system": "nthlayer-bench", "instance": "operator"},
    )
    verdict.id = vid
    verdict.verdict_type = "approval"
    verdict.parent_ids = ["rem-1"]
    verdict.service = "checkout"
    return to_dict(verdict)


def _stored_ids(store: Store) -> list[str]:
    conn = sqlite3.connect(store.path)
    try:
        return [row[0] for row in conn.execute("SELECT id FROM verdicts ORDER BY id")]
    finally:
        conn.close()


def test_approval_fixture_is_an_approval_record():
    """The fixture carries the type and judgment respond matches on."""
    record = _approval()
    assert record["type"] == "approval"
    assert record["judgment"]["action"] == "approve"
    assert record["parent_ids"] == ["rem-1"]


@pytest.mark.usefixtures("token_mode")
class TestApprovalNeedsOperator:
    async def test_operator_may_approve_and_is_stamped(self, client, store):
        resp = await client.post("/verdicts", json=_approval(), headers=_bearer(OPERATOR))
        assert resp.status_code == 201
        assert _stored_content(store, "verdicts", "id", "approval-rem-1")["recorded_by"] == "bench-alice"

    @pytest.mark.parametrize("token", [WRITER, BOTH], ids=["writer", "reader-and-writer"])
    async def test_other_writing_roles_get_403_and_nothing_is_stored(self, client, store, token):
        resp = await client.post("/verdicts", json=_approval(), headers=_bearer(token))
        assert resp.status_code == 403
        assert resp.json() == {"error": "forbidden", "detail": {"required_roles": ["operator"]}}
        assert _stored_ids(store) == []

    async def test_the_role_is_checked_before_the_fields(self, client, store):
        body = {**_approval(), "chain_depth": []}
        assert (await client.post("/verdicts", json=body, headers=_bearer(WRITER))).status_code == 403
        assert (await client.post("/verdicts", json=body, headers=_bearer(OPERATOR))).status_code == 422
        assert store.last_seq() == 0

    async def test_enveloped_approval_from_a_writer_is_403(self, client, store):
        envelope = {"specversion": "1.0", "id": "e1", "source": "nthlayer-bench",
                    "type": "nthlayer.verdict", "data": _approval()}
        resp = await client.post("/verdicts", json=envelope, headers=_bearer(WRITER))
        assert resp.status_code == 403
        assert _stored_ids(store) == []

    async def test_refusal_is_logged_with_principal(self, client):
        with structlog.testing.capture_logs() as logs:
            await client.post("/verdicts", json=_approval(), headers=_bearer(WRITER))
        refused = [e for e in logs if e["event"] == "core_auth_refused"]
        assert [(e["status"], e["principal"], e["verdict_type"]) for e in refused] == [
            (403, "workers", "approval")]

    @pytest.mark.parametrize("verdict_type", ["remediation", "Approval", "approval_request"])
    async def test_other_types_from_a_writer_are_stored(self, client, store, verdict_type):
        """Only the exact type respond matches is an approval."""
        body = {**_approval("v-other"), "type": verdict_type}
        resp = await client.post("/verdicts", json=body, headers=_bearer(WRITER))
        assert resp.status_code == 201
        assert _stored_ids(store) == ["v-other"]

    async def test_role_is_checked_before_a_duplicate_id(self, client, store):
        """A writer learns nothing about which approvals exist."""
        store.put_verdict(_approval())
        resp = await client.post("/verdicts", json=_approval(), headers=_bearer(WRITER))
        assert resp.status_code == 403


class TestApprovalWithoutTokens:
    @pytest.mark.parametrize("mode", [AuthMode.OPEN, AuthMode.INSECURE], ids=["open", "insecure"])
    async def test_anonymous_holds_every_role_and_may_approve(self, client, store, mode):
        set_auth(AuthConfig(mode))
        resp = await client.post("/verdicts", json=_approval())
        assert resp.status_code == 201
        assert _stored_content(store, "verdicts", "id", "approval-rem-1")["recorded_by"] == "anonymous"
