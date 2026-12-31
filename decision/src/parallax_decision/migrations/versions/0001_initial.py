"""
The schema of the first releases.

Those releases created their tables without a migration history, so every table
here is created only if it is missing. An existing database keeps its data.
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    def create(name, *columns):
        if name not in existing:
            op.create_table(name, *columns)

    create(
        "customer_keys",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("customer_ref", sa.String(64), nullable=False, index=True),
        sa.Column("wrapped_key", sa.Text),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("erased_at", TIME),
    )
    create(
        "decisions",
        sa.Column("seq", sa.Integer, primary_key=True),
        sa.Column("decision_id", sa.String(64), nullable=False, unique=True),
        sa.Column("transaction_id", sa.String(128), nullable=False, unique=True),
        sa.Column("customer_ref", sa.String(64), nullable=False, index=True),
        sa.Column(
            "key_id", sa.Integer, sa.ForeignKey("customer_keys.id"), nullable=False
        ),
        sa.Column("request_ref", sa.String(64), nullable=False),
        sa.Column("created_at", TIME, nullable=False, index=True),
        sa.Column("outcome", sa.String(16), nullable=False, index=True),
        sa.Column("score", sa.Float),
        sa.Column("model_version", sa.String(64)),
        sa.Column("record", sa.Text, nullable=False),
        sa.Column("record_hash", sa.String(64), nullable=False),
        sa.Column("signature", sa.Text, nullable=False),
        sa.Column("sealed_at", TIME),
    )
    create(
        "bank_link",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("secret", sa.Text, nullable=False),
        sa.Column("created_at", TIME, nullable=False),
    )
    create(
        "model_modes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("model", sa.String(128), nullable=False, index=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("last_seq", sa.Integer, nullable=False),
        sa.Column("created_at", TIME, nullable=False),
    )
    create(
        "drift_baselines",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("model", sa.String(128), nullable=False, index=True),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("last_seq", sa.Integer, nullable=False),
        sa.Column("samples", sa.Integer, nullable=False),
        sa.Column("created_at", TIME, nullable=False),
    )
