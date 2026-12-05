"""Candidate profile — per-account evaluation inputs (issue #6).

The live profile row is read and updated through the framework; runs
carry an immutable serialised snapshot written at run start. Personal
data must never appear in logs, exception text, or run events — the
accessors reference accounts by id only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models import CandidateProfile, CandidateProfileSnapshot


class ProfileNotFoundError(LookupError):
    """The account has no candidate profile record."""


class SnapshotRequiredError(ValueError):
    """A run tried to start without an immutable profile snapshot."""


# Fields carried in a snapshot (and accepted on write through the API).
PROFILE_FIELDS = (
    "full_name",
    "email",
    "phone",
    "city",
    "document_location",
    "approved_corridors",
    "languages",
    "pay_floor_amount",
    "pay_floor_currency",
    "deal_breakers",
    "target_sectors",
    "resume_language",
)


def get_profile(db: Session, user_id: int) -> CandidateProfile:
    """Fetch the profile for an account, raising the named error when
    the account has none."""
    prof = db.query(CandidateProfile).filter(CandidateProfile.user_id == user_id).first()
    if prof is None:
        raise ProfileNotFoundError(f"user_id={user_id}")
    return prof


def get_or_none(db: Session, user_id: int) -> Optional[CandidateProfile]:
    return db.query(CandidateProfile).filter(CandidateProfile.user_id == user_id).first()


def upsert_profile(db: Session, user_id: int, values: Dict[str, Any]) -> CandidateProfile:
    """Create or update the account's profile with the provided fields.

    Unknown keys are ignored; known keys are validated at the route
    layer's discretion (this module stores, it does not redefine policy).
    """
    prof = get_or_none(db, user_id)
    if prof is None:
        prof = CandidateProfile(user_id=user_id)
        db.add(prof)
    changed = False
    for key in PROFILE_FIELDS:
        if key in values and values[key] is not None:
            if getattr(prof, key) != values[key]:
                setattr(prof, key, values[key])
                changed = True
    prof.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(prof)
    return prof


def snapshot_profile_for_run(db: Session, user_id: int, run_id: int) -> Optional[CandidateProfileSnapshot]:
    """Write an immutable serialised snapshot of the profile keyed by
    run id. Returns None when the account has no profile (the run then
    records `profile_snapshot_missing` on its event log instead)."""
    prof = get_or_none(db, user_id)
    if prof is None:
        return None
    existing = db.query(CandidateProfileSnapshot).filter(
        CandidateProfileSnapshot.run_id == run_id
    ).first()
    if existing:
        return existing
    snap = CandidateProfileSnapshot(
        run_id=run_id,
        user_id=user_id,
        payload={key: getattr(prof, key) for key in PROFILE_FIELDS},
    )
    db.add(snap)
    db.commit()
    return snap


def get_snapshot(db: Session, run_id: int) -> Optional[CandidateProfileSnapshot]:
    return db.query(CandidateProfileSnapshot).filter(
        CandidateProfileSnapshot.run_id == run_id
    ).first()
