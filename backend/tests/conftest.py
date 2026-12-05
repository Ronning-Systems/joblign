"""Shared test configuration for the framework-foundation tests.

Sets an isolated SQLite DATABASE_URL before anything imports models/main,
so tests never touch backend/job_tracker.db, and enables the local-dev
auth bypass (AUTH_DISABLED — never set in deployed environments).
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TMP = tempfile.mkdtemp(prefix="joblign-test-")
# Isolated DB per test session; the fallback file backend/job_tracker.db
# is a local artifact and must never be written by the suite.
_TEST_DB = os.path.join(_TMP, "job_tracker.db")

os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TEST_DB}")
os.environ.setdefault("AUTH_DISABLED", "true")
os.environ.setdefault("OLLAMA_BASE_URL", os.environ.get("OLLAMA_BASE_URL", ""))
