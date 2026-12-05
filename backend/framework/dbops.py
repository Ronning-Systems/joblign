"""Raw database accessors owned by the framework package.

The framework boundary rules (backend/framework/README.md,
backend/tests/test_framework_boundary.py) say: no module outside
backend/framework/ issues raw SQL or ``text()`` expressions. This module
is where those live. Alembic revisions are exempt (they ARE schema
SQL), and backend/models.py defines the declarative schema but issues no
raw SQL itself.
"""

from __future__ import annotations

from sqlalchemy.orm import Session


def probe_database(db: Session) -> tuple:
    """Liveness probe: run one trivial SELECT against the session.

    Returns ("ok", None) or ("down", "<ExceptionType>: <message>").
    Used by backend/health.py's postgres probe.
    """
    from sqlalchemy import text  # noqa: boundary — SQL lives here only
    from sqlalchemy.exc import SQLAlchemyError

    try:
        db.execute(text("SELECT 1"))
        return "ok", None
    except SQLAlchemyError as e:
        return "down", f"{type(e).__name__}: {e}"
    except Exception as e:  # pragma: no cover - defensive
        return "down", f"{type(e).__name__}: {e}"
