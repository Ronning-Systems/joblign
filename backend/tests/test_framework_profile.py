"""Candidate profile tests (issue #6)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from framework import profile as fp
from framework import registry as reg
from models import SessionLocal, User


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
def client():
    import main
    from models import Base, engine
    Base.metadata.create_all(engine)
    with TestClient(main.app) as c:
        c.get("/api/jobs")  # provision the bypass user
        yield c


PROFILE_VALUES = {
    "full_name": "Test Candidate",
    "email": "test@example.com",
    "phone": "555-0100",
    "city": "Springfield",
    "document_location": "Springfield, US",
    "approved_corridors": [{"origin": "Springfield", "destinations": ["Shelbyville"]}],
    "languages": [{"language": "en", "proficiency": "native"}],
    "pay_floor_amount": "120000",
    "pay_floor_currency": "USD",
    "deal_breakers": ["onsite-only"],
    "target_sectors": ["fintech"],
    "resume_language": "en",
}


def test_get_profile_missing_returns_404_naming_profile(client):
    resp = client.get("/api/profile")
    assert resp.status_code == 404
    body = resp.json()["detail"]
    assert "profile" in body.lower()
    assert not body.strip().endswith("{}")


def test_profile_roundtrip_via_api(client):
    resp = client.put("/api/profile", json=PROFILE_VALUES)
    assert resp.status_code == 200, resp.text
    readback = client.get("/api/profile")
    assert readback.status_code == 200
    data = readback.json()
    for key, value in PROFILE_VALUES.items():
        assert data[key] == value, f"field {key} did not round-trip"


def test_run_snapshot_keeps_values_it_started_with(db, client):
    client.put("/api/profile", json=PROFILE_VALUES)
    user_id = client.get("/api/profile").json()["user_id"]

    run = reg.create_run(
        db, user_id=user_id, workflow="resume_generation"
    )
    snap = fp.get_snapshot(db, run.id)
    assert snap is not None
    assert snap.payload["full_name"] == PROFILE_VALUES["full_name"]
    assert snap.run_id == run.id

    # Edit the live profile mid-run; the snapshot must keep the old value.
    client.put("/api/profile", json={**PROFILE_VALUES, "full_name": "Renamed Later"})
    snap2 = fp.get_snapshot(db, run.id)
    assert snap2.payload["full_name"] == "Test Candidate"


def test_run_with_no_profile_records_missing_not_snapshot(db):
    # A fresh account (id far from the bypass user) with no profile row.
    from framework import registry as reg
    run = reg.create_run(db, user_id=999999, workflow="resume_generation")
    assert fp.get_snapshot(db, run.id) is None
    events = reg.events_for_run(db, run.id)
    assert any(e.kind == "profile_snapshot_missing" for e in events)
