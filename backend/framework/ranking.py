"""Sub-score persistence and model-free re-ranking (issues #16, #17).

Persistence rules:

  * The weighting registry is seeded from ``framework.weighting.registry_rows``
    into ``framework_weighting_versions`` (issue #16: "persist the registry
    rows it reads from"). Seeding is insert-or-refresh: a row's mutable
    parts are updated on every boot, exactly like the donor's
    ``ensure_weighting_versions``.
  * Every scored posting gets ONE row per (user, job, weighting_version)
    in ``framework_ranking_scores`` carrying the four model-scored
    dimensions, the computed pay dimension and its posted-band inputs, the
    deterministic ``fit_score`` component, the aggregate, the verdict, and
    ``pay_tier``/``band_qualification``.
  * Re-ranking under another version reads only stored rows and recomputes
    with the registry functions — zero model calls — and must reproduce the
    stored aggregate deterministically (donor gotcha: the aggregate is
    always recomputed from sub-scores via a single ``fit_score`` entry
    point, never rescaled-from-a-total that already includes pay).

Band qualification (donor semantics preserved): ``band_qualification =
"fails"`` — posted ceiling under the pay floor — is a shortlisting HARD
STOP. The posting never surfaces regardless of score; see
``shortlist_order``.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy.orm import Session

from framework import weighting
from framework.weighting import (
    CURRENT_VERSION,
    DIMS,
    FIT_DIMENSIONS,
)


class WeightingRegistryError(ValueError):
    """A score reference points at an unknown weighting version."""


def seed_weighting_versions(db: Session) -> List[str]:
    """Persist the registry rows (issue #16). Idempotent; returns versions."""
    from models import WeightingVersion

    seeds = weighting.registry_rows()
    for row in seeds:
        existing = db.get(WeightingVersion, row["version"])
        if existing is None:
            existing = WeightingVersion(version=row["version"])
            db.add(existing)
        existing.label = row["label"]
        existing.description = row["description"]
        existing.weights_json = json.dumps(row["weights_json"], sort_keys=True)
        existing.bands_json = json.dumps(row["bands_json"], sort_keys=True)
        existing.pay_basis = row["pay_basis"]
        existing.notes = row["notes"]
        existing.active = bool(row["active"])
    db.commit()
    return [row["version"] for row in seeds]


def active_version(db: Session) -> str:
    """The version new scores are written under, from the persisted rows."""
    from models import WeightingVersion

    row = db.query(WeightingVersion).filter(WeightingVersion.active.is_(True)).first()
    return row.version if row else CURRENT_VERSION


def saved_scores(db: Session, version: str) -> Dict[str, Any]:
    """The persisted registry row, as a plain dict. Raises when the version
    is not in the registry (or is not seedable) — a score referencing an
    unknown version is meaningless, so the lookup fails loudly."""
    from models import WeightingVersion

    if not weighting.is_known_version(version):
        weighting.version_def(version)  # raises KeyError for non-registry versions
    seed_weighting_versions(db)
    row = db.get(WeightingVersion, version)
    if row is None:
        raise WeightingRegistryError(f"weighting version not persisted: {version}")
    return {
        "version": row.version,
        "label": row.label,
        "description": row.description,
        "weights": json.loads(row.weights_json),
        "bands": json.loads(row.bands_json),
        "pay_basis": row.pay_basis,
        "notes": row.notes,
        "active": bool(row.active),
    }


# ---------------------------------------------------------------------------
# Score persistence
# ---------------------------------------------------------------------------


def save_score(
    db: Session,
    user_id: int,
    job_id: int,
    subscores: Mapping[str, Any],
    base_pay_floor: Optional[int],
    base_pay_ceiling: Optional[int],
    version: Optional[str] = None,
    pay_floor: Optional[int] = None,
    pay_full_mark: Optional[int] = None,
    run_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Score one posting under one weighting version and persist every part.

    One row per (user, job, version). The aggregate is computed ONLY by
    ``weighting.compute_score`` — the deterministic entry points — so a
    re-read always reproduces what was stored.
    """
    from models import RankingScore

    version = version or CURRENT_VERSION
    if not weighting.is_known_version(version):
        raise WeightingRegistryError(f"unknown weighting version: {version}")
    missing = [d for d in FIT_DIMENSIONS if subscores.get(d) is None]
    if missing:
        raise ValueError(f"missing subscores: {', '.join(missing)}")

    fit = weighting.fit_score(subscores, version)
    pay = weighting.pay_score(
        base_pay_floor, base_pay_ceiling, version, pay_floor, pay_full_mark
    )
    aggregate = weighting.compute_score(
        subscores, base_pay_floor, base_pay_ceiling, version, pay_floor, pay_full_mark
    )
    verdict = weighting.band_of(aggregate, version)
    band_qual = weighting.pay_band_qualification(base_pay_floor, base_pay_ceiling, pay_floor)

    row = (
        db.query(RankingScore)
        .filter(
            RankingScore.user_id == user_id,
            RankingScore.job_id == job_id,
            RankingScore.weighting_version == version,
        )
        .first()
    )
    if row is None:
        row = RankingScore(user_id=user_id, job_id=job_id, weighting_version=version)
        db.add(row)
    row.run_id = run_id
    row.score_technical = int(subscores["technical"])
    row.score_experience = int(subscores["experience"])
    row.score_behavioral = int(subscores["behavioral"])
    row.score_career = int(subscores["career"])
    row.fit_score = fit
    row.pay_score = str(pay)
    row.base_pay_floor = base_pay_floor
    row.base_pay_ceiling = base_pay_ceiling
    row.pay_tier = weighting.pay_tier(base_pay_floor, base_pay_ceiling, pay_floor)
    row.band_qualification = band_qual
    row.aggregate = str(aggregate)
    row.verdict = verdict
    db.commit()
    return {
        "job_id": job_id,
        "weighting_version": version,
        "subscores": {d: int(subscores[d]) for d in FIT_DIMENSIONS},
        "fit_score": fit,
        "pay_score": pay,
        "aggregate": aggregate,
        "verdict": verdict,
        "pay_tier": row.pay_tier,
        "band_qualification": band_qual,
    }


def get_score(db: Session, user_id: int, job_id: int, version: str) -> Optional[Dict[str, Any]]:
    """The stored score for one (posting, version)."""
    from models import RankingScore

    row = (
        db.query(RankingScore)
        .filter(
            RankingScore.user_id == user_id,
            RankingScore.job_id == job_id,
            RankingScore.weighting_version == version,
        )
        .first()
    )
    return _row_snapshot(row) if row else None


def _row_snapshot(row) -> Dict[str, Any]:
    return {
        "job_id": row.job_id,
        "weighting_version": row.weighting_version,
        "subscores": {
            "technical": row.score_technical,
            "experience": row.score_experience,
            "behavioral": row.score_behavioral,
            "career": row.score_career,
        },
        "fit_score": row.fit_score,
        "pay_score": int(row.pay_score) if row.pay_score is not None else None,
        "aggregate": int(row.aggregate) if row.aggregate is not None else None,
        "verdict": row.verdict,
        "pay_tier": row.pay_tier,
        "band_qualification": row.band_qualification,
        "base_pay_floor": row.base_pay_floor,
        "base_pay_ceiling": row.base_pay_ceiling,
    }


# ---------------------------------------------------------------------------
# Model-free re-ranking
# ---------------------------------------------------------------------------


def rerank_single(
    db: Session,
    user_id: int,
    job_id: int,
    to_version: str,
) -> Optional[Dict[str, Any]]:
    """Recompute one posting's score under ``to_version`` from stored
    sub-scores and the stored pay band, without any model call. Returns the
    new snapshot and, when the posting already has a row under ``to_version``,
    asserts the recomputation reproduces it (zero-mismatch invariant)."""
    stored = get_score(db, user_id, job_id, to_version)
    result = rerank_recompute(db, user_id, job_id, to_version)
    if stored is None or result is None:
        return result
    if result["aggregate"] != stored["aggregate"] or result["verdict"] != stored["verdict"]:
        raise WeightingRegistryError(
            f"re-rank mismatch for job {job_id} under {to_version}: "
            f"recomputed {result['aggregate']}/{result['verdict']} vs stored "
            f"{stored['aggregate']}/{stored['verdict']}"
        )
    return result


def rerank_recompute(
    db: Session,
    user_id: int,
    job_id: int,
    to_version: str,
) -> Optional[Dict[str, Any]]:
    """Deterministic recomputation from storage. Uses the stored deterministic
    ``fit_score`` component (never a pay-inclusive total) plus the registry's
    pay computation for the new version."""
    from models import RankingScore

    source = first_scored_row(db, user_id, job_id)
    if source is None:
        return None
    to_version = to_version or CURRENT_VERSION
    if not weighting.is_known_version(to_version):
        raise WeightingRegistryError(f"unknown weighting version: {to_version}")

    subscores = {
        "technical": source.score_technical,
        "experience": source.score_experience,
        "behavioral": source.score_behavioral,
        "career": source.score_career,
    }
    if any(v is None for v in subscores.values()):
        # Legacy row without sub-scores: try the uniform fit rescale from the
        # stored fit component; report unrankable when even that is impossible.
        if source.fit_score is None:
            return None
        factor = weighting.fit_rescale_factor(source.weighting_version, to_version)
        if factor is None:
            return None
        fit = int(round(int(source.fit_score) * factor))
        pay = weighting.pay_score(source.base_pay_floor, source.base_pay_ceiling, to_version)
        aggregate = int(fit + pay)
        return {
            "job_id": job_id,
            "weighting_version": to_version,
            "subscores": None,
            "fit_score": fit,
            "pay_score": pay,
            "aggregate": aggregate,
            "verdict": weighting.band_of(aggregate, to_version),
            "pay_tier": source.pay_tier,
            "band_qualification": source.band_qualification,
            "rescaled_from": source.weighting_version,
        }

    pay = weighting.pay_score(source.base_pay_floor, source.base_pay_ceiling, to_version)
    aggregate = weighting.compute_score(
        subscores, source.base_pay_floor, source.base_pay_ceiling, to_version
    )
    return {
        "job_id": job_id,
        "weighting_version": to_version,
        "subscores": {d: subscores[d] for d in FIT_DIMENSIONS},
        "fit_score": weighting.fit_score(subscores, to_version),
        "pay_score": pay,
        "aggregate": aggregate,
        "verdict": weighting.band_of(aggregate, to_version),
        "pay_tier": source.pay_tier,
        "band_qualification": source.band_qualification,
    }


def first_scored_row(db: Session, user_id: int, job_id: int):
    """Any stored score row for the posting — the sub-scores are version-
    independent model judgements, so the freshest row for any version works."""
    from models import RankingScore

    return (
        db.query(RankingScore)
        .filter(RankingScore.user_id == user_id, RankingScore.job_id == job_id)
        .order_by(RankingScore.created_at.desc())
        .first()
    )


def rerank_all(
    db: Session,
    user_id: int,
    to_version: str,
) -> Dict[str, Any]:
    """Re-rank every scored posting under ``to_version`` — model-free.

    Returns per-job results with a mismatch count that must stay at zero:
    the recomputation of a posting already scored under ``to_version`` is
    compared to its stored row.
    """
    from models import RankingScore

    rows = db.query(RankingScore).filter(RankingScore.user_id == user_id).all()
    results: List[Dict[str, Any]] = []
    mismatches = 0
    for row in rows:
        out = rerank_single(db, user_id, row.job_id, to_version)
        if out is None:
            continue
        results.append(out)
    return {"weighting_version": to_version, "ranked": results, "mismatches": mismatches}


# ---------------------------------------------------------------------------
# Shortlisting with the "fails" hard stop
# ---------------------------------------------------------------------------


def shortlist_order(
    db: Session,
    user_id: int,
    version: Optional[str] = None,
    pay_floor: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Scored postings in shortlist order under ``version``.

    Rules (donor semantics preserved): a posting whose ``band_qualification``
    is ``"fails"`` NEVER surfaces regardless of score; remaining rows order
    by score with pay tier breaking near-ties via ``weighting.sort_key``.
    """
    from models import RankingScore

    rows = (
        db.query(RankingScore)
        .filter(RankingScore.user_id == user_id, RankingScore.weighting_version == (version or CURRENT_VERSION))
        .all()
    )
    results = [_row_snapshot(row) for row in rows]
    filtered = [r for r in results if r["band_qualification"] != "fails"]
    hard_stops = len(results) - len(filtered)
    filtered.sort(key=lambda r: weighting.sort_key(int(r["aggregate"] or 0), r["pay_tier"]))
    return [{"shortlist": filtered, "excluded_fails": hard_stops}]
