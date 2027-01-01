# nthlayer-core

**Tier 1 of the [NthLayer](https://github.com/rsionnach/nthlayer) ecosystem.** Reliability-critical HTTP API server: verdict store, case management, change-freezes, manifest catalogue, heartbeats, component state.

```bash
pip install nthlayer-core
nthlayer-core serve                      # 127.0.0.1:8000, open to local callers
NTHLAYER_CORE_TOKENS_FILE=tokens.json nthlayer-core serve --host 0.0.0.0
```

Core binds 127.0.0.1 by default. Serving other machines needs a tokens file
(bearer tokens mapped to principals and roles) or an explicit
`--insecure-no-auth`; see `docs/deploying.md` → Authentication.

The console script was `nthlayer` before 4.0.0; it was renamed to `nthlayer-core` because nthlayer-generate owns `nthlayer` (opensrm-dww5).

**Upgrading from 3.x:** 4.0.0 ships no `nthlayer` compatibility shim, so update any systemd unit (`ExecStart`), Dockerfile (`CMD`/`ENTRYPOINT`), Kubernetes manifest (`command`/`args`) or process supervisor that still runs `nthlayer serve` to run `nthlayer-core serve` (the flags are unchanged); otherwise core will not start after the upgrade. Also, if nthlayer-generate is installed in the same environment, reinstall it after upgrading core, because the 3.x core package owned the `nthlayer` script file and the upgrade removes it: `pip install --force-reinstall --no-deps nthlayer-generate` (or `uv pip install --reinstall-package nthlayer-generate nthlayer-generate`).

## What it is

`nthlayer-core` is the single source of truth for the NthLayer runtime. It owns the SQLite store, exposes an HTTP API, and is the only component that touches the database. Tier 2 workers ([`nthlayer-workers`](https://github.com/rsionnach/nthlayer-workers)) and the Tier 3 operator TUI ([`nthlayer-bench`](https://github.com/rsionnach/nthlayer-bench)) talk to core exclusively over HTTP — never directly to SQLite.

Core availability = product availability. Worker failure is degradation; core failure is an outage.

- **Stateful, no LLM.** Pure transport. Decisions live elsewhere.
- **Python · Starlette · uvicorn · SQLite (WAL).**
- **Apache 2.0** licensed.

## Why a single API server

The v1.5 architecture moved away from per-component SQLite databases for two reasons:

1. **Lineage and case state need a single consistent view.** A verdict written by the measure module must be linkable from a case opened by the bench TUI without cross-DB joins.
2. **Workers should be replaceable.** Any worker can crash, restart, or be re-deployed without touching shared state. Core holds the state; workers hold cursors.

## HTTP API surface

Core exposes the following resources. All responses are JSON. Verdicts are immutable — `POST /verdicts/{id}/outcome` creates a NEW `outcome_resolution` verdict naming the original by an `outcome_of` relation rather than mutating the original, and only while the outcome in effect is pending (422 `outcome_not_open` otherwise), and `POST /verdicts/{id}/override` likewise records a child naming it by `reverses` and `outcome_of`; `POST /verdicts` refuses such children (opensrm-bjlu). A repeated `POST` of a stored verdict, assessment or case with the same content answers 200 `duplicate: true`; different content is 409 `duplicate` (opensrm-rmf9). Verdict reads return the outcome in effect (the latest outcome child, OpenSRM A1 §4.6 C3) and a `derived` block with `reversed` and `outcome_in_effect_id`.

| Resource | Endpoints |
|---|---|
| Verdicts | `POST /verdicts`, `GET /verdicts`, `GET /verdicts/{id}`, `GET /verdicts/{id}/ancestors`, `GET /verdicts/{id}/descendants`, `GET /verdicts/{id}/referrers` (by typed relation; opensrm-62qy), `POST /verdicts/{id}/outcome` |
| Assessments | `POST /assessments`, `GET /assessments`, `GET /assessments/{id}` |
| Deploy and config changes | `POST /changes`, `GET /changes` |
| Change feed | `GET /events` (rows after a `seq` cursor, each with its record on `include=record`, long-poll with `wait`; opensrm-8fn6) |
| Named leases | `POST /leases/{name}`, `DELETE /leases/{name}`, `GET /leases/{name}` (opensrm-s85o) |
| Cases | `POST /cases`, `GET /cases`, `GET /cases/{id}`, `PUT /cases/{id}/lease`, `DELETE /cases/{id}/lease`, `PUT /cases/{id}/resolve` |
| Change freezes | `POST /change-freezes`, `GET /change-freezes`, `PUT /change-freezes/{name}/lift` |
| Heartbeats | `POST /heartbeats`, `GET /heartbeats` |
| Component state | `PUT /component-state/{component}` (checked against a named lease with `?lease=&holder=`; opensrm-3fw1), `GET /component-state/{component}` |
| Suppressions | `POST /suppressions`, `GET /suppressions` |
| Manifests | `GET /manifests`, `GET /manifests/{service}`, `POST /manifests/-/reload` |
| Monitoring | `GET /monitoring/stuck-action-requests` |
| Health | `GET /health` |

### Priority derivation

Cases without an explicit `priority` are derived from `blast_radius` + `has_active_incident`:

| blast_radius | active_incident | priority |
|---|---|---|
| `production` | true | P0 |
| `production` | false | P1 |
| `staging` | true | P1 |
| `staging` | false | P2 |
| dev / ephemeral / unknown | any | P3 |

## Configuration

| Env var | Purpose | Default |
|---|---|---|
| `NTHLAYER_STORE_PATH` | SQLite database path | `nthlayer.db` |
| `NTHLAYER_MANIFESTS_DIR` | Directory of OpenSRM YAML manifests | unset (catalogue empty) |

For step-by-step deployment, troubleshooting, and Litestream hardening, see [`docs/deploying.md`](docs/deploying.md).

## Schema (v1.10.0)

14 tables, string IDs, JSON TEXT content:

- `verdicts` — immutable records with lineage
- `assessments` — non-decision component outputs
- `cases` — bench domain model with lease management
- `change_freezes` — RBAC §7 freeze documents
- `heartbeats` — component liveness (upsert per instance)
- `component_state` — persistent worker state across restarts: the whole JSON object a component PUTs, returned as sent
- `suppressions` — suppression audit trail
- `rekor_anchors` — empty in v1.5; populated in v2 (forward-compat)
- `lineage` — pre-computed transitive closure of `parent_ids` (the verdict chain) for fast ancestor/descendant queries
- `relations` — typed relations (`outcome_of`, `reverses`, `annotates`, `cause`, `evidence`, `trigger`) indexed by target and kind
- `changes` — deploy and config changes posted to `/changes`, for correlate to attach to breaches; never pruned
- `events` — the change feed: one row per verdict, assessment and case write, numbered by `seq` in commit order
- `leases` — named leases, one holder each, expiring unless renewed
- `schema_meta` — schema version

WAL mode + `PRAGMA synchronous=NORMAL` + `busy_timeout=5000`. Thread-local connection pool. `BEGIN IMMEDIATE` for all writes. Retention is policy-driven (a verdict is only pruned when old AND no kept verdict reaches it: the kept set starts with the verdicts inside the window and those a case references, and takes in their chain ancestors and every verdict they name by `outcome_of`, `reverses`, `annotates` or `cause`, to a fixpoint); `rekor_anchors` are never pruned.

## CLI

```bash
nthlayer-core serve [--host 127.0.0.1] [--port 8000] [--insecure-no-auth]   # start the HTTP server
nthlayer-core -V                                    # print version
```

## NthLayer ecosystem

`nthlayer-core` is one of seven repos. Each component works alone; composition happens through OpenSRM manifests + the core HTTP API.

| Repo | Tier | Role |
|---|---|---|
| [`opensrm`](https://github.com/rsionnach/opensrm) | — | The OpenSRM specification |
| [`nthlayer-common`](https://github.com/rsionnach/nthlayer-common) | — | Shared library (verdicts, manifests, LLM wrapper, CoreAPIClient) |
| [`nthlayer-generate`](https://github.com/rsionnach/nthlayer-generate) | — | Build-time compiler: specs → Grafana, Prometheus, SLOs, Backstage |
| [`nthlayer-core`](https://github.com/rsionnach/nthlayer-core) | **1** | This repo — HTTP API + state |
| [`nthlayer-workers`](https://github.com/rsionnach/nthlayer-workers) | **2** | observe / measure / correlate / respond / learn worker modules |
| [`nthlayer-bench`](https://github.com/rsionnach/nthlayer-bench) | **3** | Operator TUI |
| [`nthlayer`](https://github.com/rsionnach/nthlayer) | — | Project front door + meta-package (`pip install nthlayer`) |

## Licence

Apache 2.0
