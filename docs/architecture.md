# nthlayer-core architecture

Source layout, store schema, and the design decisions behind the
single-writer SQLite store. The hard rules in `CLAUDE.md` are
canonical for runtime invariants — this file is the "what lives where"
reference.

## Source layout

```
nthlayer-core/
  src/nthlayer_core/
    __init__.py
    cli.py        # nthlayer-core serve [--host 127.0.0.1] [--port 8000]
                  # [--insecure-no-auth]; exit 2 on AuthConfigError.
    auth.py       # Bearer tokens -> principals and roles (opensrm-xgm4,
                  # D3): tokens file parse, resolve_auth (loopback default,
                  # refuse a reachable bind without tokens), AuthMiddleware
                  # (401/403, principal on the scope, core_write log).
    catalogue.py  # ManifestCatalogue: loads/caches OpenSRM manifests
                  # from dir, mtime-based polling (load, poll, get,
                  # list_all, to_dict_list). _manifest_to_dict()
                  # serialises to JSON-safe dict.
    server.py     # Starlette app: full verdict + assessment + case +
                  # change-freeze + heartbeat + component-state +
                  # manifests + suppressions HTTP API. set_store() /
                  # set_catalogue() injection. _derive_priority().
                  # run_server(host, port, insecure_no_auth) resolves
                  # auth, then uvicorn. GET /whoami; _stamped() sets
                  # recorded_by on stored verdicts, assessments, changes
                  # and change freezes; _principal_name() fills the
                  # recorded_by columns of row-only writes (opensrm-gzbq).
                  # A type "approval" verdict needs the operator role
                  # (403 otherwise, D2 rule 1, opensrm-mleh).
                  # CloudEvents auto-detect (opensrm-saun.1.2): body
                  # with top-level specversion → unwrap envelope
                  # before validation; without → raw dict (back-compat;
                  # v2 will require envelope).
                  # _ENVELOPE_REQUIRED_ATTRS=
                  #   ("specversion","type","source","id")
                  # Error split: 400 envelope_invalid (cannot unwrap)
                  # vs 422 verdict_invalid / assessment_invalid
                  # (inner record fails validation; CLAUDE.md
                  # hard rule 4). Both carry envelope_version
                  # (None=envelope-level, "1.0"=inner record
                  # validated). Helpers: _looks_like_envelope(),
                  # _unwrap_envelope(), _validate_record().
                  # _store_error_response(handler, exc, **context):
                  # logs full exception server-side via structlog
                  # (core_store_error event), returns generic
                  # {"error":"internal_error"} 500 to client (no raw
                  # SQLite strings leak, opensrm-9uow.1).
                  # TestStoreErrorOpacity (3 tests in test_api.py)
                  # validates opacity.
                  # post_verdict_override handler (opensrm-9pz6):
                  # POST /verdicts/{verdict_id}/override records ONE
                  # child override-<id> (reverses + outcome_of,
                  # outcome overridden) via Store.record_override;
                  # Override built by common's build_override with
                  # pre_redacted=True (privacy applied once at the
                  # sidecar boundary); returns 200 {id,
                  # status:"overridden"} / 404 verdict_not_found / 409
                  # conflict / 422 override_not_open or
                  # validation_error / 400
                  # decision_id_mismatch (body vs the stored
                  # decision_id, else the verdict id).
    store.py      # Unified SQLite store: Store class formally
                  # implements VerdictStore ABC (opensrm-jmy.18 B0).
                  # 15-table schema v1.11.0, WAL mode.
  tests/          # Full HTTP API + store + retention test suite
  tests/smoke/    # Walks every module via pkgutil + asserts every
                  # __all__ resolves; asserts CLI on PATH + --help
                  # exits 0
  pyproject.toml  # name="nthlayer-core", version="1.0.0"; script:
                  # nthlayer-core → nthlayer_core.cli:main; deps:
                  # nthlayer-common, starlette, uvicorn, httpx
```

## HTTP API

**What no response could carry** [opensrm-68mwp]. Python's JSON parser takes
three things that core's own responses then fail on: NaN and the infinities
(a number past the float range, `1e999`, reads as one), text that is not valid
Unicode (a lone surrogate), and nesting past the interpreter's recursion limit.
One such record used to fail every list and feed page that held it.

- *At intake* every route refuses a body with one, 422 naming the field:
  `verdict_invalid`, `assessment_invalid`, `case_invalid` or `change_invalid`
  on those four POSTs, `invalid_json` on every other route (on
  `PUT /component-state` with a message only, from the store's own check of the
  state). In a CloudEvents attribute it is 400 `envelope_invalid`. The nesting
  limit is a component state's, 512 levels, the record itself being the first,
  so the Python version does not decide it. `_parse_json_body` makes the check
  unless the route opts out to answer with its own code.
- *Rows an older core stored* are left out of the lists of verdicts and
  assessments, `/ancestors`, `/descendants`, `/referrers` and
  `/monitoring/stuck-action-requests`, one `core_records_unsendable` warning
  (`kind`, `count`, the first ten `ids`) per read. A page is filled from what
  follows them: learn and Bench read a page shorter than `limit` as the last.
  A verdict is judged as reads return it, so one whose outcome in effect cannot
  be sent is left out too, and one whose bad outcome was replaced is not. A new
  outcome or override child copies no such value from its verdict, nor one
  nested past 256 levels, which is too deep to build the child from.
  `GET /events?include=record` keeps the row with `record` null
  (`core_feed_record_unsendable`). By id, core tries, and answers its own 500
  `internal_error` when it cannot.
- *Heartbeats, change freezes and changes* already stored that way still fail
  their list: leaving an active freeze out would read as no freeze, and
  leaving a change out would shift every later page of an offset.

### Verdicts (immutable — no PUT/PATCH)

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/verdicts` | 201 `{id}` \| 200 `{id, duplicate: true}` (same id and content, opensrm-rmf9) \| 400 `envelope_invalid` (malformed CE envelope, envelope_version=null) \| 422 `verdict_invalid` (id/type/created_at missing, null, not a string or blank [opensrm-22dt, opensrm-h45f]; envelope_version=null for raw, "1.0" for unwrapped envelope; also an outcome or reversal child, `fields: [relations]` or `[type]`, opensrm-bjlu; or a field the row cannot take: `service`, `pipeline_latency_ms` or `chain_depth` as an object, an array or an integer beyond 64 bits, or `parent_ids` not a list of ids (null is none), opensrm-jm60b; or a field no response could carry, see above) \| 409 duplicate (same id, different content). `+00:00` timezone offset in `created_after`/`created_before` URL-safe (+ decoded as space handled). |
| `GET` | `/verdicts` | list; query params: `service`, `type`, `created_after`, `created_before`, `limit` (default 100). |
| `GET` | `/verdicts/{verdict_id}` | dict (outcome in effect + `derived`, see below) \| 404 not_found. |
| `GET` | `/verdicts/{verdict_id}/ancestors` | list; query param: `max_hops`. |
| `GET` | `/verdicts/{verdict_id}/descendants` | list. |
| `GET` | `/verdicts/{verdict_id}/referrers` | list of the verdicts naming this one in their `relations`, oldest first; query param: `kinds` (repeated or comma-separated, default every kind). One that names it by two kinds comes once; `parent_ids` is not read; no limit \| 422 `invalid_parameter` (no kind, or an unknown one) [opensrm-62qy]. |
| `POST` | `/verdicts/{verdict_id}/outcome` | 201 `{id}` — creates NEW `outcome_resolution` verdict naming the original by `outcome_of`; original never mutated \| 404 not_found \| 409 duplicate \| 422 `outcome_not_open` (outcome in effect not pending, opensrm-c4f3) \| 422 `invalid_json` (a value nested past 256 levels, a `pipeline_latency_ms` that is not a number or is an integer beyond 64 bits (before opensrm-jm60b a string or boolean was stored), an `id` that is an object, an array or an integer beyond 64 bits, or a value no response could carry, see above). |
| `POST` | `/verdicts/{verdict_id}/override` | 200 `{id, status:"overridden"}` — records ONE child `override-{verdict_id}` naming the original by `reverses` and `outcome_of`; original never mutated (opensrm-9pz6); also 200, writing nothing, for an identical replay \| 400 `decision_id_mismatch` (body `decision_id` is neither the verdict's stored `decision_id` nor, when it has none, the verdict id) \| 404 `verdict_not_found` \| 409 `conflict` (already reversed by a different override, or the child id is taken) \| 422 `override_not_open` (outcome in effect not pending; no `detail`; logged as `override_blocked_by_status`; opensrm-921s, opensrm-j6n1) \| 422 `validation_error` (schema failure, with `detail`) \| 422 `invalid_json` (body not valid JSON or not an object, or a value as under `/outcome`; with `detail`). |

The `outcome_resolution` child is common's `to_dict` of a `Verdict`
[opensrm-5lo1]: `id` (default `out-{original_id}`, also for a null or blank one),
`type="outcome_resolution"`, `created_at` (now UTC), producer
`nthlayer-core`, subject `{type: custom, ref: original_id}`, judgment
`{action: custom, confidence: 0.0, reasoning}`, `outcome = {status:
outcome_status (default "confirmed"), resolution, closed_at: now}`,
`relations = [{kind: outcome_of, id: original_id, target_kind: verdict}]`,
`service` (copied from original), `chain_depth=original.chain_depth+1`
(1 when the original's is no depth, or cannot be raised, opensrm-jm60b),
`pipeline_latency_ms`. It also keeps `parent_ids=[original_id]`, so the
child stays a lineage descendant of the original. Until opensrm-i0jq it
also mirrored the outcome into top-level `outcome_status`, `resolution`
and `reasoning`. No released reader needs it: learn never read those
fields, and bench reads the derived outcome on the original from 1.8.0.
Rows stored with the mirror are read unchanged.

The override child [opensrm-9pz6] is built by the same `_child_of`, so it
has the same shape and `parent_ids`, with: `id = override-{original_id}`;
`created_at` and `outcome.closed_at` = the event's `timestamp` (the
reversal's own time, which C3 ranks on); subject summary `Override of
verdict {id}`; judgment `reasoning` = the event's `reason`; `outcome =
{status: overridden, resolution: <resolution of the outcome in effect>,
override: <common's build_override, pre_redacted=True,
exclude_reason=False>}`; `relations = [{reverses, id}, {outcome_of,
id}]`; `type = outcome_resolution` (common's `VALID_VERDICT_TYPES` has no
reversal type). `Store.record_override` checks and writes in one
`BEGIN IMMEDIATE` transaction, on the derived read: already reversed →
identical `Override` (common's equality) 200 / else 409; outcome in effect
not in common's `OPEN_FOR_OVERRIDE` → 422; else the child is inserted
(a duplicate id → 409). So of two concurrent different overrides one
lands and the other gets 409.

**Derived outcome state on reads** [opensrm-5lo1, verdict-wire-shape.md
decision 2]. Every verdict-dict read (`get_verdict`, `query_verdicts`,
`ancestors_of`, `descendants_of`, `referrers_of`, so `GET /verdicts`,
`/verdicts/{id}`, `/ancestors`, `/descendants`, `/referrers`) overlays, per verdict:

- `outcome`: when the verdict has outcome children, the outcome of the one
  in effect: latest timestamp (`created_at`, as an aware datetime, naive
  read as UTC; one that does not parse ranks lowest), equal timestamps
  to the larger `verdicts` rowid, i.e. received last (A1 §4.6 C3).
  Outcome children are verdicts naming it by `outcome_of` plus legacy
  direct (`lineage` hop 1) children of type `outcome_resolution` that
  carry no `outcome_of` relation (other relation kinds do not matter).
  A legacy child's outcome is `{status: outcome_status, resolution}`. With no children the stored outcome
  stands, including one a pre-9pz6 `/override` set in place.
- `derived = {reversed, outcome_in_effect_id}`: `reversed` is true when
  any `reverses` relation names the verdict (C2, counted once), so after
  `/override`; and for a legacy row a pre-9pz6 `/override` mutated in place
  (stored `outcome.status` `overridden`, the row itself naming nothing by
  `outcome_of` or `reverses`), with no migration [opensrm-9pz6].

List reads derive the whole page in a few batched queries. The stored row
is never changed. `Store.get` reads the stored verdict, not the derived
one: it is the VerdictStore round-trip of what was written.

### Assessments

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/assessments` | 201 `{id}` \| 200 `{id, duplicate: true}` (same id and content) \| 422 assessment_invalid (required: id, service, kind, created_at, each a non-blank string; null or blank counts as missing [opensrm-22dt, opensrm-h45f]; or a field no response could carry, see above) \| 409 duplicate (different content). |
| `GET` | `/assessments` | list; query params: `service`, `kind`, `limit` (default 100). |
| `GET` | `/assessments/{assessment_id}` | the stored assessment \| 404 `not_found` [opensrm-ppv4y]. |

### Deploy and config changes [opensrm-l6qh.2]

Not OpenSRM §10 manifest change events. Validated by nthlayer-common's
`parse_change`; core sets `received_at` and ignores a sender's.

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/changes` | Envelope or raw. 201 `{id}` new \| 200 `{id, duplicate: true}` same id, identical content (received_at aside) \| 409 `change_conflict` `{id}` \| 422 `change_invalid` `{field, message}` (including a field no response could carry, see above) \| 422 `invalid_json` \| 400 `envelope_invalid`. |
| `GET` | `/changes` | `{changes, truncated, next_offset}`. Required: `service` (repeatable), `occurred_after`, `occurred_before` (ISO 8601 with timezone, inclusive); optional `environment`, `limit` (default 100, at least 1, capped at 1000; `truncated` is against the capped limit), `offset`. Newest first, ties by id; a change stored mid-paging can repeat a row on the next page (never skip one), so dedupe by `id`. Each change's `service` is returned as posted (possibly a ref form): normalize before comparing. Empty `environment` is refused. 422 `change_query_invalid` `{param, message}`; 422 `invalid_parameter` for a bad `limit`/`offset`. |

### Change feed [opensrm-8fn6]

One row per verdict, assessment and case insert, and per case lease,
release and resolve, appended in the write's own transaction and numbered by
`seq` in commit order (decision `workers-event-triggered-reconcilers.md`
item 1). A row is a reference; consumers read the record through its
route, or ask for it with `include=record`.

| Method | Path | Response |
|--------|------|----------|
| `GET` | `/events` | `{events: [{seq, kind, id, op, at}], next, last_seq}`. Optional `after` (default 0: rows with a greater seq), `kinds` (`verdict`, `assessment`, `case`; repeated or comma-separated), `include=record` (each row gains `record`, what the record's own route returns now, or null when it is gone, holds what JSON cannot carry (or nests more than 512 levels) or is of a kind this core does not know; an older core ignores the parameter, so its rows have no `record` key) [opensrm-ppv4y], `limit` (default 100, at least 1, capped at 1000), `wait` (seconds, default 0, capped at 30): with no rows, long-polls until a commit adds one (woken by the store's listener, re-reading every second regardless). `next` = the last row's seq, else `after`; `last_seq` = the newest seq of any kind (0 when empty): an `after` above it is a cursor ahead of the feed (a restored store), answered at once without waiting [opensrm-s11x]. 422 `invalid_parameter` `{param, message}`. |

### Named leases [opensrm-s85o]

One holder per name, expiring unless renewed, so any number of workers
processes may run and one holds each module's lease (decision item 3).
Expiry is core's clock plus the TTL, never a caller's timestamp.

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/leases/{name}` | Body `{holder, ttl_seconds}` (1-3600). 200 `{name, holder, acquired_at, renewed_at, expires_at, status}`, `status` `granted` (no one held it, or it expired) or `renewed` (the same holder; `acquired_at` kept) \| 409 `lease_held` `{name, holder, expires_at}` \| 422 `missing_fields` / `invalid_parameter` / `invalid_json`. On every lease route `name` is at most 256 characters (422 `invalid_parameter`, `param` `name`) [opensrm-s11x] and has no `/`: `%2F` is decoded before routing, so such a request gets the router's plain 404 [opensrm-lvbw]. |
| `DELETE` | `/leases/{name}?holder=` | 200 `{released, name}` \| 409 `lease_held` (another holder) \| 404 `not_found` (no one holds it) \| 422 `missing_fields` (no holder) or `invalid_parameter` (holder or name over 256 characters). |
| `GET` | `/leases/{name}` | the lease without `status` \| 404 `not_found` once expired or released \| 422 `invalid_parameter` (name over 256 characters). |

### Cases

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/cases` | 201 `{id, priority}` \| 200 `{id, priority, duplicate: true}` (same creation fields, whatever the state since) \| 422 missing_fields (required: id, kind, created_at, underlying_verdict, each a non-blank string; null or blank counts as missing [opensrm-22dt, opensrm-h45f]) or case_invalid (priority, service, briefing or blast_radius sent and not a string, or has_active_incident sent and not a boolean [opensrm-eq8w, opensrm-h45f]; or a field no response could carry, see above) \| 409 duplicate (different creation fields). Priority explicit or derived from blast_radius + has_active_incident (a null priority is derived). |
| `GET` | `/cases` | list; query params: `state` (as the cases read: one whose lease expired is pending, not leased [opensrm-r544r]; `open` is every case not resolved, in one read, since a case that changes state between a read of `pending` and one of `leased` can be in neither; a full page may not be all of them, and a core before 5.8.0 answers `open` with an empty list, which is not "no open case": read `pending` and `leased` as well [opensrm-m1kgg]), `priority`, `service`, `limit` (default 100). |
| `GET` | `/cases/{case_id}` | dict \| 404 not_found; expired leases show state=pending. |
| `PUT` | `/cases/{case_id}/lease` | 200 `{leased, holder}` \| 409 lease_conflict \| 422 expires_at in past or missing \| 404 not_found. `expires_at` is stored and compared as UTC text from 1.10.0 (before, an offset west of UTC read as expired and the case was granted twice) [opensrm-s85o]. |
| `DELETE` | `/cases/{case_id}/lease` | 200 `{released}` \| 404 not_found. |
| `PUT` | `/cases/{case_id}/resolve` | 200 `{resolved, resolution_id}` \| 409 already_resolved \| 422 missing resolution_id \| 404 not_found. |

Priority derivation (`_derive_priority(blast_radius,
has_active_incident)`):

- `("production", True)` → P0
- `("production", False)` → P1
- `("staging", True)` → P1
- `("staging", False)` → P2
- dev / ephemeral / None → P3 (default)

Uses a lookup dict, not regex.

### Change Freezes

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/change-freezes` | 201 `{name}` \| 422 missing_fields or inverted range (active_until must be after active_from) \| 409 duplicate. |
| `GET` | `/change-freezes` | list of active freezes (active_from ≤ now ≤ active_until, not lifted). |
| `PUT` | `/change-freezes/{freeze_name}/lift` | 200 `{lifted, name}` \| 422 missing lifted_by \| 404 not_found or already lifted. |

### Heartbeats

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/heartbeats` | 200 `{ok: true}` \| 422 missing_fields (required: component, instance_id; optional: state dict). Upserts by (component, instance_id). |
| `GET` | `/heartbeats` | list with computed `health` ("healthy"/"degraded") and `age_seconds`; query param: `threshold` (int seconds, default 30). |

### Component State

| Method | Path | Response |
|--------|------|----------|
| `PUT` | `/component-state/{component}` | 200 `{ok: true, component}` — save a component's processing state; workers call after each cycle for crash recovery. The whole JSON object is stored, whatever its keys, replacing the previous one. 422 `invalid_json` for a body that is not an object, nests objects and arrays more than 512 levels, holds NaN/Infinity, or holds text that is not valid Unicode (a lone surrogate); 422 `reserved_key` for a top-level `component` key (GET adds it). A refused PUT leaves the stored state as it was. Each stored PUT logs `component_state_stored` with `component` and `bytes`; there is no size cap. A save may name the lease it is made under, `?lease=&holder=`: 409 `lease_not_held` (`detail` `{name, holder, expires_at}` of the lease as it stands, the last two null when no one holds it), writing nothing, unless that holder has it as the state is written; one parameter without the other is 422 `missing_fields`, either over 256 characters 422 `invalid_parameter`. A save that names no lease is not checked [opensrm-3fw1]. |
| `GET` | `/component-state/{component}` | 200 the stored object plus `component` \| 404 not_found — workers restore on startup to resume from last checkpoint. A row written by 4.0.x or earlier and not since reads as `{component, last_cursor, hysteresis_state, dedup_cache}`. |

### Suppressions

| Method | Path | Response |
|--------|------|----------|
| `POST` | `/suppressions` | 201 `{id}` \| 422 missing_fields (required: component, reason, suppressed_verdict_id; optional: related_verdict_id, suppressed_at). |
| `GET` | `/suppressions` | list; query params: `component`, `created_after`, `created_before`, `limit` (default 100). |

### Manifests (read from `ManifestCatalogue`)

| Method | Path | Response |
|--------|------|----------|
| `GET` | `/manifests` | list of all loaded manifests as dicts (name, team, tier, type, namespace, source_format, slos, judgment_thresholds, dependencies, contracts, and `ownership` `{runbook, documentation}` when the manifest names either). Each SLO carries `indicator_query` and a ratio SLO's `good_query` / `total_query` / `bad_query` when the parser set them [opensrm-tko8.3, opensrm-hyfe], and its latency bound, `threshold_ms`, when it declares one: with `slo_type` `latency`, `target` is the percentage of requests to finish within it [opensrm-m88zk]. Each dependency is `{name, type, critical}`, plus `slo` `{availability, latency_p99}` holding only the guarantees the manifest sets (v2 `expected_availability` / `expected_latency_p99`). A v2 dependency with no `type` key takes its kind from the entity ref: `resource` for a `resource:` ref, else `api` [opensrm-lvgx]. Availability is served only as a 0-1 ratio: a legacy-format percentage is divided by 100 [opensrm-2rdw]; a value of another type, an srm/v1 percentage, or anything outside 0-1 (an int too large for a float included) is left out and logged [opensrm-sxur, opensrm-sgyg]. |
| `GET` | `/manifests/{service_name}` | single manifest dict \| 404 not_found. |
| `POST` | `/manifests/-/reload` | 200 `{changed: [...], total: N}` — triggers `catalogue.poll()`, returns changed service names and new total count. |

### Monitoring

| Method | Path | Response |
|--------|------|----------|
| `GET` | `/monitoring/stuck-action-requests` | `{count, stuck: [...]}` — action_request verdicts older than threshold with no corresponding case; query param: `threshold` (int seconds, default 60). |

### Other

- `GET /health` → `{"status": "ok"}` — liveness check.
- `GET /ready` → 200 `{status: "ready", checks: {store: "ok", catalogue: {manifests, directory}}}` \| 503 `{status: "not_ready", checks: {store: "failed"}}` — readiness: the store answers a read. The catalogue is reported, never failed (an unset manifests directory is valid). Open, like `/health` [opensrm-inf4].
- `GET /verdicts/-/noncanonical` → 200 `{core_version, producers: [{producer, core_version, count, first_seen, last_seen, last_reason, last_verdict_id}]}` — the non-canonical count; producer is the envelope `source`, else the body's `producer.system`, else `unknown`. Each counted POST also logs `verdict_noncanonical` [opensrm-5gpu].
- Retention runs from the server lifespan: at startup, then every `NTHLAYER_RETENTION_INTERVAL_SECONDS` (default 86400, `0` off), in a thread; `core_retention_run` / `core_retention_failed` [opensrm-inf4].

## Store (SQLite, v1.11.0 schema)

Unified SQLite store, **owned exclusively by the core process**.
Workers and bench access via the HTTP API — never directly.

### Tables (14)

| Table | Purpose |
|-------|---------|
| `verdicts` | Immutable verdict records with lineage. |
| `assessments` | Component outputs that are not decisions. |
| `cases` | Bench domain model with lease management. |
| `change_freezes` | RBAC §7 change freeze documents. |
| `heartbeats` | Component liveness (upsert per instance). |
| `component_state` | Persistent state across restarts: `state` holds the whole body a component PUT, as JSON. `last_cursor`, `hysteresis_state` and `dedup_cache` are the pre-1.5.1 columns, read for rows not written since and never written now. |
| `suppressions` | Suppression audit trail (POST/GET API live; not deferred). |
| `rekor_anchors` | Forward-compat for v2 Rekor anchoring (empty in v1.5). |
| `lineage` | Pre-computed transitive closure of `parent_ids`, the verdict-to-verdict chain only. |
| `relations` | One row per entry of a verdict's typed `relations` (`source_id`, `kind`, `target_id`, `target_kind`), indexed by target and kind; not joined to `verdicts`, so assessment targets are kept. Added in 1.6.0, which backfills it from stored verdicts (entries common's `Relation` refuses are skipped and logged as `core_relations_backfill_skipped`) [opensrm-gz58]. |
| `changes` | Deploy and config changes (`id`, `service`, `environment`, `change_type`, `occurred_at`, `received_at`, `content`), indexed by `(service, occurred_at)`. `service` is the bare name (`normalize_service_ref`) and `occurred_at` fixed-width UTC text, so ref forms match and text order is instant order. Never pruned (spec: no retention in v1). Added in 1.7.0 by `_migrate` [opensrm-l6qh.2]. |
| `events` | The change feed (`seq` INTEGER PRIMARY KEY AUTOINCREMENT, `kind`, `record_id`, `op`, `at`), indexed by `(kind, seq)`. One row per verdict, assessment and case insert (`created`) and case lease, release or resolve (`updated`), in the write's transaction; `at` is the commit time as UTC text. AUTOINCREMENT, so a seq is never reused. Added in 1.10.0, which backfills one `created` row per stored record in `created_at` order (ties: verdicts, assessments, cases, then rowid); lifecycle changes before it are not replayed. A store an older release last opened (rolled back, then re-upgraded) gets a `created` row for each record that has none, appended after the feed's rows [opensrm-s11x]. `run_retention` deletes a row whose record it pruned, in the same transaction, whether or not a cursor has passed it: core keeps no consumer cursors, and the record already reads 404. A cursor past a deleted row reads on, since seq is never reused [opensrm-8fn6, opensrm-inf4]. |
| `noncanonical_verdicts` | Count of accepted `POST /verdicts` bodies that common's `from_dict` refuses, keyed `(producer, core_version)`, with `count`, `first_seen`, `last_seen` (UTC text), `last_reason`, `last_verdict_id`. Written in `put_verdict_once`'s transaction, a 200 repeat included and a 409 not; never pruned. Added in 1.11.0. Feeds the enforcement decision in verdict-wire-shape.md decision 1 [opensrm-5gpu]. |
| `leases` | Named leases (`name` PK, `holder`, `acquired_at`, `renewed_at`, `expires_at`, `recorded_by`), times as UTC text from core's clock; an expired row is no one's and is replaced by the next grant. Added in 1.10.0 [opensrm-s85o]. |
| `schema_meta` | Schema version tracking. |

**Who wrote a row with no body** [opensrm-gzbq, schema 1.8.0]. Verdicts,
assessments, changes and change freezes carry core's `recorded_by` inside
`content`. The rows with no content body carry it in nullable columns, added
by `_migrate` with nothing to backfill (NULL: written before 1.8.0, or by a
`Store` caller that named no principal): `cases.recorded_by` (create),
`cases.lease_recorded_by` (who took the current lease, cleared with
`lease_holder` on release and resolve, and served as null once the lease has
expired), `cases.resolution_recorded_by`,
`change_freezes.lifted_recorded_by` (beside the body's `lifted_by`),
`heartbeats.recorded_by`, `suppressions.recorded_by` and
`component_state.recorded_by`. The last is a column and never part of the
`state` body, which goes back to the component as it sent it. Case, heartbeat
and suppression reads serve the columns; component state and lifted freezes
are stored only. Who released a lease is logged (`core_write`), not stored.

**Time columns hold UTC text** [opensrm-urxy, schema 1.9.0].
`verdicts.created_at`, `assessments.created_at`, `cases.created_at` and
`suppressions.suppressed_at` hold `utc_key`'s fixed-width UTC spelling
(`2026-12-21T10:00:00.000000+00:00`), as `changes.occurred_at` always has, so
SQLite's text order is time order for every range filter, `ORDER BY` and
retention cutoff. Before 1.9.0 they held the producer's spelling, and
`05:00:00-05:00` (10:00 UTC) sorted, filtered and was retained as 05:00. A
time with no zone is read as UTC; one that does not parse is stored as sent,
never refused. `_migrate` re-keys the columns once, opening a store recorded
as older than 1.9.0. The verdict and assessment `content` keeps the
producer's spelling. Case and suppression reads serve the columns, so their
`created_at` and `suppressed_at` now come back in the UTC form (the same
instant).

**A case lease's expiry is UTC text** [opensrm-s85o, schema 1.10.0].
`acquire_lease` keys `cases.lease_expires_at` with `_time_key` and compares
it with core's clock keyed the same way, and `_migrate` re-keys expiries
stored before 1.10.0. Before, the column held the caller's spelling and was
compared as text, so an expiry an hour ahead spelled at `-05:00` sorted
before now and the case was granted to a second holder.

**Opening a database not yet in WAL mode** [opensrm-gbuc]. The WAL switch
needs an exclusive lock, and several stores racing for it can get
"database is locked" at once, without the busy handler (SQLite avoids a
wait that could deadlock). `_switch_to_wal` retries for up to 5 seconds. A
deployed core's database is already WAL, so this is a new or restored
database's first open.

### Design decisions

- WAL mode + `PRAGMA synchronous=NORMAL` + `busy_timeout=5000` —
  concurrent reads without blocking writes.
- Thread-local connection pool — one connection per thread, safe for
  multi-threaded server.
- `BEGIN IMMEDIATE` for all writes — prevents write conflicts under
  concurrent load.
- Transitive lineage closure computed at write time via `INSERT OR
  IGNORE` — fast ancestor/descendant queries.
- Expired leases revert to pending in the presentation layer
  (`_apply_effective_state`, and the same rule in `query_cases`'s `state`
  filter) — no DB write, avoids a background sweep process.
- Retention: a verdict is only pruned when old AND no kept verdict
  reaches it. The kept set (`_mark_kept_verdicts`, a fixpoint over a
  temp table) starts with the verdicts inside the window and those a case
  references, and takes in every chain ancestor of a kept verdict and
  every verdict a kept verdict names by a retaining relation kind
  (`outcome_of`, `reverses`, `annotates`, `cause`; not `evidence` or
  `trigger`) [opensrm-gz58, opensrm-ck42]. So no kept verdict names a
  pruned one by a retaining kind or by `parent_ids` (an `evidence` or
  `trigger` target can still go). A fixpoint loop rather than a recursive CTE, whose two
  recursive terms would need SQLite 3.34. The kept set is indexed by
  depth so each pass reads only the last pass's ids. After it commits,
  each run logs `core_retention_verdicts_kept` so an operator can see why
  old verdicts survived [opensrm-lc9h]: `kept_past_window` (stored
  verdicts past the window that the closure kept), `depth` (the furthest
  pass that reached one of them; 0 when the window or a case keeps them
  directly), `deleted` and the verdict `cutoff`. A lineage row goes with
  its descendant verdict; a row whose ancestor is no verdict (an assessment
  id, e.g. the correlation_snapshot an incident chain descends from) stays
  while its descendant is kept, even after the assessment's own window
  [opensrm-zg48]. `rekor_anchors` never pruned;
  active change freezes always preserved.

### Public API (`Store`)

VerdictStore ABC methods (opensrm-jmy.18 B0 — for nthlayer-common callers
that take a VerdictStore):

- `put(verdict: Verdict) -> None` — serialises via `to_dict()` and
  writes; also populates lineage index.
- `get(id: str) -> Verdict | None` — deserialises the STORED verdict via
  `from_dict()` (no derived overlay: what was written under the id);
  returns None if not found.
- `update_outcome(...)` raises `NotImplementedError` [opensrm-9pz6]: no
  verdict is changed in place; the ABC declares it abstract, so it exists.
- `query(filter: VerdictFilter) -> list[Verdict]` — maps
  `subject_service`→service, `subject_type`→verdict_type,
  `from_time`/`to_time`→created_after/created_before, `limit` to SQL;
  post-filters `producer_system`, `subject_agent`, `status`, `tags` in
  Python (not expressible as Store SQL predicates against the
  content-blob schema).
- `by_lineage(id, direction) -> list[Verdict]` — direction: `"up"`
  (ancestors), `"down"` (descendants), `"both"`; raises `ValueError`
  on unknown direction.
- `accuracy()` / `expire()` raise `NotImplementedError` — schema
  unification tracked in opensrm-jmy.20. Common's `resolve()` calls
  `update_outcome`, so it raises too.

Core-specific methods (not on the VerdictStore ABC):

- `put_verdict(verdict)` → `str` — writes verdict + populates the lineage
  index (from `parent_ids`) and the relations index (from `relations`).
  Raises `ValueError`, writing nothing, when `relations` is not absent,
  null, or a list of entries common's `Relation` accepts; `POST /verdicts`
  returns that as 422 `verdict_invalid` with `fields: ["relations"]`.
- `get_verdict(id)` → `dict | None` — with the derived outcome state
  (above); `query_verdicts`, `ancestors_of`, `descendants_of` and
  `referrers_of` derive too.
- `query_verdicts(*, service, verdict_type, created_after,
  created_before, limit=100, order="desc")` → `list[dict]` — ordered by
  `created_at` then `id`, newest first unless `order="asc"`; any other
  `order` raises `ValueError` [opensrm-6imd]. `GET /verdicts` takes the
  same `order` (422 `invalid_parameter` otherwise) and echoes the order
  applied in `X-Verdict-Order` on every 200, so common's client can tell
  a core that ignored the parameter.
- `ancestors_of(verdict_id, max_hops=None)` → `list[dict]` — ordered
  by hop distance.
- `descendants_of(verdict_id)` → `list[dict]`. Any ancestor id works,
  an assessment's included: lineage has no foreign key, and workers'
  `fetch_incident_chain` reads an incident's chain as the descendants of
  its correlation_snapshot assessment id (pinned by
  `test_descendants_of_an_assessment_id_returns_the_chain_that_names_it`,
  opensrm-brms).
- `relations_to(target_id, kinds=None)` → `list[dict]` — relation rows
  (`source_id`, `kind`, `target_id`, `target_kind`) naming the target,
  optionally only of `kinds`; ordered by `source_id`, `kind`. These
  are index rows, for a verdict or an assessment, whether or not core
  stores it; `referrers_of` returns the verdicts themselves.
- `referrers_of(verdict_id, kinds=None)` → `list[dict]` — the verdicts
  holding such a relation to the verdict, by `created_at` then `id`
  [opensrm-62qy].
- `record_override(verdict_id, override, build_child)` → one of
  `OVERRIDE_RECORDED` / `OVERRIDE_REPLAYED` / `OVERRIDE_CONFLICT` /
  `OVERRIDE_NOT_OPEN` / `OVERRIDE_NOT_FOUND` [opensrm-9pz6] — the check
  and the insert of `/override`, in one `BEGIN IMMEDIATE` transaction
  (see the override child above). `build_child` gets the derived read.
- `events_after(after, kinds=, limit=)` → the feed rows `{seq, kind, id, op,
  at}` with seq > `after`, oldest first; `feed_records(rows)` → the record each
  names as its by-id read returns it now, or None; `last_seq()` → the newest seq, 0 when
  empty; `add_event_listener(fn)` → `fn()` runs on the committing thread after
  each commit that moved the feed (a listener that raises is logged as
  `core_event_listener_failed`, the write stands). `write_transaction` reads
  the feed's seq after the caller's statements, never before them
  [opensrm-8fn6].
- `acquire_named_lease(name, holder, ttl_seconds, recorded_by=)` →
  (`LEASE_GRANTED` | `LEASE_RENEWED` | `LEASE_HELD`, row);
  `release_named_lease(name, holder)` → (`LEASE_RELEASED` | `LEASE_HELD` |
  `LEASE_NOT_FOUND`, row or None); `get_named_lease(name)` → row or None once
  expired. Each in one write transaction [opensrm-s85o].
- `put_verdict_once(verdict, *, noncanonical=None)` (with `noncanonical`, the
  POST is counted in the same transaction, opensrm-5gpu), `put_assessment_once(assessment)`,
  `put_case_once(case, recorded_by=)` → `PUT_CREATED` / `PUT_DUPLICATE`,
  raising `RecordConflict(kind, record_id)` for the same id with different
  content [opensrm-rmf9]: the read and the insert in one write transaction,
  as `put_change`. Verdicts and assessments compare their content without
  `recorded_by`, exactly as sent (a `created_at` spelled at another offset
  is different content); a case compares `_CASE_CREATION_FIELDS` as stored,
  its `created_at` as an instant. A conflict logs `record_conflict`. The
  routes call these; `put_verdict` and the rest stay the plain inserts.
- `record_outcome(verdict_id, child_id, build_child)` → one of
  `OUTCOME_RECORDED` / `OUTCOME_DUPLICATE` / `OUTCOME_NOT_OPEN` /
  `OUTCOME_NOT_FOUND` [opensrm-c4f3] — the check and the insert of
  `/outcome`, in one `BEGIN IMMEDIATE` transaction: a taken `child_id` is
  duplicate before the outcome in effect is checked, and only `pending`
  (`OPEN_FOR_OUTCOME`) is open. `build_child` gets the derived read.
- `put_assessment` / `get_assessment` / `query_assessments`.
- `put_change(change)` → `PUT_CREATED` / `PUT_DUPLICATE`, raises
  `ChangeConflict`, a `RecordConflict` of kind `change` (opensrm-eq8w; check
  and insert in one `BEGIN IMMEDIATE`); `query_changes(*, services,
  occurred_after, occurred_before, environment, limit, offset)` →
  `(rows, truncated)`, raises `ValueError` on a bound without a timezone or
  empty `services` [opensrm-l6qh.2].
- `put_case(case)` → `str`; `get_case(id)` → `dict | None`;
  `query_cases(*, state, priority, service, limit=100)` →
  `list[dict]`; `state` is the effective one, so a case whose lease
  expired is pending [opensrm-r544r]; `open` is all but resolved
  [opensrm-m1kgg].
- `acquire_lease(case_id, holder, expires_at)` → `bool` — atomic;
  acquirable if pending or lease expired.
- `release_lease(case_id)` → `bool`; `resolve_case(case_id,
  resolution_id)` → `bool`.
- `put_change_freeze` / `lift_change_freeze` / `get_active_freezes`.
- `put_heartbeat(component, instance_id, state=None)` — upsert by
  (component, instance_id);
  `get_heartbeats()` → raw rows;
  `get_heartbeats_with_health(degraded_threshold_seconds=30)` → rows
  with computed `health` and `age_seconds`.
- `get_stuck_action_requests(threshold_seconds=60)` → `list[dict]` —
  action_request verdicts older than cutoff with no case referencing
  them via `underlying_verdict`.
- `put_component_state(component, state, lease=None)` → `int` (stored bytes) /
  `get_component_state(component)` → `dict | None`. The whole object
  round-trips exactly; the read adds `component`. Through 4.0.x only
  `last_cursor`, `hysteresis_state` and `dedup_cache` were kept and every
  other key was dropped with a 200, so no worker module restored state
  [opensrm-youu]. `InvalidComponentState` (`code`: `not_an_object`,
  `reserved_key`, `not_json`) for a state that could not be returned as
  sent; nothing is written. `lease=(name, holder)` raises `LeaseNotHeld`
  (`current`: the lease's row, or None when no one holds it) unless that
  holder has the lease, read with the clock inside the write transaction
  [opensrm-3fw1]. A holder names a process, not one term of the lease: a
  process that loses the lease and takes it again can still finish a save
  it began in its first term. A state may nest at most
  `MAX_COMPONENT_STATE_DEPTH` (512) levels of objects and arrays. The check
  walks with a list, so the interpreter's recursion limit, which differs
  between Python versions, never decides what is accepted: before the limit
  existed, 3.11 refused bodies that 3.12 stored, and stored one just under
  its limit that every GET then failed to return. A structure that contains
  itself (only a Python caller can build one) exceeds the limit too.
  The endpoint logs `component_state_stored` (`component`, `bytes`) at
  info for every stored PUT. Workers PUT once per module per cycle, so
  expect it at that rate: it is there to choose a size cap from
  (opensrm-youu); lower the level or sample it once a cap exists. A save
  refused for its lease logs `component_state_lease_not_held` (`component`,
  `lease`, `holder` as the save named it, `held_by` or null) at warning
  [opensrm-3fw1].
- `_migrate()` runs in `_init_schema` after the `CREATE TABLE IF NOT
  EXISTS` script, which does not alter a table that exists. It adds
  `component_state.state` to a database created by 4.0.x, inside a write
  transaction so two processes opening one file do not both add it. This
  is core's first in-place migration; add later ones there, and test each
  against a database written by the release before it
  (`tests/fixtures/make_released_db.py`).
  **Rolling back to 4.0.x** over a migrated database loses the stored
  state without an error: 4.0.x reads a row written since as its three
  columns, all null, beside the raw `state` string, and its next PUT for
  that component replaces the row and clears `state`. The workers then
  restore nothing, as they did before the fix. Nothing is corrupted, and
  upgrading again resumes from whatever is stored then.
- `put_suppression(component, reason, suppressed_verdict_id, *,
  related_verdict_id=None, suppressed_at=None)` → `int` (row id);
  `query_suppressions(*, component=None, created_after=None,
  created_before=None, limit=100)` → `list[dict]`.
- `run_retention(retention=None)` → `dict[str, int]` — prune expired
  rows per policy. Defaults: verdicts/cases=365d,
  assessments/change_freezes/suppressions=90d, heartbeats=1d; raises
  `ValueError` if any window < 1. The result also has `events`: change-feed
  rows deleted with the records they name [opensrm-inf4].
- `ping()` — raises unless the store answers a read (`GET /ready`,
  opensrm-inf4).
- `noncanonical_counts()` → `list[dict]` — the `noncanonical_verdicts` rows,
  most recently seen first [opensrm-5gpu].
- `table_exists(name)` → `bool`.
- `close()` — releases thread-local connection.

## Test suite

- `test_common_floor_tag.py` (opensrm-nzs2.2) — `scripts/common_floor_tag.py`
  against `packaging`'s own parse of the real `pyproject.toml` and of PEP 508
  shapes (extras, markers, clause order), its refusals (no floor, two, `>`,
  `==`, `~=`, a pre-release, and any range `packaging` says excludes its own
  floor), and the workflows: both `ci.yml` jobs check
  common out at the floor step's tag, and the canary, daily or by hand, is
  CI's test job with common at `main`, deselecting only the floor-equality
  guard [opensrm-eni5].
- `test_propose_lock.py` (opensrm-fmyz4) — `scripts/propose_lock.py` against
  local git remotes and a stand-in `gh`: what it proposes, when it does
  nothing, and when it refuses. Also the `lock-refresh.yml` steps, and that
  the lint rules are named.
- `test_workflow_actions.py` (opensrm-sut3q) — every action from outside
  GitHub is pinned to a commit with its version beside it, nothing merges a
  pull request by itself, and the jobs that can write or read a secret, with
  their steps, are a known list and use no uv cache.
- `test_dependency_declarations.py` (opensrm-p3bm) — reads
  `pyproject.toml`. Discovers ecosystem siblings by name rather than from a
  hand-kept list, and asserts: no duplicate declarations, the range admits
  the installed sibling, the FLOOR equals it (the check that refutes
  `>=1.5.0,<3.0.0`, which passes every other check while restoring the
  original bug), an upper bound exists, and `BOUNDING_OPERATORS` matches
  packaging's real behaviour across 12 specifiers.
- `tests/smoke/test_resolved_dependencies.py` (opensrm-p3bm) — reads the
  BUILT artifact's metadata rather than pyproject, so it is decisive in the
  release container where dependencies resolve from PyPI. Asserts the
  resolved MAJOR against an independently stated expectation; deriving that
  from the declared range would make it agree with a wrong range.
- `test_health.py` — async ASGI test: GET /health returns 200
  `{"status": "ok"}`.
- `test_api.py` — full HTTP API: TestHealth, TestPostVerdict,
  TestGetVerdicts (incl. time_range_filter_with_timezone_offset),
  TestLineage, TestOutcomeResolution, TestAssessments.
- `test_api_cases.py` — TestPriorityDerivation, TestPostCase,
  TestGetCases, TestCaseLease, TestCaseResolve, TestChangeFreezes.
- `test_api_heartbeats.py` — TestPostHeartbeat, TestGetHeartbeats,
  TestStuckActionRequests.
- `test_api_component_state.py` — TestPutComponentState (save,
  overwrite, invalid_body), TestGetComponentState (get_existing,
  get_nonexistent, empty_dict_roundtrip, roundtrip_preserves_state).
- `test_component_state_contract.py` (opensrm-youu) — the generic
  contract, not any worker's key names: TestRoundTrip (an arbitrary nested
  object comes back from GET as sent plus `component`, through the API and
  the store), TestRefused (non-object, non-JSON, a top-level `component`
  key, NaN/Infinity, invalid Unicode, over-deep nesting, non-string keys:
  422 or `InvalidComponentState`, and the state stored before stays),
  TestStoredSizeIsLogged. The per-module round trip is the front door's
  seam test (opensrm-gjf0).
- `test_component_state_lease.py` (opensrm-3fw1) — a save naming a lease is
  stored while its holder has it and 409 in every other state the lease can
  be in, the stored row untouched; half a claim is 422; the lease and the
  clock are read after the write lock is taken.
- `test_component_state_migration.py` (opensrm-youu) — opens a copy of
  `tests/fixtures/released-4.0.12.sqlite3`, a database written by the
  published 4.0.12 wheel (`tests/fixtures/make_released_db.py`): the
  column is added, old rows read as they did, other tables are untouched,
  re-opening and several stores opening at once are safe.
- `test_change_feed_store.py` (opensrm-8fn6) — each write path (inserts,
  idempotent puts, outcome and override children, case lease, release and
  resolve) appends exactly one feed row; a refused, duplicate or rolled-back
  write appends none; `after`/`kinds`/`limit`; a seq is never reused; a
  pre-1.10.0 store is backfilled in created_at order, once, and a store
  rolled back to 5.0.0 and written there gets its missing rows
  (`fixtures/rolled-back-5.0.0.sqlite3` and `rolled-back-5.2.0.sqlite3`, the
  last release before the feed, schema 1.9.0; opensrm-s11x); listeners hear
  each commit that moved the feed and nothing else.
- `test_api_events.py` (opensrm-8fn6) — GET /events: the cursor and `next`,
  `kinds` repeated or comma-separated, paging by `next`, each malformed
  parameter's 422, and the long-poll: at once with rows, woken by a write
  well before its deadline, not answered by a write of a filtered-out kind,
  empty at its deadline, a write by another Store seen by polling, `wait`
  clamped. `include=record` (opensrm-ppv4y): each record as its own route
  returns it, null for one that is gone or that JSON cannot carry.
- `test_unsendable_records.py` (opensrm-68mwp, opensrm-3avki,
  opensrm-hcmaa) — NaN, Infinity, 1e999, a lone surrogate and nesting past
  512 levels are 422 on every route that stores a body; rows an older core
  stored are left out of each list, the page filled past them, null in the
  feed, and core's own 500 by id. The fixtures are checked against Starlette's
  encoder, not core's check.
- `test_last_seq_errors.py` (opensrm-ja4ai) — a database error while reading
  the feed's newest seq is a 500, never `last_seq` 0, and undoes a write.
- `test_named_leases.py` (opensrm-s85o) — grant, renew (acquired_at kept,
  expiry extended), held by another (nothing changes), expired then granted
  afresh, expiry on core's clock, release by holder only, two holders racing
  (one wins, 30 rounds), the routes' 200/409/404/422 bodies and boundaries;
  the case lease's expiry keyed as UTC text (an hour ahead at -05:00 is not
  granted twice; a pre-1.10.0 raw expiry is re-keyed).
- `test_idempotent_put.py` (opensrm-rmf9) — a repeated verdict, assessment
  or case with the same content is 200 duplicate and writes nothing (raw or
  enveloped, from another principal, a case after it was leased, its
  created_at spelled at another offset); a different value is 409 and the
  first stays; two identical puts racing, one created, 30 rounds.
- `test_verdict_child_refused.py` (opensrm-bjlu) — POST /verdicts refuses an
  `outcome_of` or `reverses` relation and a legacy `outcome_resolution` row,
  and accepts every other kind in common's `RELATION_RULES`.
- `test_unstorable_fields.py` (opensrm-jm60b) — a value the verdict's row or
  lineage index cannot hold is a 422 naming its field on POST /verdicts and
  /outcome, and nothing is written; what they can hold is kept as sent; a
  stored `chain_depth` that is no depth does not stop an outcome or override.
- `test_outcome_only_if_pending.py` (opensrm-c4f3) — /outcome over an
  override (made through /override) is 422 `outcome_not_open` and writes
  nothing; a repeated POST stays 409 `duplicate`; a stored non-pending
  outcome is not open; a verdict with no outcome reads pending; two
  outcomes racing on one verdict, one lands.
- `test_time_keys.py` (opensrm-urxy) — verdicts, assessments, suppressions,
  stuck action requests and retention compare instants, each spelled with an
  offset whose text points the other way, expected values from `datetime`;
  a store recorded as 1.8.0 is re-keyed once on open, a 1.9.0 one is not.
- `test_store_open_lock.py` (opensrm-gbuc) — 8 stores opening one DELETE-mode
  database at once, 30 rounds, all succeed (before the fix about 1 round in
  6 failed); the WAL-switch retry raises a lock that outlasts its deadline and
  any other error at once.
- `test_recorded_by_columns.py` (opensrm-gzbq) — the 1.8.0 principal
  columns: the upgrade of `tests/fixtures/released-5.0.0.sqlite3` (written
  by the published 5.0.0 wheel with `make_released_db.py --all-tables`, a
  row in every affected table) adds them as NULL and changes nothing else;
  each write route records the token's principal (anonymous without
  tokens, None from a direct `Store` call); a lease's principal clears with
  its holder; component state's body comes back without it.
- `test_api_suppressions.py` — TestPostSuppression (create,
  create_without_related_verdict, missing_*→422), TestGetSuppressions
  (query_all, filter_by_component, filter_by_time_range, empty_result,
  suppression_contains_all_fields).
- `test_api_overrides.py` (opensrm-jmy.18, updated for opensrm-9pz6) —
  8 async tests of the route's status contract: happy path records the
  child, idempotent re-apply, 404, decision_id mismatch 400, schema 422,
  conflict 409, terminal status 422, end-to-end persistence on a real
  Store. `pre_redacted=True` means the reviewer is stored plaintext in the
  child's `outcome.override.by`.
- `test_override_child.py` (opensrm-9pz6) — the whole stored child vs the
  expected `to_dict` record (no top-level mirror) under a frozen clock, the
  original unchanged, derived reads (`reversed`, outcome in effect), replay
  200 / 409 per field with nothing written, legacy in-place rows, 422 on
  the derived outcome, non-canonical verdicts, decision_id with and
  without a stored one, the concurrent race (two threads, one wins),
  `relations_to`, and retention keeping the original.
- `test_api_manifests.py` — TestGetManifests (list_all,
  expected_fields, slo_includes_judgment_type), TestGetManifest
  (get_existing, get_nonexistent → 404), TestManifestsReload (new /
  modified / deleted file detection, no_changes), TestCatalogueUnit
  (empty / nonexistent dir, invalid yaml skipped).
- `test_store.py` — schema, verdicts, lineage, cases, freezes,
  heartbeats, component state.
- `test_store_changes.py` / `test_api_changes.py` (opensrm-l6qh.2) —
  idempotent and conflicting puts, inclusive UTC ranges from offset
  input, equal-timestamp paging, ref-form services, the 1.6.0 → 1.7.0
  upgrade from `tests/fixtures/released-4.3.0.sqlite3`; the route
  contract, envelope and raw, truncation against the capped limit.
- `test_verdict_referrers.py` (opensrm-62qy) — GET /verdicts/{id}/referrers:
  each relation kind, several and all; what is not a reference (a parent id,
  an assessment of the same id, a second hop); order, no limit, and each
  verdict as its own route returns it.
- `test_relations.py` (opensrm-gz58) — the ruling's relation table vs
  common's, indexing by kind, malformed relations (store and POST),
  retention by kind, the kept-set closure (TestRetentionClosure,
  opensrm-ck42), upgrade backfill from the released fixture.
- `test_derived_outcome.py` (opensrm-5lo1) — which children count
  (outcome_of, legacy parent_ids children, dedupe), C3 outcome in effect
  (latest timestamp, rowid tie-break, offsets, naive as UTC), C2 reversed,
  the overlay on every read surface, `Store.get` raw, legacy in-place
  overrides read reversed, stored
  rows unchanged, and the canonical /outcome child, `parent_ids` kept and
  no top-level mirror (opensrm-i0jq).
- `test_store_verdictstore.py` (opensrm-jmy.18 B0) —
  TestStoreIsVerdictStore, TestPutAndGet, TestQuery (filter / limit),
  TestUnimplementedSemantics (accuracy / expire / update_outcome raise),
  TestByLineage (up /
  down / both / unknown direction). All tests use real SQLite
  `Store(tmp_path)`.
- `test_retention.py` — TestVerdictRetention, TestAssessmentRetention,
  TestCaseRetention, TestChangeFreezeRetention, TestHeartbeatRetention,
  TestRekorAnchorsNeverPruned, TestRetentionGuards.
- `tests/smoke/test_imports.py` — walks every module under
  `nthlayer_core` via `pkgutil`; asserts every `__all__` symbol
  resolves via `getattr`.
- `tests/smoke/test_cli.py` — asserts the `nthlayer-core` console script is
  on PATH and `--help` exits 0 with non-empty stdout.

## Runtime dependencies

Versions are deliberately NOT restated here — `pyproject.toml` is
authoritative, and this section carried `nthlayer-common>=0.1.8` until
opensrm-p3bm, twenty minor releases out of date, directly above a line
saying pyproject was authoritative. A copy that nothing checks drifts; the
only fix that lasts is not keeping one. What each dependency is FOR does not
drift, so that is what stays:

- `nthlayer-common` (editable local, path `../nthlayer-common`) — shared
  utilities, verdict model.
- `starlette` — ASGI web framework.
- `uvicorn` — ASGI server.
- `httpx` — HTTP client (also used in tests via `ASGITransport`).

Dev: `pytest` (`asyncio_mode = "auto"` via `pytest-asyncio`), `httpx`,
`openapi-spec-validator`, `packaging`, `ruff`.

### Why the nthlayer-common range needs guarding [opensrm-p3bm]

`tool.uv.sources` points `nthlayer-common` at the sibling checkout, and a
path source REPLACES registry resolution rather than being filtered by the
version specifier. So `uv sync` and `uv pip install .` install whatever the
sibling happens to be, regardless of what `project.dependencies` declares,
and neither warns. Only `uv pip install --no-sources` exercises the
published range.

This repo therefore shipped `nthlayer-common>=1.5.0,<2.0.0` while every test
ran against 2.1.2, for four minor releases. Measured consequences: the tested
version was uninstallable from PyPI, and `pip install
nthlayer-workers==2.0.0 nthlayer-core` succeeded while silently resolving
core back to 1.0.0 — eight minor versions, being the only published core
without a ceiling.

CLAUDE.md hard rule 10 states the resulting invariant. The two guards that
enforce it are listed under Test suite below.

CI tests the floor itself: `ci.yml` checks nthlayer-common out at the tag
`v<floor>` (`scripts/common_floor_tag.py`), not at common's `main`. Before
that, every common release turned this repo's `main` red until the floor was
raised, whether or not anything had changed for core (ten common releases in
two days in December 2026). Now the floor moves when core needs a newer
common, and `common-main-canary.yml` runs the suite against common `main`
daily so a coming break shows early (opensrm-nzs2.2; the front door's
`docs/superpowers/decisions/dependency-pinning-and-release-cadence.md`).

The same two guards are copied verbatim into `nthlayer-bench` and
`nthlayer-override-adapter`, which had the identical defect. That duplication
is deliberate: the smoke guard runs inside a release container holding only the
wheel, `pytest` and `packaging`, so a shared helper living in any sibling repo
is simply absent there. Sharing it would mean publishing a ninth distribution
and making it a runtime dependency of three wheels — more surface than three
copies cost. If anything is centralised, centralise the rule, not the code.
