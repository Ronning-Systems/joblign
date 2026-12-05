"""Idempotent dev seed for the ranking/shortlist surface (issue #20).

Active ONLY when ``AUTH_DISABLED`` is truthy — never in a deployed
environment. Creates a small set of FICTIONAL demo postings (no real
companies' real postings, no candidate facts) spread across score bands,
pay tiers 1–3, and one ``band_qualification: "fails"`` hard-stop case, then
scores every one through ``ranking.save_score`` so no model call is needed.

Idempotency: keyed on ``public_job_id``. A posting that already exists is
left completely alone — running the seed again must never re-score or
duplicate, because a re-rank under another weighting version may have
re-written that posting's stored row on purpose.
"""

from __future__ import annotations

from typing import Any, Dict, List

from sqlalchemy.orm import Session

PUBLIC_JOB_ID_PREFIX = "JOB-R1SEED"

# Fictional postings, distinct companies / titles / locations. Sub-scores
# cover the bands (Strong / Good / Moderate / Weak) and include one posting
# whose posted ceiling sits under the pay floor (hard stop). Pay tiers 1–3:
# 1 = band clears outright, 2 = only the ceiling does ("top-third"),
# 3 = no posted range ("unverified").
DEMO_JOBS: List[Dict[str, Any]] = [
    {
        "public_job_id": "JOB-R1SEED01",
        "company": "Acme Robotics",
        "position": "Senior Backend Engineer",
        "location": "Fremont, CA",
        "remote": "Hybrid",
        "salary_text": "$300,000 – $400,000",
        "pay_floor": 300_000,
        "pay_ceiling": 400_000,
        "subscores": {"technical": 88, "experience": 82, "behavioral": 75, "career": 80},
    },
    {
        "public_job_id": "JOB-R1SEED02",
        "company": "Bright Harbor Analytics",
        "position": "Data Platform Lead",
        "location": "Portland, OR",
        "remote": "Remote",
        "salary_text": "$260,000 – $320,000",
        "pay_floor": 260_000,
        "pay_ceiling": 320_000,
        "subscores": {"technical": 72, "experience": 66, "behavioral": 60, "career": 68},
    },
    {
        "public_job_id": "JOB-R1SEED03",
        "company": "Cedar Ridge Labs",
        "position": "ML Infrastructure Engineer",
        "location": "Austin, TX",
        "remote": "On-site",
        "salary_text": "$240,000 – $285,000",
        "pay_floor": 240_000,
        "pay_ceiling": 285_000,
        "subscores": {"technical": 55, "experience": 48, "behavioral": 44, "career": 50},
    },
    {
        "public_job_id": "JOB-R1SEED04",
        "company": "Dune Software Collective",
        "position": "Staff Engineer, Platform",
        "location": "Denver, CO",
        "remote": "Remote",
        "salary_text": "",
        "pay_floor": None,
        "pay_ceiling": None,
        "subscores": {"technical": 58, "experience": 55, "behavioral": 50, "career": 62},
    },
    {
        "public_job_id": "JOB-R1SEED05",
        "company": "Ember Works Studio",
        "position": "Full-Stack Engineer",
        "location": "Seattle, WA",
        "remote": "Hybrid",
        "salary_text": "$180,000 – $220,000",
        "pay_floor": 180_000,
        "pay_ceiling": 220_000,
        "subscores": {"technical": 82, "experience": 76, "behavioral": 70, "career": 72},
    },
    {
        "public_job_id": "JOB-R1SEED06",
        "company": "Foglight Systems",
        "position": "Reliability Engineer",
        "location": "Chicago, IL",
        "remote": "Remote",
        "salary_text": "$250,000 – $500,000",
        "pay_floor": 250_000,
        "pay_ceiling": 500_000,
        "subscores": {"technical": 90, "experience": 84, "behavioral": 72, "career": 78},
    },
]


def ensure_demo_jobs(db: Session, user_id: int) -> List[Dict[str, Any]]:
    """Create-and-score every demo posting that does not exist yet.

    Returns the demo postings that exist after the call (existing rows are
    reported, not rewritten). Never re-scores an already-present posting —
    that is what makes re-runs no-ops.
    """
    from models import Job

    existing = {
        row.public_job_id
        for row in db.query(Job).filter(Job.public_job_id.like(PUBLIC_JOB_ID_PREFIX + "%")).all()
    }

    from framework import ranking

    created: List[Dict[str, Any]] = []
    for spec in DEMO_JOBS:
        pjid = spec["public_job_id"]
        if pjid in existing:
            continue
        job = Job(
            public_job_id=pjid,
            company=spec["company"],
            position=spec["position"],
            location=spec["location"],
            remote=spec["remote"],
            salary=spec["salary_text"] or None,
            pay_range_min=spec["pay_floor"],
            pay_range_max=spec["pay_ceiling"],
            pay_currency="USD",
            pay_period="annual",
            source_type="seed",
            job_description_parsed=(
                f"Fictional demo posting from the issue #20 seed: "
                f"{spec['position']} at {spec['company']}."
            ),
            user_id=user_id,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        ranking.save_score(
            db,
            user_id,
            job.id,
            spec["subscores"],
            spec["pay_floor"],
            spec["pay_ceiling"],
        )
        created.append({"public_job_id": pjid, "job_pk": job.id})
    return created
