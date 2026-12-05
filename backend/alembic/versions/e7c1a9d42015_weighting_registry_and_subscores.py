"""Framework weighting registry and sub-score columns (issues #16, #17).

- New table ``framework_weighting_versions``: the persisted weighting
  registry (version, label, weights, bands, pay basis, notes, active flag).
- New columns on ``framework_ranking_scores``: the four model-scored fit
  dimensions under their registry names, the deterministic ``fit_score``
  component, the posted pay band the pay dimension was computed from, and
  ``pay_tier``/``band_qualification``; plus a unique index on
  (user_id, job_id, weighting_version) so one version scores one posting
  exactly once and a re-rank always reproduces itself.

Revision ID: e7c1a9d42015
Revises: 6f52424544c8
Create Date: 2026-12-05
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e7c1a9d42015"
down_revision: Union[str, None] = "6f52424544c8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ADDED_COLUMNS = [
    ("score_technical", sa.Integer()),
    ("score_experience", sa.Integer()),
    ("score_behavioral", sa.Integer()),
    ("score_career", sa.Integer()),
    ("fit_score", sa.Integer()),
    ("base_pay_floor", sa.Integer()),
    ("base_pay_ceiling", sa.Integer()),
    ("pay_tier", sa.Integer()),
    ("band_qualification", sa.String()),
]

_UNIQ_INDEX = "ix_framework_ranking_scores_user_job_version"


def upgrade() -> None:
    op.create_table(
        "framework_weighting_versions",
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("weights_json", sa.Text(), nullable=False),
        sa.Column("bands_json", sa.Text(), nullable=True),
        sa.Column("pay_basis", sa.String(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("version"),
    )
    for name, coltype in _ADDED_COLUMNS:
        op.add_column("framework_ranking_scores", sa.Column(name, coltype, nullable=True))
    op.create_index(
        _UNIQ_INDEX,
        "framework_ranking_scores",
        ["user_id", "job_id", "weighting_version"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(_UNIQ_INDEX, table_name="framework_ranking_scores")
    for name, _ in reversed(_ADDED_COLUMNS):
        op.drop_column("framework_ranking_scores", name)
    op.drop_table("framework_weighting_versions")
