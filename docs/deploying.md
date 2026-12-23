# Deploying nthlayer-core

> Core-only deployment guide for evaluators. Workers and bench have their own surfaces.

`nthlayer-core` is open source under the Apache License 2.0 (see [LICENSE](../LICENSE)).

## Tutorial: zero to first verdict

This tutorial takes you from a fresh machine to a running `nthlayer-core`
server that has accepted and returned its first verdict. Plan on under
fifteen minutes. Every command below has been executed end-to-end; the
output shown is what you should see.

### 1. Install uv

`nthlayer-core` is distributed on PyPI; this tutorial uses
[uv](https://docs.astral.sh/uv/).

Follow the upstream install instructions:
<https://docs.astral.sh/uv/getting-started/installation/>. Any recent
`uv` (≥ 0.5) will work.

### 2. Install nthlayer-core

```bash
uv tool install nthlayer-core
```

This installs the latest release, which suits the tutorial. For a
deployment, pin the version so a restart or a rebuilt host runs what you
tested:

```bash
uv tool install nthlayer-core==X.Y.Z
```

Releases and their changelogs are on PyPI
(<https://pypi.org/project/nthlayer-core/#history>) and in the repository's
[CHANGELOG.md](../CHANGELOG.md). A major version can change the HTTP contract, so pin
`nthlayer-workers` and `nthlayer-bench` to versions released against the
same core major, as the NthLayer meta-package's dependency ranges do.

Verify the install:

```bash
nthlayer-core --version
```

```
nthlayer-core X.Y.Z
```

The console script was `nthlayer` before 4.0.0; it was renamed to `nthlayer-core` because nthlayer-generate owns `nthlayer` (opensrm-dww5).

**Upgrading from 3.x:** 4.0.0 ships no `nthlayer` compatibility shim, so update any systemd unit (`ExecStart`), Dockerfile (`CMD`/`ENTRYPOINT`), Kubernetes manifest (`command`/`args`) or process supervisor that still runs `nthlayer serve` to run `nthlayer-core serve` (the flags are unchanged); otherwise core will not start after the upgrade. Also, if nthlayer-generate is installed in the same environment, reinstall it after upgrading core, because the 3.x core package owned the `nthlayer` script file and the upgrade removes it: `pip install --force-reinstall --no-deps nthlayer-generate` (or `uv pip install --reinstall-package nthlayer-generate nthlayer-generate`).

### 3. Choose a manifests directory

`nthlayer-core` serves a read-only catalogue of OpenSRM service
manifests from a directory you point it at. For this tutorial you have
two options.

**Option A — use the OpenSRM examples.** Clone the spec repo and
point the server at its `examples/` directory:

```bash
git clone https://github.com/rsionnach/opensrm
cd opensrm
```

You will use `opensrm/examples/` as your manifests directory in
step 4.

**Option B — start empty.** An empty directory is valid; the server
starts, accepts and returns verdicts, and `GET /manifests` simply
returns an empty list.

```bash
mkdir empty-dir
```

This tutorial uses Option A from here on (Option B users substitute
`./empty-dir` for `./examples` in step 4).

### 4. Start the server

From inside the `opensrm/` directory:

```bash
NTHLAYER_MANIFESTS_DIR=./examples nthlayer-core serve
```

You should see the server come up on port 8000:

```
INFO:     Started server process [<pid>]
INFO:     Waiting for application startup.
INFO:     Application startup complete.
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

The server is ready when you see `Application startup complete.`

> The server binds to `127.0.0.1` (this machine only) and, with no tokens
> file, admits every caller, as it did before authentication. To serve other
> machines, see [Authentication](#authentication).

Leave the server running and open a second terminal for the next
steps.

### 5. Health check

```bash
curl localhost:8000/health
```

```json
{"status":"ok"}
```

`/health` is liveness: it answers while the process runs. For a load
balancer or an orchestrator's readiness probe use `/ready`, which reads the
store and answers 503 `{"status":"not_ready"}` when it cannot. Both are open,
with or without a tokens file [opensrm-inf4].

### 6. Post a verdict

A verdict is the unit of recorded outcome in NthLayer. `POST /verdicts`
requires `id`, `type`, and `created_at`. Adding `service` and `outcome`
makes the verdict useful to a worker downstream.

```bash
curl -X POST localhost:8000/verdicts \
  -H 'Content-Type: application/json' \
  -d '{
    "id": "verdict-001",
    "type": "verdict.created",
    "created_at": "2026-06-16T12:00:00Z",
    "service": "demo-service",
    "outcome": {"status": "pass"}
  }'
```

```json
{"id":"verdict-001"}
```

### 7. Fetch the verdict by id

```bash
curl localhost:8000/verdicts/verdict-001
```

```json
{"id":"verdict-001","type":"verdict.created","created_at":"2026-06-16T12:00:00Z","service":"demo-service","outcome":{"status":"pass"}}
```

### 8. List all verdicts

```bash
curl localhost:8000/verdicts
```

```json
[{"id":"verdict-001","type":"verdict.created","created_at":"2026-06-16T12:00:00Z","service":"demo-service","outcome":{"status":"pass"}}]
```

You now have a `nthlayer-core` server running on `localhost:8000`
that has stored, returned, and listed a verdict. From here you can
wire in a worker (see `nthlayer-workers`) or explore the rest of the
API surface via the OpenAPI spec at `GET /openapi.json`.

## Reference

### CLI

```
nthlayer-core serve [--host HOST] [--port PORT] [--insecure-no-auth]   # defaults 127.0.0.1:8000
nthlayer-core --version                                                # also -V
```

The CLI surface is intentionally minimal: one subcommand (`serve`) with
three flags (`--host`, `--port`, `--insecure-no-auth`) plus a top-level
`--version`. `--insecure-no-auth` is described under
[Authentication](#authentication). The store path, manifests directory and
tokens file are configured via environment variables rather than flags by
design — they are deployment-environment concerns
(filesystem layout, persistent volumes), not per-invocation choices.
See Environment variables below.

### Environment variables

| Env var | Purpose | Default |
|---|---|---|
| `NTHLAYER_STORE_PATH` | SQLite database path | `nthlayer.db` (cwd-relative) |
| `NTHLAYER_MANIFESTS_DIR` | Directory of OpenSRM YAML manifests | unset (catalogue empty) |
| `NTHLAYER_CORE_TOKENS_FILE` | JSON file of token hashes, principals and roles | unset (no authentication; loopback only) |
| `NTHLAYER_RETENTION_INTERVAL_SECONDS` | Seconds between store retention runs; `0` turns the schedule off | `86400` (daily) |

**`NTHLAYER_STORE_PATH`** — when unset, the server opens `nthlayer.db`
in the process's current working directory and SQLite's WAL mode adds
`nthlayer.db-wal` and `nthlayer.db-shm` alongside it. Relative paths
resolve against the server's cwd at startup, not the cwd at install
time or the path of the `uv tool` shim, so a process supervisor that
chdirs before `exec` will land the database in that target directory.
The path requires read and write access; when unset or relative the
containing directory must also be writable so SQLite can create the
WAL and shared-memory sidecar files. A server started from a read-only
directory will appear to start cleanly and then fail on the first
write request (see Troubleshooting).

**`NTHLAYER_MANIFESTS_DIR`** — when unset, the catalogue initialises
empty and `GET /manifests` returns `[]`; verdict, case, and assessment
endpoints still function normally. Relative paths resolve against the
server's cwd at startup. The path requires read access on the
directory and on every `*.yaml` and `*.yml` file inside it. An empty
directory is a valid configuration — the server starts, the catalogue
is empty, and verdicts continue to be accepted and returned. A path
that does not exist or is not a directory is treated the same as
unset: the catalogue is empty and no error is raised at startup. An
**empty-string** value (e.g. `NTHLAYER_MANIFESTS_DIR=` in a `.env`
file) is NOT equivalent to unset — it resolves to the server's cwd,
which usually IS a directory, so the catalogue silently scans cwd for
`*.yaml` and `*.yml`. Leave the variable unset rather than setting it
to empty.

**`NTHLAYER_RETENTION_INTERVAL_SECONDS`**: the server runs store retention
(365 days for verdicts and cases, 90 for assessments, change freezes and
suppressions, 1 for heartbeats; see `docs/architecture.md`) once at startup
and then every interval, off the request path. Each run logs
`core_retention_run` with the rows it deleted; a failed run logs
`core_retention_failed` and the next one tries again. `0` turns the schedule
off, for a deployment that prunes some other way. A value that is not a whole
number of seconds, is negative, or is over a year (31536000) stops startup
[opensrm-inf4].

**`NTHLAYER_CORE_TOKENS_FILE`**: see [Authentication](#authentication).
Unlike the manifests directory, a path that cannot be read, an empty value
or a malformed file stops the server at startup.

### Authentication

Core identifies callers by bearer token [opensrm-xgm4]. Each request sends
`Authorization: Bearer <token>`; core looks up the token's SHA-256 in the
tokens file and admits the caller as that entry's principal.

```json
{"tokens": [
  {"sha256": "<sha256 hex of the token>", "principal": "workers", "roles": ["writer"]},
  {"sha256": "<sha256 hex of another token>", "principal": "bench-alice", "roles": ["operator"]}
]}
```

Make a token and its hash with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
and `printf %s "$TOKEN" | sha256sum`. The file holds only hashes, so it is
not itself a credential. Every entry has exactly the three keys, a 64-digit
hex `sha256` that no other entry repeats, a non-blank `principal` (not
`anonymous`, which is reserved) and a non-empty `roles` list. One principal
may have several tokens, for rotation. The file is read at startup: restart
core after editing it.

| Role | May call |
|---|---|
| `reader` | GET routes |
| `writer` | every route (workers, the override adapter), but may not post an approval |
| `operator` | every route (a human at Bench), approvals included |

- A missing, malformed or unknown token is `401 {"error": "unauthorized"}`;
  a token whose roles do not allow the method is `403 {"error":
  "forbidden"}`. `GET /health` needs no token.
- A verdict of type `approval` (an operator approving a remediation) is
  stored only from a principal with the `operator` role; from any other it
  is `403` with `detail.required_roles: ["operator"]` and nothing is
  stored. Give the workers token (which respond uses) only `writer`, never
  `operator`, so workers cannot approve what they proposed. **Upgrading
  from 5.0.0:** a Bench token that holds only `writer` could approve there
  and is refused now, so give every Bench token `operator` before upgrading.
- `GET /whoami` returns the caller's `principal`, `roles` and the `auth`
  mode: `token`, `open` or `insecure-no-auth`.
- Core stamps the caller's principal as `recorded_by` on every verdict
  (outcome and override children included), assessment, change and change
  freeze it stores, replacing any `recorded_by` in the body and keeping
  the body's own producer fields. Rows with no stored body keep it in a
  column (schema 1.8.0): cases (`recorded_by`, `lease_recorded_by`,
  `resolution_recorded_by`), heartbeats and suppressions (`recorded_by`,
  served on their reads), component state and freeze lifts (stored only).
  Every write in token mode is also logged as `core_write` with the
  principal and status, manifest reloads and lease releases included.

Which mode core starts in:

| Tokens file | `--host` | `--insecure-no-auth` | Result |
|---|---|---|---|
| set | any | no | `token`: every caller needs a token |
| set | any | yes | refuses to start (the two contradict) |
| unset | `127.0.0.1`, `::1`, `localhost` | no | `open`: every caller is `anonymous` |
| unset | anything else (`0.0.0.0` included) | no | refuses to start, exit 2 |
| unset | any | yes | `insecure-no-auth`: as `open`, logged as a warning at startup |

### Manifests directory layout

The catalogue loads every file matching `*.yaml` or `*.yml` at the top
level of `NTHLAYER_MANIFESTS_DIR`. The loader does not recurse into
subdirectories — files under nested folders are ignored. Convention is
one service per file, named after the service. Each file is parsed as
an OpenSRM reliability manifest; the service name comes from the
manifest's `name` field, not the filename.

Sample manifests live in the OpenSRM examples directory:
<https://github.com/rsionnach/opensrm/tree/main/examples>.

After editing files in the manifests directory, trigger a hot reload
with `POST /manifests/-/reload`. The server picks up new, changed, and
deleted files without a restart and returns a JSON object with the
changed service names under `changed` and the resulting catalogue size
under `total`.

For manifest schema and authoring guidance, see the manifest authoring
guide (forthcoming).

### Troubleshooting

Seven failure modes account for nearly every fresh-machine deployment
problem. Table summarises symptoms; paragraphs below give the diagnosis.

| # | Symptom | Cause | Fix |
|---|---|---|---|
| 1 | `nthlayer-core: command not found` after install | uv tool-shim dir not on `PATH` | `uv tool update-shell` (or add `~/.local/bin` to `PATH`) |
| 2 | `OSError: [Errno 48/98] Address already in use` | Port 8000 taken | `nthlayer-core serve --port 8001` or kill the prior process |
| 3 | `sqlite3.OperationalError: unable to open database file` | Cwd not writable, or `NTHLAYER_STORE_PATH` points at a missing dir, **or points at a directory itself instead of a file** | `NTHLAYER_STORE_PATH=/var/lib/nthlayer/store.db` (ensure dir exists and is writable; the path is the file, not the directory) or chdir to a writable dir |
| 4 | `sqlite3.OperationalError: database is locked` (persistent, not transient) | Two `nthlayer-core serve` processes on the same DB | Kill the duplicate; one writer per store. WAL + 5s busy-timeout handles transient contention, not two writers |
| 5 | `GET /manifests` returns `[]` despite `NTHLAYER_MANIFESTS_DIR` set | Relative path resolved from wrong cwd, or dir is empty/missing | Use an absolute path; check server logs for the load summary |
| 6 | One manifest missing from `GET /manifests` even though the file exists | Invalid YAML or schema mismatch; catalogue skips bad manifests rather than crashing the server | Check server logs for the parse error; fix the YAML; `POST /manifests/-/reload` |
| 7 | Local `curl` works, remote `curl` times out | Cloud firewall / security group / host firewall blocks 8000 | Open the port, or bind `--host 127.0.0.1` and SSH-tunnel |

#### 1. Command not found

`uv tool install` writes a shim to `~/.local/bin` (Linux/macOS) and
prints a warning if that directory is not on `PATH`. If you missed the
warning, `uv tool update-shell` edits your shell rc to add it; opening
a new terminal then resolves `nthlayer-core`. Verify with `which nthlayer-core`.
On macOS with zsh, a stale `~/.zshrc` cache or a non-login shell can
also hide the shim — `exec zsh -l` forces a re-read.

#### 2. Port in use

The exact error is `OSError: [Errno 48] Address already in use` on
macOS and `[Errno 98]` on Linux. Confirm with `lsof -i :8000` (macOS)
or `ss -ltnp 'sport = :8000'` (Linux); the output names the process
holding the port. Either kill it or pass `--port 8001` (or any free
port) to `nthlayer-core serve`. Re-running a backgrounded server without
killing the prior process is the usual cause.

#### 3. Store path not writable

SQLite needs to create the database file and, in WAL mode, the
`-wal` and `-shm` sidecar files next to it. A relative
`NTHLAYER_STORE_PATH` (or the default `nthlayer.db`) resolves against
the server's cwd at startup; if that directory is read-only the open
fails on the first write request, not at startup. The failure surfaces
server-side as a structlog `core_store_error` event from
`_store_error_response` (server.py:33) with the SQLite message in the
log record; the client sees a generic `{"error": "internal_error"}`
500. Grep the server log for `core_store_error` to confirm. The fix
is to point `NTHLAYER_STORE_PATH` at a durable, writable absolute
path — `/var/lib/nthlayer/store.db` is the conventional choice for a
systemd unit (create the directory and chown it to the service user
first) — or chdir to a writable directory before `exec`. For a
quick unstick on a fresh install where you don't yet have
`/var/lib/nthlayer` provisioned, `NTHLAYER_STORE_PATH=/tmp/nthlayer.db`
works but does not survive reboot on distros where `/tmp` is tmpfs.
Container images that run as a non-root user need a writable volume
mounted at the store path.

#### 4. Database locked

The store opens with `PRAGMA journal_mode=WAL`,
`PRAGMA synchronous=NORMAL`, and `PRAGMA busy_timeout=5000`
(store.py:167–169). WAL allows concurrent readers alongside one
writer, and the 5s busy-timeout absorbs transient contention from a
single process's connection pool. A `database is locked` error that
persists past 5s indicates two writers on the same file — typically a
second `nthlayer-core serve` started against the same `NTHLAYER_STORE_PATH`.
Kill the duplicate; the single-writer invariant is load-bearing. A
stale `nthlayer.db-wal` file alone is not the cause and should not be
deleted while any process holds the database open.

#### 5. Manifests directory not loaded

On startup the catalogue logs `catalogue_loaded` with `count=` and
`directory=` (the resolved absolute path). If `count=0` and the
`directory=` path is not what you intended, the relative
`NTHLAYER_MANIFESTS_DIR` resolved against the wrong cwd. If the
log line is missing entirely, the path does not exist or is not a
directory — the catalogue silently treats this the same as unset
(catalogue.py:51) and `GET /manifests` returns `[]`. Use an absolute
path and confirm with `ls "$NTHLAYER_MANIFESTS_DIR"/*.y*ml`. Files
under nested subdirectories are also ignored.

#### 6. One manifest missing from the list

The catalogue wraps each file's parse in `try/except` and logs
`catalogue_load_failed` with `file=` and `error=` for the failure,
then continues with the rest (catalogue.py:121). The server stays
healthy and `GET /manifests` returns the manifests that did parse.
Grep the server log for `catalogue_load_failed` to find the offending
file and the parse error; fix the YAML and call
`POST /manifests/-/reload` to pick it up without a restart. A manifest
whose `name` field collides with another file's `name` will also
appear "missing" — the later file wins in load order.

#### 7. Remote curl times out

With `--host 0.0.0.0` (and a tokens file), a local
`curl localhost:8000/health` returns `{"status":"ok"}` even when
remote clients time out. The timeout (as opposed to a connection
refused) is the tell: the SYN is being dropped, not rejected, which
means a firewall — cloud provider security group, host `ufw`/`iptables`,
or a corporate egress filter — is blocking 8000 inbound. Open the
port for trusted CIDRs, or keep the server on `--host 127.0.0.1` and
reach it through an SSH tunnel (`ssh -L 8000:localhost:8000 host`).
Core refuses to bind `0.0.0.0` without a tokens file unless started with
`--insecure-no-auth`; see [Authentication](#authentication).

#### Out of scope for this table

A few classes of failure are deliberately not covered here:

- **LLM provider keys, worker errors, judgment failures** — `nthlayer-core`
  has no LLM and no worker process; these surface only when workers
  are deployed. See `nthlayer-workers`.
- **TLS, reverse proxy, certificate renewal** — core speaks plain HTTP
  by design. See How-to: hardening for production below.
- **Rate limiting, and auth beyond static tokens** — core checks bearer
  tokens (see [Authentication](#authentication)) but has no rate limits,
  token expiry or SSO. See How-to: hardening for production below.

## How-to: run in a container

The repo's `Dockerfile` builds an image that runs `nthlayer-core serve
--host 0.0.0.0 --port 8000` [opensrm-415r]. Build it from the repo root:

```bash
docker build -t nthlayer-core .
TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
printf '{"tokens": [{"sha256": "%s", "principal": "admin", "roles": ["operator"]}]}\n' \
  "$(printf %s "$TOKEN" | sha256sum | cut -d' ' -f1)" > tokens.json
docker run -d --name nthlayer-core -p 8000:8000 -v nthlayer-data:/data \
  -v "$PWD/tokens.json:/etc/nthlayer/tokens.json:ro" \
  -e NTHLAYER_CORE_TOKENS_FILE=/etc/nthlayer/tokens.json nthlayer-core
curl -s http://127.0.0.1:8000/health      # {"status":"ok"}
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/whoami
```

- **Store.** The image sets `NTHLAYER_STORE_PATH=/data/nthlayer.db`.
  Mount a persistent volume at `/data`, or the store goes when the
  container does. Run one container per volume: SQLite has one writer.
- **Health vs store.** `GET /health` does not open the store, so it
  stays 200 when the store path cannot be written (a volume uid 10001
  cannot write, or a `NTHLAYER_STORE_PATH` whose directory does not
  exist; SQLite creates the file, not its directory). The first store
  request then answers 500. Check a new deployment with a write, as
  `scripts/docker_smoke.sh` does.
- **User.** The server runs as the non-root uid/gid 10001. A named
  volume takes `/data`'s ownership from the image; a bind mount or a
  Kubernetes volume must be writable by uid 10001 (in Kubernetes, set
  `securityContext.fsGroup: 10001`).
- **Dependencies.** The image installs nthlayer-common from PyPI, within
  the range `pyproject.toml` declares, not from a sibling checkout.
- **Authentication.** The image binds `0.0.0.0`, so it refuses to start
  without a tokens file: mount one and point `NTHLAYER_CORE_TOKENS_FILE`
  at it (`-v ./tokens.json:/etc/nthlayer/tokens.json:ro -e
  NTHLAYER_CORE_TOKENS_FILE=/etc/nthlayer/tokens.json`), or, on a network
  you trust, pass the whole argument list after the image name:
  `nthlayer-core --insecure-no-auth --host 0.0.0.0 --port 8000`. Arguments
  after the image name replace the image's `--host 0.0.0.0 --port 8000`,
  so `--insecure-no-auth` alone would bind loopback inside the container.
- **Configuration.** No secrets are baked in. Pass `NTHLAYER_MANIFESTS_DIR`
  and the other variables in [Environment variables](#environment-variables)
  with `-e`. To serve on another port, pass the flags after the image name
  and publish that port: `docker run -p 9000:9000 -v nthlayer-data:/data
  nthlayer-core --host 0.0.0.0 --port 9000`.

`scripts/docker_smoke.sh` builds the image and checks it end to end:
`/health`, the uid, the refusal to start without a tokens file (exit 2),
a 401 without a token, and a verdict, stamped `recorded_by`, surviving a
restart on the same volume.
It publishes on `127.0.0.1:18000`; set `SMOKE_PORT` to use another.

## How-to: hardening for production

Core ships static bearer-token authentication (see
[Authentication](#authentication)), single-process SQLite, and no
built-in backup. This how-to covers the one prod-hardening step with an
upstream-recommended pattern: durable storage via Litestream. SSO,
TLS, process supervision, and multi-region topology are deliberately
out of scope and pointed at your existing infrastructure — see "What
this guide does not cover" at the end.

### Durable storage with Litestream

> **Note.** This procedure is documented from upstream Litestream sources;
> end-to-end validation against real S3 storage is tracked in follow-up bead
> `opensrm-tu04.2.2`.

#### Why Litestream specifically

[Litestream](https://litestream.io) streams the SQLite write-ahead log
to S3-compatible object storage with no application changes: core
writes to SQLite normally and Litestream replicates the WAL underneath.
We recommend it because v1.5 core has no backup primitive of its own
and the WAL mode it already uses (`journal_mode=WAL` with
`synchronous=NORMAL`, see Troubleshooting row 4) is exactly the format
Litestream consumes. The canonical reference for configuration and
operational guidance is the upstream documentation at
<https://litestream.io>.

#### Process layout

`nthlayer-core serve` and `litestream replicate` run side-by-side, both
pointed at the same SQLite file (the path in `NTHLAYER_STORE_PATH`).
There are two patterns.

**Raw two-process.** Run each command in its own terminal or its own
systemd unit, both pointed at the same path:

```bash
# Terminal 1 (or systemd unit nthlayer-core.service)
NTHLAYER_STORE_PATH=/var/lib/nthlayer/store.db nthlayer-core serve

# Terminal 2 (or systemd unit nthlayer-litestream.service)
litestream replicate -config /etc/litestream.yml
```

**Wrapper.** Let Litestream supervise the serve process via `-exec`:

```bash
litestream replicate -config /etc/litestream.yml -exec "nthlayer-core serve"
```

The wrapper pattern is recommended: it gives single-process semantics
for your supervisor, and Litestream exits cleanly if either side dies,
so a process-supervisor restart re-establishes both halves together.

#### Minimal `litestream.yml`

The placeholders below are illustrative — substitute your own bucket,
region, endpoint, and credentials.

```yaml
dbs:
  - path: /var/lib/nthlayer/store.db
    replicas:
      - type: s3
        bucket: YOUR_BUCKET
        path: nthlayer-core
        endpoint: https://s3.amazonaws.com
        access-key-id: ${AWS_ACCESS_KEY_ID}
        secret-access-key: ${AWS_SECRET_ACCESS_KEY}
```

The `path:` value matches the durable store path established in
Troubleshooting row 3. See Litestream's docs at <https://litestream.io>
for the full configuration schema, including non-S3 replica types and
retention tuning.

Verify replication is actually happening (a wrong bucket name or wrong
credentials lets `litestream replicate` log errors and retry while
`nthlayer-core serve` writes locally — the operator believes the store is
durable when it is not). Run `litestream snapshots /var/lib/nthlayer/store.db`
after a few writes; a successful replica produces at least one snapshot
entry. No snapshots after sustained writes means the replica isn't
landing — check Litestream's logs for the auth/bucket error.

#### Restore procedure

To recover the database from the replica:

```bash
litestream restore -o /var/lib/nthlayer/store.db s3://YOUR_BUCKET/nthlayer-core
```

You would run this in two situations: cold-starting a new VM that has
no local store yet, or recovering from disk loss on the existing host.
The server must not be running while the restore is in progress —
Litestream and `nthlayer-core serve` both want to own the SQLite file, and
overlapping ownership corrupts the restore.

#### What this does NOT give you

- **Not HA.** The single-writer invariant is preserved; replicas are
  cold object-storage copies, not warm standbys ready to take writes.
- **Not point-in-time-with-zero-data-loss.** The recovery bound is the
  last replicated WAL frame — typically under a second of lag, but not
  zero. Writes acknowledged by core in the final sub-second before a
  crash may not be in the replica.
- **Not multi-writer.** Core remains the sole writer; Litestream does
  not enable horizontal scale or active-active topology.

If you need stronger guarantees than these, Litestream is not the right
tool and v1.5 core is not the right runtime — escalate to a
Postgres-backed v2 or a fully different storage layer.

#### What this guide does not cover

The following production topics are deliberate non-goals for this
guide, not future-TODO links:

- **TLS, reverse proxy, SSO** — front core with your existing gateway
  (Cloudflare, Caddy, nginx, ALB). Core speaks plain HTTP by design, so a
  bearer token crossing an untrusted network needs TLS in front of it.
- **Process supervision (systemd / docker-compose / k8s)** — pick your
  platform's pattern. The wrapper form in "The two processes" above is
  supervisor-friendly: one process to supervise, clean exit on failure.
- **Multi-region / read replicas / HA** — out of scope for v1.5 core.
  The single-writer invariant precludes active-active.
- **Migrating an existing `nthlayer.db` into a Litestream-replicated
  setup** — out of scope for this bead; document when a real user
  asks.
