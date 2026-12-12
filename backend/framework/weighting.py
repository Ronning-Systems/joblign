"""Versioned weighting registry and the pay dimension (issues #16, #17).

Ported natively from the donor policy (job-o-tron ``tools/weighting.py``);
no donor code is imported. The policy decisions:

  * The score is one number the user looks at, so the weights are explicit,
    every score records the ``weighting_version`` that produced it, and the
    **sub-scores** — not just the aggregate — are what gets stored. That is
    what makes re-ranking under another version model-free.
  * Pay is computed from the posted band, never judged by the model, with a
    **hard zero** below the pay floor and no partial credit. Unverified pay
    also scores 0 — the distinction lives in ``pay_tier``/verdict fields,
    not the score.
  * ``fit_score(subscores)`` is deterministic: the same sub-scores under the
    same version always produce the same integer. Nothing else may compute
    the fit aggregate, so a re-rank always reproduces itself exactly.

Per-user parameterization: the pay floor (and full-mark ceiling of the ramp)
are configurable settings defaults, expressed as generic market policy —
never a specific person's number. All scoring functions take them explicitly.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

# ---------------------------------------------------------------------------
# Generic market-policy defaults for the pay ramp. Configurable per user via
# framework settings (pay_floor / pay_full_mark), not hardcoded identities.
# ---------------------------------------------------------------------------
DEFAULT_PAY_FLOOR = 250_000
DEFAULT_PAY_FULL_MARK = 500_000

# The fit dimensions, in scoring order. Weights differ per version; names are
# stable across the registry.
FIT_DIMENSIONS = ("technical", "experience", "behavioral", "career")

DIMS = FIT_DIMENSIONS

# Ordered oldest to newest. ``previous_version`` walks it; the persisted
# registry table is seeded from it in this order.
WEIGHTING_VERSIONS: Dict[str, Dict[str, Any]] = {
    "v1": {
        "label": "Fit only",
        "description": (
            "Technical 30 / Experience 25 / Behavioral 15 / Career 30. "
            "Compensation was a pass/fail gate and contributed no points."
        ),
        "weights": {"technical": 30, "experience": 25, "behavioral": 15, "career": 30, "pay": 0},
        "bands": {"Strong Fit": 75, "Good Fit": 60, "Moderate Fit": 45, "Weak Fit": 30},
        "pay_basis": "ceiling",
        "notes": (
            "The original fit-only score. Kept so any posting scored under "
            "it can still be re-ranked and compared."
        ),
    },
    "v2": {
        "label": "Fit + compensation (floor-driven ramp)",
        "description": (
            "Technical 24 / Experience 20 / Behavioral 12 / Career 24 / Pay 20. "
            "The fit dimensions keep their relative proportions rescaled to 80 "
            "points; pay adds 20 with a hard edge at the pay floor. The pay "
            "ramp is driven by the posted base FLOOR — the money the employer "
            "is offering."
        ),
        "weights": {"technical": 24, "experience": 20, "behavioral": 12, "career": 24, "pay": 20},
        "bands": {"Strong Fit": 75, "Good Fit": 60, "Moderate Fit": 45, "Weak Fit": 30},
        "pay_basis": "floor",
        "notes": (
            "Superseded by v3. The floor-driven ramp gave roles whose posted "
            "band only stretched past the floor 2 of 20 pay points, which "
            "held strong-floor roles off the shortlist. Retained so any "
            "posting scored under it can still be re-ranked and compared."
        ),
    },
    "v3": {
        "label": "Fit + compensation (ceiling-driven ramp)",
        "description": (
            "Technical 24 / Experience 20 / Behavioral 12 / Career 24 / Pay 20. "
            "Same weights as v2, but the pay ramp is driven by the posted base "
            "CEILING — the top of the employer's range."
        ),
        "weights": {"technical": 24, "experience": 20, "behavioral": 12, "career": 24, "pay": 20},
        "bands": {"Strong Fit": 75, "Good Fit": 60, "Moderate Fit": 45, "Weak Fit": 30},
        "pay_basis": "ceiling",
        "notes": (
            "Current version. A role's posted range is a negotiation bracket, "
            "and its top is what a senior candidate can reach, so the ramp "
            "runs on the ceiling: a band whose ceiling sits well above the "
            "floor earns real pay credit instead of the minimum."
        ),
    },
}

CURRENT_VERSION = "v3"

# Weighting versions understood by the framework settings pin.
KNOWN_VERSIONS: Tuple[str, ...] = tuple(WEIGHTING_VERSIONS.keys())


def version_def(version: str) -> Dict[str, Any]:
    if version not in WEIGHTING_VERSIONS:
        raise KeyError(f"unknown weighting version: {version}")
    return WEIGHTING_VERSIONS[version]


def is_known_version(version: Optional[str]) -> bool:
    return isinstance(version, str) and version in WEIGHTING_VERSIONS


def previous_version(version: Optional[str] = None) -> str:
    """The version before ``version`` in the registry; v1 when at the start."""
    target = version or CURRENT_VERSION
    order = list(WEIGHTING_VERSIONS.keys())
    if target not in order:
        return order[0]
    i = order.index(target)
    return order[i - 1] if i > 0 else order[0]


# ---------------------------------------------------------------------------
# The pay dimension. Computed from the posted band, parameterized by the
# user's pay floor — a change of floor is settings, not code.
# ---------------------------------------------------------------------------


def _pay_params(version: str, pay_floor: Optional[int], pay_full_mark: Optional[int]) -> Tuple[int, int, int]:
    defn = version_def(version)
    weight = int(defn["weights"].get("pay", 0))
    floor = int(pay_floor if pay_floor is not None else DEFAULT_PAY_FLOOR)
    full = int(pay_full_mark if pay_full_mark is not None else DEFAULT_PAY_FULL_MARK)
    return weight, floor, full


def pay_score(
    floor: Optional[int],
    ceiling: Optional[int],
    version: str = CURRENT_VERSION,
    pay_floor: Optional[int] = None,
    pay_full_mark: Optional[int] = None,
) -> int:
    """The pay sub-score, 0 to the version's pay weight; deterministic.

    None posted range scores 0, as does any band that does not clear the
    floor (hard edge, no partial credit). Above the floor the score ramps
    linearly to full marks — full marks reached when the driver value hits
    ``pay_full_mark``. The ramp driver is the posted base FLOOR or CEILING
    per the version's ``pay_basis`` (v3: ceiling).
    """
    weight, pay_floor_, full_mark = _pay_params(version, pay_floor, pay_full_mark)
    if weight <= 0:
        return 0
    basis = version_def(version).get("pay_basis", "floor")
    if basis == "ceiling":
        if ceiling is None or ceiling < pay_floor_:
            return 0
        driver = ceiling
    else:
        if floor is None or ceiling is None or floor < pay_floor_:
            return 0
        driver = floor
    if full_mark <= pay_floor_:
        return weight
    points = (driver - pay_floor_) * weight / (full_mark - pay_floor_)
    return int(min(weight, max(0, round(points))))


def pay_band_qualification(
    floor: Optional[int],
    ceiling: Optional[int],
    pay_floor: Optional[int] = None,
) -> str:
    """The fact about a posted band vs the pay floor.

    ``"fails"`` is a hard stop for shortlisting: a role whose posted ceiling
    is under the floor never surfaces, regardless of score.
    """
    pf = int(pay_floor if pay_floor is not None else DEFAULT_PAY_FLOOR)
    if ceiling is None:
        return "unverified"
    if ceiling < pf:
        return "fails"
    if floor is not None and floor >= pf:
        return "clears"
    return "top-third"


def pay_tier(
    floor: Optional[int],
    ceiling: Optional[int],
    pay_floor: Optional[int] = None,
) -> Optional[int]:
    """The ordering derived from the band. 1 = band qualifies outright,
    2 = only the top third does, 3 = no posted range. None when the band
    fails outright — the role is excluded, not deprioritized."""
    band = pay_band_qualification(floor, ceiling, pay_floor)
    return {"clears": 1, "top-third": 2, "unverified": 3}.get(band)


# ---------------------------------------------------------------------------
# Fit and aggregate scoring — the deterministic core.
# ---------------------------------------------------------------------------


def fit_score(subscores: Mapping[str, Any], version: str = CURRENT_VERSION) -> int:
    """The fit-only weighted total under one weighting version. Deterministic.

    The four judged dimensions, without pay — stored separately so a re-rank
    to another version always starts from the fit component; rescaling a
    total that already includes pay would compound the factor.

    This is the ONLY place the fit aggregate is computed (donor gotcha: the
    donor's apply step forgot to write the fit total and had to derive it
    later from the sub-scores — here the entry point is single and total).
    """
    if not is_known_version(version):
        raise KeyError(f"unknown weighting version: {version}")
    weights = version_def(version)["weights"]
    total = 0.0
    for dim in FIT_DIMENSIONS:
        value = subscores.get(dim)
        if not isinstance(value, (int, float)):
            raise ValueError(f"missing or non-numeric score '{dim}'")
        total += float(value) * float(weights.get(dim, 0)) / 100.0
    return int(total + 0.5)


def fit_rescale_factor(from_version: str, to_version: str) -> Optional[float]:
    """Factor mapping a fit score between versions when every fit dimension
    changed by the same ratio (v1→v2/v3 is exactly 0.8). None when the ratio
    is not uniform — re-ranking such roles needs their stored sub-scores."""
    a = version_def(from_version)["weights"]
    b = version_def(to_version)["weights"]
    ratios = set()
    for dim in FIT_DIMENSIONS:
        if a.get(dim) and b.get(dim):
            ratios.add(round(b[dim] / a[dim], 6))
    if len(ratios) != 1:
        return None
    return ratios.pop()


def compute_score(
    subscores: Mapping[str, Any],
    floor: Optional[int] = None,
    ceiling: Optional[int] = None,
    version: str = CURRENT_VERSION,
    pay_floor: Optional[int] = None,
    pay_full_mark: Optional[int] = None,
) -> int:
    """The overall 0–100 score under one weighting version. Deterministic.

    ``subscores`` holds the four fit dimensions (0–100 each). Pay is
    computed here from the posted band, because it is a fact about the
    posting rather than a judgement.
    """
    defn = version_def(version)
    total = float(fit_score(subscores, version))
    if defn["weights"].get("pay"):
        total += pay_score(floor, ceiling, version, pay_floor, pay_full_mark)
    return int(total + 0.5)


def score_with_fallback(
    subscores: Optional[Mapping[str, Any]],
    fit_total: Optional[int],
    floor: Optional[int],
    ceiling: Optional[int],
    from_version: str,
    to_version: str,
) -> Optional[int]:
    """Score under ``to_version``, preferring stored sub-scores and falling
    back to the uniform fit rescale when they are absent. ``fit_total`` must
    be the fit-only total under ``from_version`` — never the overall score.
    None when neither path is available (reported unrankable, not guessed)."""
    if subscores and all(isinstance(subscores.get(d), (int, float)) for d in FIT_DIMENSIONS):
        return compute_score(subscores, floor, ceiling, version=to_version)
    factor = fit_rescale_factor(from_version, to_version)
    if factor is None or fit_total is None:
        return None
    base = int(round(int(fit_total) * factor))
    if version_def(to_version)["weights"].get("pay"):
        base += pay_score(floor, ceiling, to_version)
    return base


def band_of(score: int, version: str = CURRENT_VERSION) -> str:
    bands = version_def(version)["bands"]
    for floor_ in sorted(bands.values(), reverse=True):
        if score >= floor_:
            for name, value in bands.items():
                if value == floor_:
                    return name
    return "Poor Fit"


def sort_key(score: int, tier: Optional[int]) -> Tuple[int, int]:
    """Total-order sort key: score first, pay tier breaking near-ties
    (transitively — tier is folded into an additive band, not a pairwise
    rule, which is not transitive). A missing tier is treated as tier 3
    (unverified), never optimistically as tier 1."""
    t = 3 if tier is None else int(tier)
    return (-(score + (3 - t) * 20), t, -score)


def list_versions() -> List[str]:
    """The registry version ids, ordered oldest to newest — the allowed
    values for a weighting_version reference."""
    return list(WEIGHTING_VERSIONS)


def registry_rows() -> List[Dict[str, Any]]:
    """The registry as persistence-ready rows (no raw SQL here; the caller
    writes them through the storage layer)."""
    rows = []
    for version in WEIGHTING_VERSIONS:
        defn = version_def(version)
        rows.append(
            {
                "version": version,
                "label": defn["label"],
                "description": defn["description"],
                "weights_json": defn["weights"],
                "bands_json": defn["bands"],
                "pay_basis": defn["pay_basis"],
                "notes": defn["notes"],
                "active": version == CURRENT_VERSION,
            }
        )
    return rows
