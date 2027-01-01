# nthlayer-core

Reliability-critical HTTP API server: verdict store, case management,
change freezes, deploy and config changes, heartbeats, component state,
manifests, suppressions, overrides. Python + Starlette + Uvicorn, **stateful, no LLM**.

The single writer to the SQLite store. Workers and bench access it
exclusively via this API — never via direct store access.

## Stack

Python ≥3.11, `uv`-managed. Starlette + Uvicorn ASGI runtime.

## Build / test / lint / run commands

→ See `AGENTS.md`.

## Hard rules

These are load-bearing — wrong-side mistakes either corrupt the
verdict chain, leak SQLite internals, break the one-override-wins
contract, or violate the "core is the only writer" invariant.

1. **Single writer.** The core process is the only thing that opens
   the SQLite db. Workers and bench access state via the HTTP API.
   Do not add direct-store access from other repos. Do not add a
   second writer (e.g. a CLI tool that mutates verdicts) — if such
   a tool is needed, route it through this API.

2. **Verdicts are immutable; outcomes and overrides are children.** No
   path writes a stored verdict in place (opensrm-9pz6 removed the last
   one, `Store.update_outcome`, which now only raises because common's
   VerdictStore ABC declares it). Two paths write children, both built by
   `_child_of` in common's `to_dict` shape with `parent_ids=[original]`
   kept; the top-level `outcome_status`, `resolution`, `reasoning` mirror
   was dropped under opensrm-i0jq (learn never read it; bench reads the
   derived outcome from 1.8.0; rows stored with it are read unchanged):
   - **Outcome** (`POST /verdicts/{id}/outcome`) writes an
     `outcome_resolution` child naming the original by an `outcome_of`
     relation (verdict-wire-shape.md decision 2), only while the outcome in
     effect is pending: `Store.record_outcome` decides in one `BEGIN
     IMMEDIATE` transaction, 409 `duplicate` first (a taken child id, the
     answer learn and respond read as already written), then 422
     `outcome_not_open` with no `detail` [opensrm-c4f3]. Do not split the
     check from the write.
   - **Override** (`POST /verdicts/{id}/override`, the override-adapter
     sidecar's path) writes ONE child `override-<id>` naming the original by
     both `reverses` and `outcome_of`, outcome `overridden` carrying the
     Override, timestamped at the event's own time (A1 §4.6: an override is
     an `nthlayer.reversal`, C2/C3 rank on it).
   - **Reads derive, never write** (opensrm-5lo1). `get_verdict`,
     `query_verdicts`, `ancestors_of`, `descendants_of` and `referrers_of`
     return each verdict's outcome in effect (latest outcome child by
     timestamp, ties to the later rowid, A1 §4.6 C3; legacy `parent_ids` children of type
     `outcome_resolution` with no `outcome_of` relation count) and a
     `derived` block `{reversed, outcome_in_effect_id}` (C2). `reversed` is
     also true for a legacy row a pre-9pz6 `/override` mutated in place
     (stored `outcome.status` `overridden`, the row naming nothing by
     `outcome_of`/`reverses`); no migration. `Store.get` stays RAW: it is
     the VerdictStore round-trip of what was written under an id; no write
     path decides on it. Do not persist derived state.
   - **Children come only through those two routes** [opensrm-bjlu]. `POST
     /verdicts` refuses 422 `verdict_invalid` a record that reads would
     count as an outcome or reversal child (an `outcome_of` or `reverses`
     relation, or type `outcome_resolution`), so nothing skips their
     transaction's check.
   - **A repeated id with the same content is 200 `duplicate: true`**
     [opensrm-rmf9]: `Store.put_verdict_once` and its assessment and case
     twins decide in one write transaction, core's `recorded_by` aside (a
     case compares its creation fields, not its lifecycle). Different
     content stays 409 `duplicate`, which learn and respond read as already
     written.
   - Do not add an in-place path. Do not add `PUT/PATCH /verdicts/{id}`.

3. **One override wins, decided on the derived read in one transaction.**
   `Store.record_override` holds a `BEGIN IMMEDIATE` write lock from the
   first read to the insert: an already-reversed verdict (a `reverses`
   child, or a legacy in-place override) answers 200 to an identical
   replay (common's `Override` equality, timestamp included) and 409 to a
   different one, writing nothing; an outcome in effect outside common's
   `OPEN_FOR_OVERRIDE` is 422 `override_not_open`, with no `detail` (its own
   code since opensrm-921s, so a client cannot read it as a refused body);
   otherwise the child is written. The
   deterministic child id `override-<id>` backs this up: a duplicate-id
   insert is 409. A verdict with no `outcome` reads pending (common's
   `from_dict` default), so legacy data stays overridable. Pinned by
   `tests/test_override_child.py`. Do not split the check from the write.

4. **CloudEvents envelope auto-detect, distinct error codes per route.**
   Body with top-level `specversion` → unwrap envelope before
   validation; without → raw dict (back-compat; v2 will require
   envelope). On error:
   - 400 `envelope_invalid` (cannot unwrap, `envelope_version=null`).
   - 422 `verdict_invalid` on POST `/verdicts` (server.py:243) or
     `assessment_invalid` on POST `/assessments` (server.py:449) —
     inner record fails required-field validation. The body carries
     `envelope_version=null` for raw or `"1.0"` for unwrapped so
     callers can distinguish.
     So does a field no JSON response could carry back (NaN, a lone
     surrogate, more than 512 levels): `unsendable_field` [opensrm-68mwp].
     POST `/cases` answers `case_invalid`, POST `/changes` `change_invalid`,
     and PUT `/component-state` has the store's own check. Every other route
     refuses one as `invalid_json`, in `_parse_json_body`; a new route gets
     that by default. Do not opt one out
     (`check_sendable=False`) unless it makes the check itself.
   Pinned in `test_api.py`. Do not collapse these to a single 4xx.
   The historical `record_invalid` name was retired during
   opensrm-tu04.1.2 — handlers and the OpenAPI 3.1 spec use the
   per-route names.

5. **Store errors do not leak SQLite internals to clients.**
   `_store_error_response(handler, exc, **context)` logs the full
   exception server-side via structlog (`core_store_error` event)
   and returns generic `{"error": "internal_error"}` 500 to the
   client (opensrm-9uow.1). `TestStoreErrorOpacity` (3 tests in
   `test_api.py`) validates this. Do not surface SQLite messages
   directly in responses — they leak schema and path info.

6. **Override handler applies privacy at the sidecar boundary.**
   `post_verdict_override` builds the Override with common's
   `build_override` under `OVERRIDE_PRIVACY` (`pre_redacted=True`,
   `exclude_reason=False`) — the override-adapter sidecar is the only
   privacy boundary; core trusts the wire. Do not re-hash here. Do
   not weaken to `pre_redacted=False` "just in case."

7. **`decision_id_mismatch` guard.** On `POST /verdicts/{id}/override` the
   path is the verdict id; the body's `decision_id` must equal that
   verdict's stored `decision_id` when it has one, else the verdict id
   (back-compat). Mismatch returns 400 (ruling 2026-12-08). Lookup by
   decision id alone is opensrm-vmnc, not this route.

8. **Test discipline.** Tests use real `Store(tmp_path)`, not a
   MemoryStore mock — same rule as the rest of the ecosystem
   (see `feedback_shared_db_test`). Assertions on structured-data
   primitives (response JSON fields, status codes, store-returned
   records), not captured response text.

9. **Retention has guards.** `run_retention` defaults:
   verdicts/cases=365d, assessments/change_freezes/suppressions=90d,
   heartbeats=1d. `rekor_anchors` and `changes` (deploy and config
   changes, opensrm-l6qh.2) never pruned. Active change
   freezes always preserved. A verdict is only pruned when old AND no
   kept verdict reaches it. The kept set is a fixpoint: the verdicts
   inside the window and those a case references, closed under chain
   ancestry (lineage, `parent_ids` only) and under relations of a kind in
   common's `RELATION_KINDS_RETAINING_TARGET` (verdict-wire-shape.md
   decision 3 as amended, opensrm-gz58, opensrm-ck42). Pinned by
   `TestRetentionGuards` and `test_relations.py::TestRetentionByKind` /
   `TestRetentionClosure`. A change-feed row goes with the record it names
   (opensrm-inf4). The server runs retention at startup and every
   `NTHLAYER_RETENTION_INTERVAL_SECONDS` (`server._lifespan`). Do not relax these without an explicit spec
   change.

10. **A declared dependency range must admit exactly the versions tested.**
    Not the oldest that imports, not a future major. The floor equals the
    installed sibling and there is always a ceiling — anything wider publishes
    support for versions nothing here has run. Enforced by two guards that
    read deliberately different things:
    `tests/test_dependency_declarations.py` reads `pyproject.toml` and fails
    locally; `tests/smoke/test_resolved_dependencies.py` reads the BUILT
    artifact's metadata and is decisive in the release container, where
    dependencies resolve from PyPI. Do not derive the expected major from the
    declared range — that makes the test agree with a wrong range. Why the
    range can drift unnoticed at all, and what it cost:
    `docs/architecture.md` → "Why the nthlayer-common range needs guarding"
    [opensrm-p3bm].

    CI checks nthlayer-common out at the floor's tag (`ci.yml`,
    `scripts/common_floor_tag.py`), so raise the floor when core needs a
    newer common, not after every common release; the common-main canary
    shows what a raise would meet [opensrm-nzs2.2].

    A commit that only raises the floor (and relocks) is typed `chore(deps):`,
    not `fix:`. `chore` is hidden in `release-please-config.json`, so the bump
    alone cuts no release and ships with this repo's next real change; a
    `fix:` bump cuts a release that changes nothing for anyone [opensrm-nkve].

11. **The change feed is written in the write's own transaction.** Every
    verdict, assessment and case insert, and each case lease, release and
    resolve, appends its `events` row inside the same `write_transaction`
    (`_record_event` in `_insert_verdict`, `_insert_assessment`,
    `_insert_case` and the case lifecycle methods), so `seq` is commit order
    and a cursor never skips a committed row [opensrm-8fn6]. A new write
    path for those kinds goes through those helpers. Do not append a feed row
    outside the write's transaction.

12. **Leases are decided in one transaction on core's clock.**
    `acquire_named_lease` and `release_named_lease` read and write under one
    `BEGIN IMMEDIATE`; expiry is core's clock plus the TTL, as UTC text, and a
    case lease's caller-sent expiry is keyed with `_time_key` before it is
    stored or compared [opensrm-s85o]. Do not compare lease times as sent.
    A component state save that names a lease checks it, and reads the clock,
    inside its own write transaction [opensrm-3fw1]: do not move the check
    out to the handler.

## Where to find detail

- **OpenAPI 3.1 spec for the HTTP API**: `docs/api/openapi.json`
  (checked-in artefact, regenerated by `scripts/regen_openapi.py`)
  + served at `GET /openapi.json` at runtime. Source-of-truth dict
  lives in `nthlayer_core.openapi_spec`; per-path-group fragments
  under `nthlayer_core._openapi/paths_*.py`. Drift caught by
  `tests/test_openapi.py::test_route_parity` (opensrm-tu04.1).
- Source layout, store schema + design decisions, store public API,
  test suite cross-reference: `docs/architecture.md`.
- Operator deploy guide (tutorial / env-var reference / troubleshooting /
  Litestream hardening): `docs/deploying.md` (opensrm-tu04.2), pinned by
  `tests/test_deploying_doc_parity.py` (opensrm-tu04.2.1).
- Build / test / lint / run / CI / release: `AGENTS.md`.
- Container image: `Dockerfile` (packaging only, opensrm-415r), checked
  by `tests/test_dockerfile.py` and end to end by `scripts/docker_smoke.sh`;
  operator notes in `docs/deploying.md` → "How-to: run in a container".
- Override sidecar conventions (privacy boundary, fail-open, batch
  cardinality): `nthlayer-override-adapter/CLAUDE.md`.
- nthlayer-common shared model the core depends on:
  `nthlayer-common/docs/architecture.md`.
- CloudEvents envelope spec: NTHLAYER-TELEMETRY-ENVELOPE-v1 §3.
- README: project-level overview (`README.md`).
- Beads: `cd opensrm && bd ready --json`.
