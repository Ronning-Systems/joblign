"""Prompt-pack registry (issue #19, round-1 card J3).

LLM behavior is driven by the job-o-tron donor repo's
``.opencode/**/*.md`` files, loaded as versioned prompt packs and
pinned per run. The donor is READ-ONLY: the loader reads file text and
records name + version + body hash. Donor prose is never copied into
this repository, this repo's code, or its database (``body`` is left
NULL on the ``framework_prompt_packs`` row; the file is re-read at use
time so a hash can always be re-verified against the donor).

A pack is one markdown file. Version metadata is a leading YAML
frontmatter block carrying ``framework_version`` (``version`` accepted
as a fallback key). A file with no version marker is discovered as
unversioned and any attempt to load it raises ``PromptPackVersionError``
— a named failure, per issue #19.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The donor tree, overridable so tests can point at a synthetic tree.
DEFAULT_DONOR_ROOT = os.path.expanduser("~/Ronning-Systems/job-o-tron/.opencode")
DONOR_ROOT_ENV = "JOBLIGN_PROMPT_PACK_ROOT"

VERSION_KEYS = ("framework_version", "version")


class PromptPackError(RuntimeError):
    """Base error for the prompt-pack loader."""


class PromptPackVersionError(PromptPackError):
    """A pack was loaded that carries no version marker (issue #19)."""


class PromptPackNotFoundError(PromptPackError):
    """No pack with the requested name exists in the discoverable set."""


@dataclass(frozen=True)
class PackRecord:
    """What the registry records about one pack file. No prose."""

    name: str                 # relative path without the .md suffix, e.g. "skills/job-application-assistant/04-job-evaluation"
    version: Optional[str]    # None when the file has no version marker
    body_hash: str            # sha256 of the metadata-stripped body
    file_path: str            # absolute donor path (read-only reference)

    def public_view(self) -> dict:
        return {"name": self.name, "version": self.version, "body_hash": self.body_hash[:12]}


def donor_root() -> Path:
    return Path(os.getenv(DONOR_ROOT_ENV, DEFAULT_DONOR_ROOT))


def split_frontmatter(text: str) -> tuple:
    """Split a markdown file into (frontmatter_dict_or_None, body).

    The body is the file content with the metadata block removed,
    byte for byte: everything after the closing ``---`` line, keeping
    the original line endings. Files with no leading frontmatter return
    (None, original_text).
    """
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip("\r\n") != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].strip("\r\n") == "---":
            header = "".join(lines[1:i])
            body = "".join(lines[i + 1 :])
            meta = _parse_yaml(header)
            return meta, body
    # Unclosed frontmatter block: treat the whole file as unversioned body.
    return None, text


def _parse_yaml(header: str) -> Optional[dict]:
    try:
        import yaml
    except ImportError:  # pragma: no cover - pyyaml is a hard dep in the venv
        return None
    try:
        data = yaml.safe_load(header) or {}
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else None


def _record_for(path: Path, root: Path) -> PackRecord:
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = split_frontmatter(text)
    version = None
    if meta:
        for key in VERSION_KEYS:
            value = meta.get(key)
            if value is not None:
                version = str(value)
                break
    return PackRecord(
        name=path.relative_to(root).with_suffix("").as_posix(),
        version=version,
        body_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        file_path=str(path),
    )


def _pack_files(root: Path) -> List[Path]:
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*.md") if p.is_file())


# Cache keyed by the donor root's identity; discovery cost is a few
# dozen file reads and must stay identical for the settings surface and
# every run pin within a process lifetime.
_CACHE: Dict[str, List[PackRecord]] = {}


def discover_packs(root: Optional[str] = None) -> List[PackRecord]:
    """Discover every markdown pack in the donor tree (read-only)."""
    root_str = str(root) if root else str(donor_root())
    cache_path = Path(root_str)
    if cache_path.exists():
        # Newest mtime anywhere in the tree: a nested file edit must
        # invalidate discovery, not just a change to the root directory.
        newest = max((p.stat().st_mtime for p in _pack_files(cache_path)), default=0)
    else:
        newest = 0
    key = f"{root_str}|{newest}"
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    records = [_record_for(p, cache_path) for p in _pack_files(cache_path)]
    _CACHE.clear()
    _CACHE[key] = records
    return records


def get_pack(name: str, root: Optional[str] = None) -> PackRecord:
    """Look one pack up by name, or raise a named error."""
    for record in discover_packs(root):
        if record.name == name:
            return record
    raise PromptPackNotFoundError(f"prompt pack not found: {name!r}")


def load_pack(name: str, root: Optional[str] = None) -> dict:
    """Load a pack: validated record plus the metadata-stripped body.

    Raises ``PromptPackVersionError`` (by name) when the pack carries no
    version marker, and ``PromptPackNotFoundError`` for unknown names.
    The prompt text handed to a model is ``record["body"]`` — the file
    body with its metadata removed, byte for byte.
    """
    record = get_pack(name, root)
    if record.version is None:
        raise PromptPackVersionError(f"prompt pack {record.name!r} has no version marker")
    text = Path(record.file_path).read_text(encoding="utf-8", errors="replace")
    _, body = split_frontmatter(text)
    return {
        "name": record.name,
        "version": record.version,
        "body_hash": record.body_hash,
        "body": body,
    }


def packset_id(records: List[PackRecord]) -> str:
    """Deterministic identifier for a set of packs.

    Changes whenever any pack version or body changes, so two runs under
    the same name can never silently use different text without the pin
    saying so.
    """
    canonical = ";".join(sorted(f"{r.name}@{r.version}:{r.body_hash}" for r in records))
    return "packset-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def resolve_pack_settings(root: Optional[str] = None) -> dict:
    """The pack portion of framework settings: the packset id and the
    discovered pack list (name/version/hash only — no donor prose)."""
    records = discover_packs(root)
    return {
        "prompt_pack_version": packset_id(records),
        "prompt_packs": [r.public_view() for r in records],
        "unversioned_packs": [r.name for r in records if r.version is None],
    }


# --- Storage wiring (framework tables) -------------------------------------

def sync_packs(db, records: Optional[List[PackRecord]] = None) -> int:
    """Upsert discovered packs into ``framework_prompt_packs``.

    Records name, version, and body hash only. ``body`` stays NULL:
    the donor's prose is never copied into this repository's storage.
    """
    from models import PromptPack

    if records is None:
        records = discover_packs()
    written = 0
    for record in records:
        if record.version is None:
            continue  # unversioned files cannot be a pinned registry row
        row = (
            db.query(PromptPack)
            .filter(PromptPack.name == record.name, PromptPack.version == record.version)
            .first()
        )
        if row is None:
            row = PromptPack(name=record.name, version=record.version, body_hash=record.body_hash, body=None)
            db.add(row)
            written += 1
        elif row.body_hash != record.body_hash:
            row.body_hash = record.body_hash  # a bump rewrote the file under an old version
            written += 1
    db.commit()
    return written


def pin_packs_for_run(db, run) -> str:
    """Pin the resolved pack set onto a run (per-run record, issue #19).

    Writes the packset id onto ``framework_runs.prompt_pack_version`` and
    appends a ``prompt_packs_pinned`` event carrying the per-pack map, so
    a run keeps the versions it used even after the donor tree moves on.
    Returns the packset id.
    """
    from framework import registry as framework_registry

    resolved = resolve_pack_settings()
    framework_registry.append_event(
        db,
        run.id,
        "prompt_packs_pinned",
        {"packset": resolved["prompt_pack_version"], "packs": resolved["prompt_packs"]},
    )
    run.prompt_pack_version = resolved["prompt_pack_version"]
    db.commit()
    return resolved["prompt_pack_version"]
