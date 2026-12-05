"""Framework boundary test (issue #4).

Pins the engine boundary: backend/framework/ owns SQL accessors, and
the package never imports back into the modules it serves.
"""
from __future__ import annotations

import re
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
FRAMEWORK_DIR = BACKEND_DIR / "framework"

# Modules the framework package serves; importing them from framework/
# would invert the dependency direction.
_FORBIDDEN_IMPORTS = re.compile(r"^\s*(import|from)\s+(main|agents|job_parser|health)\b", re.M)


def test_framework_package_exists_and_is_importable():
    import framework
    import framework.statuses
    import framework.registry  # noqa: F401
    import framework.profile  # noqa: F401
    import framework.settings  # noqa: F401
    import framework.dbops  # noqa: F401


def test_framework_does_not_import_back_into_served_modules():
    offenders = []
    for path in sorted(FRAMEWORK_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        match = _FORBIDDEN_IMPORTS.search(text)
        if match:
            offenders.append(f"{path.name}: {match.group(0)!r}")
    assert not offenders, f"framework modules must not import served modules: {offenders}"


def test_raw_sql_session_execute_lives_only_in_framework():
    """No module outside backend/framework may issue raw SQL — grep-
    equivalent scan of backend/**/*.py, excluding backend/framework (the
    owner), backend/alembic (the schema SQL, which IS schema migration),
    the venv, and the tests directory itself."""
    pattern = re.compile(r"session\.execute\(|\.execute\(\s*text|text\(\s*[\"']")
    offenders = []
    skip_parts = {"framework", "alembic", "venv", "__pycache__", "tests"}
    for path in BACKEND_DIR.rglob("*.py"):
        rel = path.relative_to(BACKEND_DIR).parts
        if not rel or rel[0] in skip_parts or "venv" in rel:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for line_no, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(BACKEND_DIR)}:{line_no}: {line.strip()!r}")
    assert not offenders, f"raw SQL found outside backend/framework/: {offenders}"


def test_framework_sql_accessor_works():
    """The dbops accessor the health probe routes through actually
    executes against a session."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from framework.dbops import probe_database

    engine = create_engine("sqlite://")
    Session = sessionmaker(bind=engine)
    db = Session()
    status, detail = probe_database(db)
    assert status == "ok" and detail is None
