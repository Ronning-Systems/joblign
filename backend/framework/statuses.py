"""Framework statuses — the canonical application lifecycle.

This module owns the ONLY definition of the ten canonical application
statuses and the presentation mapping from joblign's stage labels.
The canonical status is the only lifecycle field written anywhere; the
stage strings survive purely as a UI mapping so the existing frontend
dropdown keeps offering the same labels with the same spelling.

Routes must import from here for validation — they must not define
their own status lists or write lifecycle rows with freetext values.
"""

from __future__ import annotations

from typing import List, Optional

# The ten canonical statuses. This list is the single source of truth;
# job_applications.canonical_status only ever stores one of these values.
CANONICAL_STATUSES = (
    "saved",
    "applied",
    "phone_screen",
    "interview",
    "executive_call",
    "offered",
    "rejected",
    "withdrawn",
    "not_pursuing",
    "closed",
)

# Presentation mapping: each joblign stage label maps to exactly one
# canonical status (currently a 1:1 identity mapping over the ten labels
# the frontend dropdown already offers). Asserted value-by-value in
# backend/tests/test_framework_statuses.py — do not change a label here
# without updating that test and the frontend dropdown together.
STAGE_TO_STATUS = {stage: stage for stage in CANONICAL_STATUSES}
STATUS_TO_STAGE = {stage: stage for stage in CANONICAL_STATUSES}

# Lifecycle bucketing used by the /api/stats route. The route reads the
# canonical_status column and reports the old stage labels via the
# mapping above.
ACTIVE_STATUSES = frozenset(
    {"saved", "applied", "phone_screen", "interview", "executive_call", "offered"}
)
ARCHIVED_STATUSES = frozenset({"rejected", "withdrawn", "not_pursuing", "closed"})

# Every status write must carry the source that produced it: either a
# message identifier (mailbox reconciliation) or a run identifier
# (workflow write). A write without a source is rejected by the write
# path, never stored.
SOURCE_KINDS = ("message", "run", "manual")


class StatusValidationError(ValueError):
    """Raised when a status write carries a value outside CANONICAL_STATUSES."""


class StatusSourceError(ValueError):
    """Raised when a status write carries no source (message/run identifier)."""


def is_canonical(status: Optional[str]) -> bool:
    return status in CANONICAL_STATUSES


def validate_status(status: Optional[str]) -> str:
    """Validate a value intended for job_applications.canonical_status.

    Raises StatusValidationError for anything outside the canonical set
    (including None and unknown freetext values).
    """
    if not is_canonical(status):
        raise StatusValidationError(
            f"Unknown canonical status {status!r}; must be one of: "
            + ", ".join(CANONICAL_STATUSES)
        )
    return status  # type: ignore[return-value]


def require_source(source_kind: Optional[str], source_ref: Optional[str]) -> None:
    """Reject status writes that carry no provenance source."""
    if source_kind not in SOURCE_KINDS or not (source_ref or "").strip():
        raise StatusSourceError(
            "Status write rejected: a source is required ('message' or "
            "'run' with the identifier that produced the change)"
        )


def canonical_for_stage(stage: Optional[str]) -> Optional[str]:
    """Translate a presentation stage label into a canonical status."""
    if stage is None:
        return None
    return STAGE_TO_STATUS.get(stage)


def stage_for_status(status: Optional[str]) -> Optional[str]:
    """Translate a canonical status back into the presentation label."""
    if status is None:
        return None
    return STATUS_TO_STAGE.get(status)


def canonical_status_list() -> List[str]:
    return list(CANONICAL_STATUSES)
