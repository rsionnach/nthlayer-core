# nthlayer-core — agent-facing commands

Reliability-critical HTTP API server: verdict store, case management,
change freezes, deploy and config changes, heartbeats, component state,
manifests, suppressions, overrides. Python + Starlette + Uvicorn, stateful, no LLM.

## Stack

- Python ≥3.11, `uv`-managed.
- Runtime: Starlette + Uvicorn (ASGI).
- Tests: `pytest`, `pytest-asyncio` (`asyncio_mode = "auto"`),
  `httpx>=0.27` (via `ASGITransport`).
- Lint: `ruff`.
- Typecheck: **not configured** (no `mypy.ini`, no `pyrightconfig.json`,
  no `[tool.mypy]`/`[tool.pyright]` in `pyproject.toml`). TODO: wire
  one when the rest of the ecosystem standardises.

## Build / test / lint / run commands

```bash
uv sync                                # set up .venv
uv pip install -e .                    # editable install
uv run pytest -q                       # full suite
uv run pytest tests/test_<name>.py -v  # single file
uv run pytest -k "<expr>" -v           # single test by name
uv run ruff check src/ tests/          # lint
uv run python scripts/regen_openapi.py # regen docs/api/openapi.json
nthlayer-core serve --port 8000                 # start the HTTP server (127.0.0.1; see docs/deploying.md → Authentication)
nthlayer-core -V                               # print version
docker build -t nthlayer-core .                # container image (Dockerfile)
scripts/docker_smoke.sh                        # build + run the image, check /health and the store (SMOKE_PORT, default 18000)
```

**OpenAPI spec discipline (opensrm-tu04.1).** Any edit to a
`src/nthlayer_core/_openapi/paths_*.py` fragment or to
`openapi_spec.py`'s shared schemas MUST be followed by
`uv run python scripts/regen_openapi.py` before commit. CI test
`test_checked_in_artefact_matches` (tests/test_openapi.py) gates
this — PRs that change the spec without committing the regenerated
`docs/api/openapi.json` fail the gate.

Ecosystem testing conventions: [../nthlayer/docs/testing.md](../nthlayer/docs/testing.md).

## Runtime configuration

- `NTHLAYER_STORE_PATH` — path to SQLite db (default `nthlayer.db`).
- `NTHLAYER_MANIFESTS_DIR` — directory of OpenSRM manifest YAML files
  (optional; only the `/manifests*` endpoints depend on this).
- Test override: call `set_store(store)` / `set_catalogue(catalogue)`
  in test setup.

## Invariants

- `LIMIT_CAP` (`server.py`) and the `maximum` on every `limit` query
  parameter in `src/nthlayer_core/_openapi/paths_*.py` bump together.
  `scripts/regen_openapi.py` is necessary but not sufficient: the source
  dicts carry the number themselves. `tests/test_openapi.py` fails when a
  `maximum` differs from `LIMIT_CAP`, or when a GET route parses `limit`
  without the spec documenting it (opensrm-tu04.1.2.2.1).

## CI / release

- **Push/PR gate** (`.github/workflows/ci.yml`, opensrm-5vuz): runs
  `uv run pytest tests/` (matrix py3.11 + py3.12) and
  `uv run ruff check src/ tests/` on every push and PR to `main`.
  `concurrency: cancel-in-progress` + `permissions: contents:read`.
  Closes the prior gap where pytest only fired at release time inside
  the wheel-smoke gate.
  nthlayer-common is checked out at the tag `v<floor>` that
  `scripts/common_floor_tag.py` reads from `pyproject.toml`, so a common
  release changes nothing here until the floor moves (opensrm-nzs2.2).
- **common-main canary** (`.github/workflows/common-main-canary.yml`):
  the suite against nthlayer-common's `main`, daily and on dispatch, minus
  the floor-equality guard. Not a required check; a red run means a bead or
  a floor raise.
- `googleapis/release-please-action@v4`. Push to `main` inspects
  Conventional Commits and maintains a release PR that bumps
  `pyproject.toml` and appends `CHANGELOG.md`. Config:
  `release-please-config.json` + `.release-please-manifest.json`.
- Conventional Commit taxonomy: `feat`/`fix`/`perf`/`deps`/`refactor`/
  `docs` surface in the changelog; `chore`/`test`/`ci`/`build`/`style`
  hidden.
- Release PR merge → release-please cuts the tag → `release.yml` runs.
- **Docker smoke gate** between `twine check` and PyPI publish: a
  `python:3.11-slim` container mounts `dist/` and `tests/smoke/`
  read-only, installs the freshly-built wheel + pytest, runs the
  smoke suite. Failure blocks publish.
- **Known trigger issue:** `release.yml` fires on `release:
  published`. The `GITHUB_TOKEN`-cascade-block means
  release-please-created releases do not trigger `release.yml`
  automatically (tag `v1.1.0` did NOT auto-publish to PyPI).
  Remediation: pivot to `push: tags: ['v*']` trigger or configure
  release-please with a PAT. See bead `opensrm-pdoe`.
- **Python dependencies:** `.github/workflows/lock-refresh.yml` upgrades
  `uv.lock` each Monday, with nthlayer-common at the floor tag, and keeps
  one pull request, "Refresh the locked dependencies", on the branch
  `lock-refresh`. Majors come along, so nothing merges it by itself: read
  what it upgrades, then merge it on green CI, bound to its head. If CI is
  red on it, push the fix to that branch; the pull request then needs a
  gate, and the job fails rather than overwrite it for as long as it is
  open. It never moves the nthlayer-common floor (CLAUDE.md rule 10).
  `scripts/propose_lock.py` is nthlayer-bench's, byte for byte: change both.
- **GitHub Actions:** an action from outside GitHub is pinned to a commit,
  with its version in a comment; GitHub's own `actions/*` stay on a major
  tag. Dependabot (`.github/dependabot.yml`) proposes updates on Mondays,
  and nothing merges them by itself: read the action's changes, and check
  the commit against its tag, first [opensrm-sut3q]. `dependabot.yml` has no Python entry: Dependabot cannot
  read a path source outside this repo [opensrm-qr1w].
