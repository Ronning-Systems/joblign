"""Framework settings resolution and per-run pinning (issue #9).

Exposes what a behavior claim is attributable to: the active weighting
version, the prompt pack version, the framework version, and the
installed portal set, resolved identically for the settings surface and
for every run at start.
"""

from __future__ import annotations

import os
from typing import Optional

# Framework version of this foundation port. Not a semver of upstream
# job-o-tron (upstream sync is a later milestone); it pins which
# framework code is live.
FRAMEWORK_VERSION = "joblign-framework-0.1.0"

from framework import weighting as _weighting

# Weighting versions live in framework/weighting.py and are persisted to
# framework_weighting_versions by framework/ranking.seed_weighting_versions
# (issues #16/#17). The default pin is the registry's current version.
DEFAULT_WEIGHTING_VERSION = _weighting.CURRENT_VERSION

# Prompt packs are the job-o-tron donor's .opencode markdown, discovered
# by framework/promptpacks.py (issue #19). The default version is the
# packset id of the real discovered set; the env override stays for
# deterministic tests.
from framework import promptpacks as _promptpacks

pack_settings = _promptpacks.resolve_pack_settings()
# Module-level default captured at import for backward compatibility;
# resolve_settings re-resolves per call so tests can point
# JOBLIGN_PROMPT_PACK_ROOT at a synthetic tree.
DEFAULT_PROMPT_PACK_VERSION = pack_settings["prompt_pack_version"]


def installed_portal_set() -> list:
    """Portals recorded at boot so the choice is visible in settings
    instead of discovered at runtime. Portal ingestion is a later
    milestone; until adapters exist this is the empty registry."""
    raw = os.getenv("FRAMEWORK_PORTALS", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def resolve_settings(user_id: Optional[int] = None) -> dict:
    """Resolve the active framework settings for the calling user.

    Runs record these values at start; ``GET /api/framework`` returns
    the same resolution so the settings surface can never disagree with
    what a run actually pinned.
    """
    pack_settings = _promptpacks.resolve_pack_settings()
    return {
        "framework_version": os.getenv("FRAMEWORK_VERSION", FRAMEWORK_VERSION),
        "weighting_version": os.getenv("FRAMEWORK_WEIGHTING_VERSION", DEFAULT_WEIGHTING_VERSION),
        "prompt_pack_version": os.getenv(
            "FRAMEWORK_PROMPT_PACK_VERSION", pack_settings["prompt_pack_version"]
        ),
        "prompt_packs": pack_settings["prompt_packs"],
        "unversioned_packs": pack_settings["unversioned_packs"],
        "portal_set": installed_portal_set(),
    }
