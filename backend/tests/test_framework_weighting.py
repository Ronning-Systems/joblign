"""Tests for the versioned weighting registry and sub-score persistence
(issues #16, #17).

Covers:
  * score determinism: identical inputs → identical outputs, twice;
  * version switching / rescaling: v1→v3 fit rescale, model-free re-rank
    reproducing stored aggregates with zero mismatches;
  * persistence: registry rows seeded and read back, score rows written and
    read back (fit component, pay dimension, verdict, weighting version);
  * pay semantics: hard zero below the floor, ceiling- vs floor-driven ramp,
    per-user floor parameterization;
  * hard stop: ``band_qualification = 'fails'`` postings never shortlist.
"""

from __future__ import annotations

import pytest

from framework import ranking, weighting


SUB = {"technical": 80, "experience": 70, "behavioral": 60, "career": 75}


# ---------------------------------------------------------------------------
# Determinism (pure functions — no DB)
# ---------------------------------------------------------------------------


def test_fit_score_is_deterministic():
    a = weighting.fit_score(SUB, "v3")
    b = weighting.fit_score(SUB, "v3")
    assert a == b and isinstance(a, int)
    # 80*24/100 + 70*20/100 + 60*12/100 + 75*24/100 = 58.4 → 58
    assert a == 58


def test_compute_score_is_deterministic():
    first = (weighting.compute_score(SUB, 280000, 420000, "v3"),
             weighting.band_of(weighting.compute_score(SUB, 280000, 420000, "v3"), "v3"))
    second = (weighting.compute_score(SUB, 280000, 420000, "v3"),
              weighting.band_of(weighting.compute_score(SUB, 280000, 420000, "v3"), "v3"))
    assert first == second == (72, "Good Fit")  # 58 fit + 14 pay (ceiling 420k)


# ---------------------------------------------------------------------------
# Pay dimension semantics
# ---------------------------------------------------------------------------


def test_pay_hard_zero_below_floor():
    assert weighting.pay_score(200000, 240000, "v3") == 0
    assert weighting.pay_score(None, None, "v3") == 0
    # v3's ramp driver is the CEILING: a band straddling the floor earns
    # (260k-250k)/250k*20 = 0.8 → 1 point of credit, not zero — the hard
    # zero applies to the driver value. Under v2 (floor basis) the same
    # band earns 0, because its floor does not clear.
    assert weighting.pay_score(230000, 260000, "v3") == 1
    assert weighting.pay_score(230000, 260000, "v2") == 0


def test_pay_v3_ceiling_vs_v2_floor_ramp():
    assert weighting.pay_score(280000, 400000, "v3") == 12   # ceiling-driven
    assert weighting.pay_score(280000, 500000, "v3") == 20
    assert weighting.pay_score(280000, 400000, "v2") == 2    # floor-driven (2.4 → 2)
    assert weighting.pay_score(280000, 500000, "v2") == 2    # still the floor: 2.4 → 2
    assert weighting.pay_score(500000, 500000, "v2") == 20   # full mark at floor=full mark


def test_pay_score_zero_for_v1():
    assert weighting.pay_score(300000, 600000, "v1") == 0


def test_pay_band_qualification_and_tier():
    assert weighting.pay_band_qualification(200000, 240000) == "fails"
    assert weighting.pay_band_qualification(250000, 400000) == "clears"
    assert weighting.pay_band_qualification(200000, 400000) == "top-third"
    assert weighting.pay_band_qualification(None, None) == "unverified"
    # "fails" carries no tier: excluded, not deprioritized
    assert weighting.pay_tier(200000, 240000) is None
    assert weighting.pay_tier(250000, 400000) == 1
    assert weighting.pay_tier(200000, 400000) == 2
    assert weighting.pay_tier(None, None) == 3


def test_per_user_floor_parameterization():
    # The floor is a configurable setting, not a constant: a lower floor
    # earns more credit under the same posted band.
    tight = weighting.pay_score(280000, 400000, "v3", pay_floor=250000)
    loose = weighting.pay_score(280000, 400000, "v3", pay_floor=200000)
    assert tight == 12 and loose > tight


# ---------------------------------------------------------------------------
# Version switching / rescaling
# ---------------------------------------------------------------------------


def test_rescale_factor_v1_to_v3_is_uniform():
    assert weighting.fit_rescale_factor("v1", "v3") == pytest.approx(0.8)
    assert weighting.fit_rescale_factor("v2", "v3") == pytest.approx(1.0)


def test_fit_rescale_is_fit_only():
    # fit-only total rescales exactly (73 * 0.8 = 58.4 → 58); feeding a
    # pay-inclusive total would compound the factor
    fit_v1 = weighting.fit_score(SUB, "v1")
    assert fit_v1 == 73
    assert round(fit_v1 * 0.8) == weighting.fit_score(SUB, "v3") == 58


def test_score_with_fallback_matches_direct():
    direct = weighting.compute_score(SUB, 280000, 400000, "v3")
    fallback = weighting.score_with_fallback(
        None, weighting.fit_score(SUB, "v1"), 280000, 400000, "v1", "v3"
    )
    assert fallback == direct == 70


def test_unknown_version_is_rejected():
    with pytest.raises(KeyError):
        weighting.fit_score(SUB, "v9")
    with pytest.raises(KeyError):
        weighting.compute_score(SUB, 280000, 400000, "nope")
    assert not weighting.is_known_version("v9")
    assert weighting.previous_version("v3") == "v2"
    assert weighting.previous_version("v1") == "v1"


# ---------------------------------------------------------------------------
# Persistence (isolated SQLite DB per conftest)
# ---------------------------------------------------------------------------

pytestmark = pytest.mark.usefixtures("app_db")


@pytest.fixture(scope="module")
def app_db():
    from models import Base, engine

    Base.metadata.create_all(engine)
    yield


def test_registry_rows_persist_and_read_back():
    from models import SessionLocal

    db = SessionLocal()
    try:
        versions = ranking.seed_weighting_versions(db)
        assert versions == ["v1", "v2", "v3"]
        # idempotent reseed
        assert ranking.seed_weighting_versions(db) == versions
        row = ranking.saved_scores(db, "v3")
        assert row["weights"] == weighting.version_def("v3")["weights"]
        assert row["active"] is True and row["weights"]["pay"] == 20
        assert ranking.active_version(db) == "v3"
        with pytest.raises((KeyError, ranking.WeightingRegistryError)):
            ranking.saved_scores(db, "v9")
    finally:
        db.close()


def test_score_persistence_readback():
    from models import SessionLocal

    db = SessionLocal()
    try:
        ranking.seed_weighting_versions(db)
        snap = ranking.save_score(
            db, user_id=909, job_id=10, subscores=SUB,
            base_pay_floor=280000, base_pay_ceiling=400000, version="v3", run_id=7,
        )
        assert snap["fit_score"] == 58
        assert snap["pay_score"] == 12
        assert snap["aggregate"] == 70
        assert snap["verdict"] == "Good Fit"
        assert snap["band_qualification"] == "clears"   # floor 280k ≥ 250k
        assert snap["pay_tier"] == 1

        back = ranking.get_score(db, user_id=909, job_id=10, version="v3")
        assert back["subscores"] == SUB
        assert back["fit_score"] == 58
        assert back["aggregate"] == 70
        assert back["verdict"] == "Good Fit"
    finally:
        db.close()


def test_score_write_is_deterministic():
    from models import SessionLocal

    db = SessionLocal()
    try:
        ranking.seed_weighting_versions(db)
        a = ranking.save_score(db, 909, 20, SUB, 280000, 400000, "v3")
        b = ranking.save_score(db, 909, 20, SUB, 280000, 400000, "v3")
        assert a["aggregate"] == b["aggregate"] == 70
        assert a["fit_score"] == b["fit_score"] == 58
    finally:
        db.close()


def test_missing_subscore_rejected():
    from models import SessionLocal

    db = SessionLocal()
    try:
        with pytest.raises(ValueError):
            ranking.save_score(db, 909, 30, {"technical": 80}, 280000, 400000, "v3")
    finally:
        db.close()


def test_model_free_rerank_reproduces_stored_verdict():
    from models import SessionLocal

    db = SessionLocal()
    try:
        ranking.seed_weighting_versions(db)
        ranking.save_score(db, 909, 10, SUB, 280000, 400000, "v3")
        out = ranking.rerank_all(db, 909, "v1")
        assert out["mismatches"] == 0
        v1 = [r for r in out["ranked"] if r["weighting_version"] == "v1"]
        # v1 fit-only: same sub-scores, fit weights 30/25/15/30
        direct = weighting.compute_score(SUB, 280000, 400000, "v1")
        assert v1 and v1[0]["aggregate"] == direct
        # deterministic: rerunning produces identical data
        again = ranking.rerank_all(db, 909, "v1")
        assert again["ranked"] == out["ranked"]
    finally:
        db.close()


def test_rerank_matches_direct_computation():
    from models import SessionLocal

    db = SessionLocal()
    try:
        ranking.seed_weighting_versions(db)
        ranking.save_score(db, 909, 10, SUB, 200000, 240000, "v3")
        out = ranking.rerank_all(db, 909, "v2")["ranked"]
        direct = weighting.compute_score(SUB, 200000, 240000, "v2")
        assert out and out[0]["aggregate"] == direct
        # hard edge survives the switch: band below floor contributes nothing
        assert out[0]["pay_score"] == 0
    finally:
        db.close()


def test_shortlist_hard_stop_fails_band():
    from models import SessionLocal

    db = SessionLocal()
    try:
        ranking.seed_weighting_versions(db)
        # identical sub-scores, different bands → different tiers decide order
        ranking.save_score(db, 5, 10, SUB, 200000, 240000, "v3")   # fails — hard stop
        ranking.save_score(db, 5, 11, SUB, 260000, 300000, "v3")   # clears
        ranking.save_score(db, 5, 12, SUB, 220000, 380000, "v3")   # top-third
        out = ranking.shortlist_order(db, 5, "v3")[0]
        ids = [r["job_id"] for r in out["shortlist"]]
        assert 10 not in ids           # never surfaces regardless of score
        assert out["excluded_fails"] == 1
        assert ids[0] == 11            # tier 1 outranks identical-score tier 2
        assert ids[1] == 12
    finally:
        db.close()


def test_rerank_legacy_row_rescale_fallback():
    """A row without sub-scores is re-ranked via the uniform fit rescale —
    never fabricated from a pay-inclusive total."""
    from models import RankingScore, SessionLocal

    db = SessionLocal()
    try:
        ranking.seed_weighting_versions(db)
        db.add(RankingScore(
            user_id=2, job_id=10, weighting_version="v1",
            aggregate="50", verdict="Moderate Fit", fit_score=50,
            base_pay_floor=250000, base_pay_ceiling=350000,
        ))
        db.commit()
        out = ranking.rerank_all(db, 2, "v3")["ranked"]
        assert out and out[0]["weighting_version"] == "v3"
        assert out[0]["fit_score"] == 40        # 50 * 0.8, exact
        assert out[0]["pay_score"] == 8          # v3 ceiling ramp: (350k-250k)/250k*20
        assert out[0]["aggregate"] == 48
        # no sub-scores available in this path
        assert out[0]["subscores"] is None
    finally:
        db.close()


def test_rerank_unrankable_row_returns_none():
    from models import RankingScore, SessionLocal

    db = SessionLocal()
    try:
        ranking.seed_weighting_versions(db)
        # no fit component, no sub-scores → unrankable, reported not guessed
        db.add(RankingScore(user_id=3, job_id=10, weighting_version="v1", aggregate="50", verdict="Moderate Fit"))
        db.commit()
        out = ranking.rerank_all(db, 3, "v3")["ranked"]
        assert out == []
    finally:
        db.close()
