"""Run registry tests (issue #8) + framework storage constraints (issue #5)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from framework import registry as reg
from models import (
    FrameworkRun,
    FrameworkRunEvent,
    RankingScore,
    SessionLocal,
    User,
)


@pytest.fixture()
def db():
    from models import Base, engine
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


@pytest.fixture()
def user_id(db):
    user = db.query(User).order_by(User.id).first()
    return user.id if user else 1


def test_create_run_pins_versions_and_queues(db, user_id):
    run = reg.create_run(db, user_id=user_id, workflow="resume_generation", job_id=None, profile_snapshot=False)
    assert run.state == reg.STATE_QUEUED
    resolved_run = db.query(FrameworkRun).filter(FrameworkRun.id == run.id).first()
    assert resolved_run.weighting_version  # a run must carry the version it pinned
    assert resolved_run.prompt_pack_version
    assert resolved_run.framework_version


def test_event_log_is_ordered_and_readable(db, user_id):
    run = reg.create_run(db, user_id=user_id, workflow="resume_generation", profile_snapshot=False)
    reg.set_state(db, run.id, reg.STATE_RUNNING)
    reg.record_progress(db, run.id, "Generating", 25)
    reg.record_progress(db, run.id, "Saving", 85)
    reg.set_state(db, run.id, reg.STATE_COMPLETED)
    events = reg.events_for_run(db, run.id)
    seqs = [e.seq for e in events]
    assert seqs == sorted(seqs) and seqs[0] == 1
    kinds = [e.kind for e in events]
    assert kinds[0] == "run_queued" and "progress" in kinds and kinds[-1] == "run_completed"


def test_duplicate_run_seq_is_rejected(db, user_id):
    run = reg.create_run(db, user_id=user_id, workflow="resume_generation", profile_snapshot=False)
    first = reg.append_event(db, run.id, "progress", {"n": 1})
    # Force a duplicate (run_id, seq) insert — the unique constraint must hold.
    dup = FrameworkRunEvent(run_id=run.id, seq=first.seq, kind="progress", payload={"n": 2})
    db.add(dup)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_ranking_row_without_weighting_version_is_rejected(db, user_id):
    from models import Job, JobApplication
    row = RankingScore(user_id=user_id, job_id=1)  # weighting_version omitted
    db.add(row)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_cancel_prevents_queued_run_from_starting(db, user_id):
    run = reg.create_run(db, user_id=user_id, workflow="resume_generation", profile_snapshot=False)
    cancelled = reg.cancel_run(db, run.id, user_id=user_id)
    assert cancelled.state == reg.STATE_CANCELLED
    # The background worker checks this before doing work.
    db2 = SessionLocal()
    try:
        assert reg.is_cancelled(db2, run.id)
    finally:
        db2.close()


def test_boot_sweep_marks_stale_running_runs_failed(db, user_id):
    run = reg.create_run(db, user_id=user_id, workflow="resume_generation", profile_snapshot=False)
    reg.set_state(db, run.id, reg.STATE_RUNNING)
    # Simulate a restart: a fresh sweep over the persisted rows marks the
    # in-flight run failed instead of letting it report progress forever.
    db2 = SessionLocal()
    try:
        count = reg.sweep_stale_running(db2)
        assert count >= 1
    finally:
        db2.close()
    state = db2.query(FrameworkRun.state).filter(FrameworkRun.id == run.id).first()
    assert state[0] == reg.STATE_FAILED


def test_two_runs_same_activity_are_distinct_rows(db, user_id):
    r1 = reg.create_run(db, user_id=user_id, workflow="resume_generation", profile_snapshot=False)
    r2 = reg.create_run(db, user_id=user_id, workflow="resume_generation", profile_snapshot=False)
    assert r1.id != r2.id
    reg.record_progress(db, r1.id, "Step A", 10)
    assert reg.status_view(reg.get_run(db, r1.id))["percent"] == 10
    assert reg.status_view(reg.get_run(db, r2.id))["percent"] in (None, 0)


def test_status_view_projects_old_field_names(db, user_id):
    run = reg.create_run(db, user_id=user_id, workflow="resume_generation", profile_snapshot=False)
    reg.set_state(db, run.id, reg.STATE_FAILED, error="boom")
    view = reg.status_view(reg.get_run(db, run.id))
    assert view["status"] == "error" and view["error"] == "boom"
    assert reg.status_view(None) == {"status": "unknown"}
