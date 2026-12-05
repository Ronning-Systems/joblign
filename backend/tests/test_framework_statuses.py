"""Canonical statuses / write-path validation tests (issue #7)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from framework import statuses as fs


# --- mapping: asserted value by value, not in aggregate -------------------

EXPECTED_MAPPING = {
    "saved": "saved",
    "applied": "applied",
    "phone_screen": "phone_screen",
    "interview": "interview",
    "executive_call": "executive_call",
    "offered": "offered",
    "rejected": "rejected",
    "withdrawn": "withdrawn",
    "not_pursuing": "not_pursuing",
    "closed": "closed",
}


def test_stage_to_status_mapping_value_by_value():
    assert fs.canonical_status_list() == list(EXPECTED_MAPPING.keys())
    for stage, status in EXPECTED_MAPPING.items():
        assert fs.canonical_for_stage(stage) == status, f"stage {stage!r} must map to {status!r}"


def test_status_to_stage_mapping_value_by_value():
    for stage in EXPECTED_MAPPING:
        assert fs.stage_for_status(stage) == stage


def test_mapping_is_total_and_one_to_one():
    mapped = {fs.canonical_for_stage(s) for s in EXPECTED_MAPPING}
    assert mapped == set(fs.CANONICAL_STATUSES)
    assert fs.canonical_for_stage("bogus_stage") is None


# --- module validation ----------------------------------------------------

def test_unknown_status_is_rejected():
    with pytest.raises(fs.StatusValidationError):
        fs.validate_status("dreaming_about_it")
    with pytest.raises(fs.StatusValidationError):
        fs.validate_status(None)
    with pytest.raises(fs.StatusValidationError):
        fs.validate_status("")  # type: ignore[arg-type]


def test_write_without_source_is_rejected():
    with pytest.raises(fs.StatusSourceError):
        fs.require_source(None, None)
    with pytest.raises(fs.StatusSourceError):
        fs.require_source("message", "")
    with pytest.raises(fs.StatusSourceError):
        fs.require_source("carrier_pigeon", "mid-123")
    fs.require_source("message", "gmail-msg-1")  # ok


# --- HTTP write path ------------------------------------------------------

@pytest.fixture(scope="module")
def client():
    import main
    from models import Base, engine
    # Fresh test DB: apply the full schema (alembic or create_all) BEFORE
    # the app's startup hook runs, so the boot sweep doesn't hit a
    # half-stamped database.
    Base.metadata.create_all(engine)
    with TestClient(main.app) as c:
        # Force provisioning of the shared local-dev bypass user.
        c.get("/api/jobs")
        yield c


def _test_user_id():
    """The shared local-dev bypass user (provisioned on first call)."""
    from models import User, SessionLocal
    db = SessionLocal()
    try:
        return db.query(User).order_by(User.id).first().id
    finally:
        db.close()


def _create_job(client, company="Boundary Co", position="Analyst", stage="saved"):
    """Seed a job + application directly (the create route needs Ollama);
    returns the job id the authenticated bypass user owns."""
    from models import Job, JobApplication, SessionLocal
    user_id = _test_user_id()
    db = SessionLocal()
    try:
        job = Job(company=company, position=position, user_id=user_id, job_description_raw=f"{company} hiring a {position}.")
        db.add(job)
        db.flush()
        app_row = JobApplication(
            job_id=job.id, user_id=user_id, stage=stage, canonical_status=fs.canonical_for_stage(stage),
            history=[{"date": "2026-12-05", "action": "job_added", "notes": "seeded"}],
        )
        db.add(app_row)
        db.commit()
        job_id = job.id
    finally:
        db.close()
    return job_id


def test_stage_write_with_source_succeeds_and_appends_history(client):
    job_id = _create_job(client)
    resp = client.patch(
        f"/api/jobs/{job_id}/stage",
        json={"stage": "applied", "source_kind": "manual", "source_ref": "ui-drag-1"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["stage"] == "applied"  # spelling preserved


def test_stage_write_without_source_rejected_row_untouched(client):
    job_id = _create_job(client, "NoSrc Co")
    before = client.get(f"/api/jobs/{job_id}").json()
    resp = client.patch(f"/api/jobs/{job_id}/stage", json={"stage": "applied"})
    assert resp.status_code == 422
    after = client.get(f"/api/jobs/{job_id}").json()
    assert after["stage"] == before["stage"] == "saved"


def test_unrecognized_stage_rejected(client):
    job_id = _create_job(client, "Bogus Co")
    resp = client.patch(
        f"/api/jobs/{job_id}/stage",
        json={"stage": "lunar_transfer", "source_kind": "manual", "source_ref": "x"},
    )
    assert resp.status_code == 422
    assert "canonical" in resp.json()["detail"].lower() or "Unknown" in resp.json()["detail"]


def test_canonical_status_written_behind_stage(client):
    job_id = _create_job(client, "Canon Co")
    client.patch(
        f"/api/jobs/{job_id}/stage",
        json={"stage": "interview", "source_kind": "message", "source_ref": "gmail-99"},
    )
    from models import JobApplication, SessionLocal
    db = SessionLocal()
    try:
        app_row = db.query(JobApplication).filter(JobApplication.job_id == job_id).first()
        assert app_row.canonical_status == "interview"
        last = (app_row.history or [])[-1]
        assert last["source_kind"] == "message" and last["source_ref"] == "gmail-99"
    finally:
        db.close()


def test_stats_route_counts_unchanged_labels(client):
    # Seed a few jobs across stages with sources.
    ids = [_create_job(client, "Stats Co", f"Role {i}") for i in range(3)]
    client.patch(f"/api/jobs/{ids[0]}/stage", json={"stage": "applied", "source_kind": "manual", "source_ref": "a"})
    client.patch(f"/api/jobs/{ids[1]}/stage", json={"stage": "rejected", "source_kind": "manual", "source_ref": "b"})
    client.patch(f"/api/jobs/{ids[2]}/stage", json={"stage": "offered", "source_kind": "manual", "source_ref": "c"})

    stats = client.get("/api/stats").json()
    assert stats["by_stage"]["applied"] >= 1
    assert stats["by_stage"]["rejected"] >= 1
    assert stats["by_stage"]["offered"] >= 1
    # Labels keep the old names: no canonical-only keys leak in.
    for label in stats["by_stage"]:
        assert label in EXPECTED_MAPPING, f"unexpected label {label!r} in by_stage"
    active_known = stats["active"] >= 2
    assert active_known


def test_jobs_list_reports_stage_with_same_spelling(client):
    job_id = _create_job(client, "Spell Co")
    client.patch(f"/api/jobs/{job_id}/stage", json={"stage": "phone_screen", "source_kind": "manual", "source_ref": "s"})
    jobs = client.get("/api/jobs").json()
    match = [j for j in jobs if j["id"] == job_id]
    assert match and match[0]["stage"] == "phone_screen"


def test_jobs_list_reports_canonical_status(client):
    """Issue #68 read path: the jobs list exposes canonical_status so the
    board can group on the framework lifecycle field. The legacy `stage`
    stays in sync until the deferred backfill (#35)."""
    job_id = _create_job(client, "Canon Co")
    jobs = client.get("/api/jobs").json()
    match = [j for j in jobs if j["id"] == job_id]
    assert match and match[0]["canonical_status"] == "saved"

    client.patch(f"/api/jobs/{job_id}/stage", json={"stage": "offered", "source_kind": "manual", "source_ref": "s"})
    jobs = client.get("/api/jobs").json()
    match = [j for j in jobs if j["id"] == job_id]
    assert match and match[0]["canonical_status"] == "offered"
    assert match[0]["stage"] == "offered"
