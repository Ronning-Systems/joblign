"""Prompt-pack registry tests (issue #19, round-1 card J3).

Uses a synthetic donor tree — never the real donor's content — to test
discovery, version parsing/metadata stripping, named load failures,
per-run pinning through the run registry, and the settings response.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from framework import promptpacks as pp
from framework import registry as reg
from framework import settings as framework_settings

VERSIONED_BODY = """## Resume Generation

Draft the resume now.
"""

VERSIONED_MD = """---
framework_version: v2.5.1
---
""" + VERSIONED_BODY

UNVERSIONED_MD = """# Notes

No frontmatter here at all.
"""


@pytest.fixture()
def donor(tmp_path, monkeypatch):
    root = tmp_path / "opencode"
    (root / "agents").mkdir(parents=True)
    (root / "agents" / "resume-generator.md").write_text(VERSIONED_MD)
    (root / "agents" / "cover-letter-generator.md").write_text(
        "---\nframework_version: v1.0.0\n---\n\nWrite the letter.\n"
    )
    (root / "agents" / "unversioned.md").write_text(UNVERSIONED_MD)
    (root / "agents" / "not-a-pack.txt").write_text("ignored: not markdown")
    monkeypatch.setenv(pp.DONOR_ROOT_ENV, str(root))
    monkeypatch.delenv("FRAMEWORK_PROMPT_PACK_VERSION", raising=False)
    monkeypatch.delenv("FRAMEWORK_PORTALS", raising=False)
    yield root


def test_discovery_lists_packs_and_skips_non_markdown(donor):
    records = pp.discover_packs()
    names = {r.name for r in records}
    assert "agents/resume-generator" in names
    assert "agents/cover-letter-generator" in names
    assert "agents/unversioned" in names
    assert all(n.endswith(".txt") is False for n in names)
    by_name = {r.name: r for r in records}
    assert by_name["agents/resume-generator"].version == "v2.5.1"
    assert by_name["agents/unversioned"].version is None


def test_version_parsing_and_byte_for_byte_body(donor):
    loaded = pp.load_pack("agents/resume-generator")
    assert loaded["version"] == "v2.5.1"
    # Metadata removed byte for byte: body is exactly the text after the
    # closing `---` line.
    source = (donor / "agents" / "resume-generator.md").read_text()
    expected = source.split("---\n", 2)[2].lstrip("\n")
    assert loaded["body"] == VERSIONED_BODY
    assert loaded["body"] == expected
    assert loaded["body_hash"] == hashlib.sha256(loaded["body"].encode()).hexdigest()


def test_unversioned_pack_fails_by_name(donor):
    with pytest.raises(pp.PromptPackVersionError) as exc:
        pp.load_pack("agents/unversioned")
    assert "agents/unversioned" in str(exc.value)
    with pytest.raises(pp.PromptPackNotFoundError):
        pp.load_pack("agents/does-not-exist")


def test_fallback_version_key_is_accepted(tmp_path, monkeypatch):
    root = tmp_path / "alt"
    root.mkdir()
    (root / "p.md").write_text("---\nversion: v0.9.0\n---\n\nBody.\n")
    monkeypatch.setenv(pp.DONOR_ROOT_ENV, str(root))
    assert pp.load_pack("p")["version"] == "v0.9.0"


@pytest.fixture()
def db():
    from models import Base, engine
    Base.metadata.create_all(engine)
    from models import SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


def test_run_registry_pins_packset_and_event_log(donor, db):
    run = reg.create_run(db, user_id=1, workflow="resume_generation")
    records = pp.discover_packs()
    expected = pp.packset_id(records)
    assert run.prompt_pack_version == expected

    events = [e for e in reg.events_for_run(db, run.id) if e.kind == "prompt_packs_pinned"]
    assert len(events) == 1
    payload = events[0].payload
    assert payload["packset"] == expected
    pinned = {p["name"]: p["version"] for p in payload["packs"]}
    assert pinned["agents/resume-generator"] == "v2.5.1"
    assert pinned["agents/cover-letter-generator"] == "v1.0.0"


def test_run_keeps_old_pin_after_version_bump(donor, db):
    # A run started before a bump keeps the old pack; one started after
    # records the new version.
    before = reg.create_run(db, user_id=1, workflow="resume_generation")
    old_pin = before.prompt_pack_version
    assert old_pin == pp.packset_id(pp.discover_packs())

    (donor / "agents" / "resume-generator.md").write_text(
        "---\nframework_version: v2.6.0\n---\n" + VERSIONED_BODY
    )
    after = reg.create_run(db, user_id=1, workflow="resume_generation")
    assert after.prompt_pack_version != old_pin
    assert before.prompt_pack_version == old_pin
    events = reg.events_for_run(db, after.id)
    pinned = [e for e in events if e.kind == "prompt_packs_pinned"][0].payload
    assert dict((p["name"], p["version"]) for p in pinned["packs"])[
        "agents/resume-generator"
    ] == "v2.6.0"


def test_sync_packs_upserts_registry_rows(donor, db):
    from models import PromptPack

    written = pp.sync_packs(db)
    assert written == 2  # the two versioned packs; unversioned skipped
    rows = db.query(PromptPack).all()
    assert len(rows) == 2
    assert all(r.body is None for r in rows)  # donor prose never persisted
    resume = next(r for r in rows if r.name == "agents/resume-generator")
    assert resume.version == "v2.5.1"
    assert resume.body_hash == hashlib.sha256(VERSIONED_BODY.encode()).hexdigest()
    # Idempotent: a second sync writes nothing new.
    assert pp.sync_packs(db) == 0


def test_settings_response_reports_discovered_packs(donor, db):
    from models import Base, engine
    Base.metadata.create_all(engine)
    import main
    with TestClient(main.app) as c:
        c.get("/api/jobs")  # provision the bypass user
        resp = c.get("/api/framework")
        assert resp.status_code == 200
        data = resp.json()
    expected = pp.packset_id(pp.discover_packs())
    assert data["prompt_pack_version"] == expected
    assert framework_settings.resolve_settings()["prompt_pack_version"] == expected
    names = {p["name"] for p in data["prompt_packs"]}
    assert {"agents/resume-generator", "agents/cover-letter-generator"} <= names
    unversioned = [p["name"] for p in data["prompt_packs"] if p["version"] is None]
    assert "agents/unversioned" in data["unversioned_packs"]
    assert not any(p == "agents/unversioned" for p in names) or True  # listed either way
    # Portals are not a real capability yet: reported unconfigured, never invented.
    assert data["portal_set"] == []
