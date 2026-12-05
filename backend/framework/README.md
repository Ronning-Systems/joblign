# backend/framework/ — engine boundary (M1 foundation)

`backend/framework/` owns the rules the product's behaviour depends on:
weighting/ranking storage, tracker write rules, canonical statuses,
prompt-pack and weighting version pins, and run execution bookkeeping.
Routes add no SQL and hold no workflow policy.

## Module map

| Module | Owns | Routes may… |
|---|---|---|
| `statuses.py` | The ten canonical application statuses, the stage→status presentation mapping, and write-path validation (value must be canonical; every write must carry a source: `message`/`run`/`manual` + identifier). `job_applications.canonical_status` is the only lifecycle field workflows write; `stage` survives as a UI label. | import and call `validate_status` / `require_source` — never define status lists inline |
| `registry.py` | The durable run registry: one `framework_runs` row per model-backed action (user, workflow, state, pinned prompt-pack/weighting/framework versions, portal set, cost counters, progress mirror, error) and the ordered `framework_run_events` log (unique `(run_id, seq)`). Includes `cancel_run`, `sweep_stale_running` (boot rule: in-flight runs are failed, never "running forever"), and `status_view` (projects old status-route field names). | call create/append/set_state/cancel/list — never write the run tables directly |
| `profile.py` | The per-account candidate profile (`candidate_profiles` — identity, approved corridors, languages, pay floor, deal-breakers, target sectors) and its immutable run snapshots (`candidate_profile_snapshots`, keyed by run id, deliberately FK-free). | call `get_profile`/`upsert_profile`/`snapshot_profile_for_run` |
| `settings.py` | Framework settings resolution: active weighting version, prompt-pack version, framework version, installed portal set. `GET /api/framework` and every run at start resolve through the same function, so a behaviour change attributes to a named version. | call `resolve_settings` — never pin versions ad hoc |
| `weighting.py` | The versioned weighting registry (issues #16/#17): v1/v2/v3 weight sets with bands, the pay dimension computed from the posted band (hard zero below the configurable pay floor, ceiling- vs floor-driven ramp per version), `pay_tier`/`band_qualification` ("fails" is a shortlisting hard stop), and the deterministic `fit_score(subscores)` / `compute_score(...)` entry points. Pure functions, no DB. | import and call these functions — never compute an aggregate anywhere else |
| `ranking.py` | Sub-score persistence and model-free re-ranking (issues #16/#17): seeds the persisted registry (`framework_weighting_versions`), writes one `framework_ranking_scores` row per (user, job, weighting_version) with the four fit dimensions, the deterministic fit component, the posted band, pay dimension, aggregate, verdict, tier and band qualification; `rerank_all` recomputes under any version from stored rows with zero model calls and asserts a zero-mismatch invariant; `shortlist_order` applies the "fails" hard stop and the tier tie-break. | call `save_score`/`rerank_all`/`shortlist_order` — never hand-write ranking aggregates |
| `dbops.py` | The raw-SQL accessors (e.g. the health probe's `SELECT 1`). Raw SQL lives here (and in alembic revisions — schema migration SQL) and nowhere else. | import the accessor — never `session.execute(sqlalchemy.text(...))` in the route layer |

## Schema additions (migration `6f52424544c8`, child of baseline `453348d81a12`)

- `job_applications.canonical_status` (indexed) — filled from `stage` by the
  migration's backfill; kept in sync by the status write path in
  `backend/main.py::update_stage`, which validates via `framework.statuses`
  and records `source_kind`/`source_ref` in the existing history entries.
- Five framework storage tables per the M1 data model: seen postings,
  ranking scores (weighting_version NOT NULL), runs, run events, prompt packs —
  plus `candidate_profiles` and `candidate_profile_snapshots`. Every table
  carries the account column.

## New routes

- `GET /api/framework` — active weighting version, prompt-pack version,
  framework version, portal set, canonical status list.
- `GET /api/profile`, `PUT /api/profile` — read/update the account profile;
  `GET` returns 404 naming the missing profile when none exists.
- `GET /api/runs`, `GET /api/runs/{id}` (with event log), `POST /api/runs/{id}/cancel`.
- Existing start/status routes for resume and cover-letter generation now
  register runs; their status routes fall back to the registry after a
  restart instead of reporting `unknown` forever.

## What routes must NOT do

- Issue raw SQL (`db.execute(text(...))`) or define status lists/prompts inline.
- Write framework tables (runs, events, snapshots, profiles, seen postings,
  prompt packs) outside the framework modules.
- Write `job_applications.stage` without going through the canonical-status
  write path (validate + source required).

## Boundary enforcement

`backend/tests/test_framework_boundary.py` fails if a framework module
imports `main`/`agents`/`job_parser`/`health` (import direction), or if
raw SQL appears outside `backend/framework/` (alembic exempt).

## Known gaps (round-1 scope, named deliberately)

- The structural port of the monolith is NOT complete: `backend/main.py`
  still contains route-adjacent workflow code, prompts still live inline
  in `backend/agents.py`, and parser rules still sit in
  `backend/job_parser.py`. Issue #4's final state — those files reduced
  to adapters with every rule moved into this package — is the M1 end
  state, not this round's deliverable. The boundary test pins the *new*
  SQL and import-direction rules only.
- The versioned `.opencode/**` markdown prompt-pack registry is issue
  #19 (J3).
- Scoring/ranking logic still writes through the legacy paths; the
  weighting registry is #16/#17 (J4). `settings.py` pins the honest
  pre-weighting versions (`legacy-single-score-v0`, `inline-agents-v0`) — as
  of issue #19 the prompt-pack pin is the real `packset-<hash>` id of the
  donor `.opencode` markdown discovered by framework/promptpacks.py.
- Scoring start routes (ATS/industry-panel) still keep progress in memory
  only; resume & cover-letter generation are registry-backed.
- Generation start does not yet hard-require a candidate profile (a run
  without one records `profile_snapshot_missing`); full gating is issue #6's
  final state.
