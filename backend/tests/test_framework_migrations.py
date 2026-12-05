"""Alembic migration tests (issue #5) — run against the CONFIGURED DB
target (DATABASE_URL, the isolated SQLite file conftest sets), never an
accidental second file.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]

FRAMEWORK_TABLES = {
    "framework_seen_postings",
    "framework_ranking_scores",
    "framework_weighting_versions",
    "framework_runs",
    "framework_run_events",
    "framework_prompt_packs",
    "candidate_profiles",
    "candidate_profile_snapshots",
}
PRE_EXISTING_TABLES = {
    "users", "jobs", "job_applications", "base_resumes", "generated_resumes",
    "base_cover_letters", "generated_cover_letters", "artifact_scores",
}

PYTHON = sys.executable if "venv" in sys.executable else str(BACKEND_DIR / "venv" / "bin" / "python")


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    # Alembic is run from backend/ — running from the repo root would
    # create a second SQLite file and fake a pass (issue #5 trap).
    return subprocess.run(
        [PYTHON, "-m", "alembic", *args],
        cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=300,
    )


def _tables(db_path: Path) -> set:
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def test_migration_up_down_up_on_configured_target(tmp_path):
    db_path = tmp_path / "mig_test.db"
    url = f"sqlite:///{db_path}"
    assert _run_alembic(url, "upgrade", "head").returncode == 0

    tables = _tables(db_path)
    missing = FRAMEWORK_TABLES - tables
    assert not missing, f"upgrade head missing tables: {missing}"
    assert PRE_EXISTING_TABLES <= tables

    # downgrade back to the pre-framework baseline (two framework revisions
    # now: 6f52424544c8 foundation, e7c1a9d42015 weighting/sub-scores) →
    # framework tables gone, pre-existing intact
    assert _run_alembic(url, "downgrade", "453348d81a12").returncode == 0
    tables = _tables(db_path)
    assert not (FRAMEWORK_TABLES & tables)
    assert PRE_EXISTING_TABLES <= tables

    # upgrade again → everything back
    assert _run_alembic(url, "upgrade", "head").returncode == 0
    tables = _tables(db_path)
    assert FRAMEWORK_TABLES <= tables
    # alembic_version recorded at head
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    finally:
        conn.close()
    assert version, "alembic_version must be stamped after upgrade"


def test_unique_run_event_constraint_in_real_schema(tmp_path):
    """The (run_id, seq) unique index exists in the migrated schema."""
    db_path = tmp_path / "mig_unique.db"
    url = f"sqlite:///{db_path}"
    assert _run_alembic(url, "upgrade", "head").returncode == 0
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        idx = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='framework_run_events' AND sql LIKE '%unique%'"
        ).fetchall()
    finally:
        conn.close()
    assert any("run_id" in (row[0] or "") and "seq" in (row[0] or "") for row in idx), \
        "framework_run_events must carry a unique (run_id, seq) index"
