"""backend.framework — the engine boundary for joblign.

This package owns weighting, ranking, tracker write rules, prompt packs,
and run execution. Routes write no SQL and hold no workflow policy; the
canonical statuses (statuses.py) are the only lifecycle field written
anywhere; every model-backed action becomes a registered run
(registry.py) with user, workflow, pinned prompt-pack/weighting
versions, cost counters, and an ordered event log.

Modules:
    statuses  — canonical statuses, stage mapping, write-path validation
    registry  — run registry + ordered event log + boot-time sweep
    profile   — per-account candidate profile and run snapshots
    settings  — framework settings resolution (weighting/pack versions, portal set)
    dbops     — the raw-SQL accessors (SQL lives nowhere else outside alembic)

The package must not import back into the modules it serves
(backend/main.py, backend/agents.py, backend/job_parser.py) — enforced
by backend/tests/test_framework_boundary.py.
"""
