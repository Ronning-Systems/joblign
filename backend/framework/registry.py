"""Run registry — durable bookkeeping for background work (issue #8).

One ``framework_runs`` row per model-backed action, an ordered
``framework_run_events`` log under it, version pins and cost counters on
the row, and a boot-time sweep that fails runs left mid-flight by a dead
process.

Writes go through this module ONLY; routes and background workers call
these functions and never touch the run tables directly.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models import CandidateProfileSnapshot, FrameworkRun, FrameworkRunEvent
from framework import profile as framework_profile
from framework import settings as framework_settings

logger = logging.getLogger(__name__)

# Lifecycle states for framework_runs.state.
STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"
TERMINAL_STATES = {STATE_COMPLETED, STATE_FAILED, STATE_CANCELLED}


class RunRegistryError(RuntimeError):
    """Raised when the registry cannot record what it was asked to record."""


def create_run(
    db: Session,
    user_id: int,
    workflow: str,
    job_id: Optional[int] = None,
    profile_snapshot: bool = True,
) -> FrameworkRun:
    """Register a queued run, pin the resolved framework settings, and
    (optionally) write an immutable profile snapshot for the run."""
    resolved = framework_settings.resolve_settings()
    run = FrameworkRun(
        user_id=user_id,
        job_id=job_id,
        workflow=workflow,
        state=STATE_QUEUED,
        prompt_pack_version=resolved["prompt_pack_version"],
        weighting_version=resolved["weighting_version"],
        framework_version=resolved["framework_version"],
        portal_set=resolved["portal_set"],
    )
    db.add(run)
    db.flush()

    if profile_snapshot:
        snap = framework_profile.snapshot_profile_for_run(db, user_id=user_id, run_id=run.id)
        if snap is None:
            # No profile for the account: record that fact on the run
            # rather than raising, so existing single-user flows keep
            # working until profile gating is wired (open item).
            append_event(db, run.id, "profile_snapshot_missing", {"user_id": user_id})

    db.commit()
    db.refresh(run)

    append_event(db, run.id, "run_queued", {"workflow": workflow, "job_id": job_id})

    # Pin the exact pack set this run uses (issue #19): packset id on
    # the row, per-pack map in the event log, immutable once recorded.
    # Lazy import: promptpacks calls back into registry for events.
    from framework import promptpacks as framework_promptpacks
    framework_promptpacks.pin_packs_for_run(db, run)
    db.refresh(run)
    return run


def append_event(db: Session, run_id: int, kind: str, payload: Optional[dict] = None) -> FrameworkRunEvent:
    """Append one ordered event. Unique on (run_id, seq); the next seq is
    computed inside the same transaction so concurrent writers retry."""
    for attempt in range(3):
        try:
            max_seq = (
                db.query(FrameworkRunEvent.seq)
                .filter(FrameworkRunEvent.run_id == run_id)
                .order_by(FrameworkRunEvent.seq.desc())
                .first()
            )
            seq = (max_seq[0] if max_seq else 0) + 1
            event = FrameworkRunEvent(run_id=run_id, seq=seq, kind=kind, payload=payload or {})
            db.add(event)
            db.commit()
            return event
        except SQLAlchemyError:
            db.rollback()
            if attempt == 2:
                logger.warning("[registry] could not append event run_id=%s kind=%s", run_id, kind)
    raise RunRegistryError(f"could not append event run_id={run_id} kind={kind}")


def set_state(db: Session, run_id: int, state: str, **fields) -> Optional[FrameworkRun]:
    """Move a run to a new state, logging an event named for the state."""
    run = db.query(FrameworkRun).filter(FrameworkRun.id == run_id).first()
    if not run:
        return None
    now = datetime.utcnow()
    run.state = state
    if state == STATE_RUNNING and run.started_at is None:
        run.started_at = now
    if state in TERMINAL_STATES:
        run.completed_at = now
    for key, value in fields.items():
        if hasattr(run, key):
            setattr(run, key, value)
    db.commit()
    try:
        db.refresh(run)
    except SQLAlchemyError:
        pass
    event_kind = {
        STATE_RUNNING: "run_started",
        STATE_COMPLETED: "run_completed",
        STATE_FAILED: "run_failed",
        STATE_CANCELLED: "run_cancelled",
    }.get(state, state)
    append_event(db, run_id, event_kind, {k: v for k, v in fields.items()})
    return run


def record_progress(db: Session, run_id: int, step: str, percent: int) -> None:
    """Mirror hot-path progress onto the run row + event log."""
    run = db.query(FrameworkRun).filter(FrameworkRun.id == run_id).first()
    if not run:
        return
    run.step = step
    run.percent = percent
    db.commit()
    append_event(db, run_id, "progress", {"step": step, "percent": percent})


def cancel_run(db: Session, run_id: int, user_id: Optional[int] = None) -> Optional[FrameworkRun]:
    """Cancel a queued or in-flight run. Work checks the state before it
    starts; a cancelled run never launches."""
    q = db.query(FrameworkRun).filter(FrameworkRun.id == run_id)
    if user_id is not None:
        q = q.filter(FrameworkRun.user_id == user_id)
    run = q.first()
    if not run:
        return None
    if run.state in TERMINAL_STATES:
        return run
    return set_state(db, run_id, STATE_CANCELLED)


def is_cancelled(db: Session, run_id: Optional[int]) -> bool:
    if not run_id:
        return False
    run = db.query(FrameworkRun.state).filter(FrameworkRun.id == run_id).first()
    return bool(run and run[0] == STATE_CANCELLED)


def get_run(db: Session, run_id: int, user_id: Optional[int] = None) -> Optional[FrameworkRun]:
    q = db.query(FrameworkRun).filter(FrameworkRun.id == run_id)
    if user_id is not None:
        q = q.filter(FrameworkRun.user_id == user_id)
    return q.first()


def list_runs(db: Session, user_id: int, job_id: Optional[int] = None, workflow: Optional[str] = None, limit: int = 50):
    q = db.query(FrameworkRun).filter(FrameworkRun.user_id == user_id)
    if job_id is not None:
        q = q.filter(FrameworkRun.job_id == job_id)
    if workflow:
        q = q.filter(FrameworkRun.workflow == workflow)
    return q.order_by(FrameworkRun.id.desc()).limit(limit).all()


def latest_run(db: Session, user_id: int, job_id: int, workflow: str) -> Optional[FrameworkRun]:
    """Most recent run for (user, job, workflow) — the registry-backed
    fallback a status route reads when the process-local cache is empty
    (e.g. after a restart)."""
    return (
        db.query(FrameworkRun)
        .filter(
            FrameworkRun.user_id == user_id,
            FrameworkRun.job_id == job_id,
            FrameworkRun.workflow == workflow,
        )
        .order_by(FrameworkRun.id.desc())
        .first()
    )


def events_for_run(db: Session, run_id: int):
    return (
        db.query(FrameworkRunEvent)
        .filter(FrameworkRunEvent.run_id == run_id)
        .order_by(FrameworkRunEvent.seq.asc())
        .all()
    )


def sweep_stale_running(db: Session) -> int:
    """Boot-time sweep: any run left in a non-terminal state by a dead
    process is marked failed so nothing claims to be running forever.

    Call once at app startup, before any new runs are accepted.
    """
    stale = (
        db.query(FrameworkRun)
        .filter(FrameworkRun.state.in_([STATE_QUEUED, STATE_RUNNING]))
        .all()
    )
    for run in stale:
        run.state = STATE_FAILED
        run.completed_at = datetime.utcnow()
        run.error = run.error or "Process restarted while run was in flight"
        db.commit()
        append_event(
            db, run.id, "run_failed",
            {"reason": "stale_at_boot", "note": run.error},
        )
    if stale:
        logger.warning("[registry] marked %d stale runs failed at boot", len(stale))
    return len(stale)


def status_view(run: Optional[FrameworkRun]) -> dict:
    """Project a run row into the shape the existing status routes
    expect (``status`` derived from ``state``; old field names kept)."""
    if run is None:
        return {"status": "unknown"}
    state_to_status = {
        STATE_QUEUED: "processing",
        STATE_RUNNING: "processing",
        STATE_COMPLETED: "completed",
        STATE_FAILED: "error",
        STATE_CANCELLED: "cancelled",
    }
    return {
        "status": state_to_status.get(run.state, "unknown"),
        "run_id": run.id,
        "workflow": run.workflow,
        "state": run.state,
        "step": run.step,
        "percent": run.percent,
        "error": run.error,
        "updated_at": (run.updated_at.isoformat() if run.updated_at else None),
    }
