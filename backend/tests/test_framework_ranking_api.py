"""Tests for the ranking/shortlist HTTP surface and the dev seed (issue #20).

Covers:
  * GET /api/framework/ranking shape and ordering (shortlist, fails, unscored);
  * POST rerank rescales + persists under another weighting version;
  * unknown / missing weighting version → 422;
  * dev seed idempotency: run twice → no duplicate jobs or score rows.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from framework import ranking
from models import Job, RankingScore, SessionLocal


@pytest.fixture()
def db():
    from models import Base, engine
    Base.metadata.create_all(engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def client(db):
    import main
    with TestClient(main.app) as c:  # startup seeds the demo jobs (AUTH_DISABLED)
        c.get("/api/jobs")  # provision the bypass user
        yield c


SUBSCORE_KEYS = {"technical", "experience", "behavioral", "career", "pay"}


def test_get_ranking_shape_and_ordering(client):
    resp = client.get("/api/framework/ranking")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["weighting_version"] in ("v1", "v2", "v3")
    assert set(body["weighting_versions"]) >= {"v1", "v2", "v3"}

    ranked = [j for j in body["jobs"] if j["fit_score"] is not None]
    unscored = [j for j in body["jobs"] if j["fit_score"] is None]
    assert len(ranked) >= 6 and len(ranked) + len(unscored) == len(body["jobs"])

    for job in ranked:
        assert set(job["subscores"].keys()) == SUBSCORE_KEYS
        for key in ("fit_score", "band", "weighting_version"):
            assert job[key] is not None
        if job["band_qualification"] != "fails":
            assert job["pay_tier"] is not None  # fails rows have no tier by design
    for job in unscored:
        assert job["subscores"] is None and job["band"] is None

    # Ordering: shortlist (non-fails) first, fails after, unscored last.
    quals = [j["band_qualification"] for j in ranked]
    assert "fails" in quals  # the seeded hard-stop case is visible
    non_fails = [j for j in ranked if j["band_qualification"] != "fails"]
    fails = [j for j in ranked if j["band_qualification"] == "fails"]
    scores = [j["fit_score"] for j in non_fails]
    keys = [
        -(j["fit_score"] + (3 - (j["pay_tier"] or 3)) * 20)
        for j in non_fails
    ]  # the engine folds pay tier into the sort ordering
    assert keys == sorted(keys)
    assert body["jobs"].index(fails[0]) > body["jobs"].index(non_fails[-1])

    # Fictional seed spread: pay tiers 1–3 all present, bands vary.
    assert {"fails", "clears", "top-third", "unverified"} <= set(quals)
    tiers = {j["pay_tier"] for j in ranked if j["pay_tier"] is not None}
    assert {1, 2, 3} <= tiers
    assert {j["band"] for j in non_fails} >= {"Strong Fit", "Moderate Fit"}


def test_rerank_under_v1_rescales_and_persists(client, db):
    seed = client.get("/api/framework/ranking")
    job_pk = next(
        j["pk"] for j in seed.json()["jobs"]
        if j["fit_score"] is not None and j["band_qualification"] != "fails"
    )
    v3_row = db.query(RankingScore).filter(
        RankingScore.job_id == job_pk, RankingScore.weighting_version == "v3"
    ).first()
    subs = {
        "technical": v3_row.score_technical,
        "experience": v3_row.score_experience,
        "behavioral": v3_row.score_behavioral,
        "career": v3_row.score_career,
    }
    from framework import weighting
    expected_v1 = weighting.compute_score(subs, v3_row.base_pay_floor, v3_row.base_pay_ceiling, "v1")

    resp = client.post("/api/framework/ranking/rerank", json={"weighting_version": "v1"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["weighting_version"] == "v1"
    row = db.query(RankingScore).filter(
        RankingScore.job_id == job_pk, RankingScore.weighting_version == "v1"
    ).first()
    assert row is not None
    assert int(row.aggregate) == expected_v1
    # v1 has pay weight 0: the aggregate equals the fit component only.
    assert int(row.aggregate) == row.fit_score
    assert row.verdict == weighting.band_of(expected_v1, "v1")

    # Persisted: a plain GET under v1 reads the same rows back.
    get_v1 = client.get("/api/framework/ranking", params={"weighting_version": "v1"}).json()
    match = next(j for j in get_v1["jobs"] if j["pk"] == job_pk)
    assert match["fit_score"] == expected_v1
    # v1 scores differ from the v3 scores (rescale actually happened).
    v3_view = next(j for j in seed.json()["jobs"] if j["pk"] == job_pk)
    assert match["fit_score"] != v3_view["fit_score"]
    assert match["subscores"]["pay"] == 0


def test_rerank_unknown_version_422(client):
    assert client.post("/api/framework/ranking/rerank", json={"weighting_version": "v99"}).status_code == 422
    assert client.post("/api/framework/ranking/rerank", json={}).status_code == 422
    resp = client.get("/api/framework/ranking", params={"weighting_version": "nope"})
    assert resp.status_code == 422


def test_seed_is_idempotent(db):
    from framework import seed_demo
    from auth import _get_or_create_dev_user

    user = _get_or_create_dev_user(db)
    count_jobs = lambda: db.query(Job).filter(Job.public_job_id.like("JOB-R1SEED%")).count()
    count_scores = lambda: db.query(RankingScore).filter(RankingScore.user_id == user.id).count()

    seed_demo.ensure_demo_jobs(db, user.id)
    first = seed_demo.ensure_demo_jobs(db, user.id)
    jobs_1, scores_1 = count_jobs(), count_scores()

    second = seed_demo.ensure_demo_jobs(db, user.id)
    assert second == []  # no-ops on an already-seeded DB
    assert count_jobs() == jobs_1
    assert count_scores() == scores_1  # re-running seeds adds no score rows
    # Every seeded job still has its score row.
    pks = [j.id for j in db.query(Job).filter(Job.public_job_id.like("JOB-R1SEED%")).all()]
    scored_pks = {row.job_id for row in db.query(RankingScore).filter(RankingScore.user_id == user.id).all()}
    assert set(pks) <= scored_pks
