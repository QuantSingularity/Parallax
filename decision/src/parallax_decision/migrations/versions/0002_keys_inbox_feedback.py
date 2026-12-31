"""Signing key ids, the bank event inbox, investigator feedback, rule drift."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    # Empty for records signed before keys had ids.
    op.add_column("decisions", sa.Column("signing_key_id", sa.String(16)))
    op.add_column("drift_baselines", sa.Column("flagged_share", sa.Float))
    op.create_table(
        "bank_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False, unique=True),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("received_at", TIME, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("due_at", TIME, index=True),
        sa.Column("error", sa.Text),
        sa.Column("done_at", TIME),
    )
    op.create_table(
        "feedback",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("decision_id", sa.String(64), nullable=False, index=True),
        sa.Column("label", sa.String(16), nullable=False),
        sa.Column("created_at", TIME, nullable=False),
    )
