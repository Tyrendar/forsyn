"""kronos forecast cache

Revision ID: 0012
Revises: 0011
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "forecast_cache",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("last_ts", sa.String(length=40), nullable=False),
        sa.Column("config_hash", sa.String(length=64), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("seconds", sa.Double(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_forecast_cache_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_cache")),
        sa.UniqueConstraint(
            "instrument_id", "last_ts", "config_hash",
            name=op.f("uq_forecast_cache_instrument_id"),
        ),
    )
    with op.batch_alter_table("forecast_cache", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_forecast_cache_instrument_id"), ["instrument_id"])


def downgrade() -> None:
    with op.batch_alter_table("forecast_cache", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_forecast_cache_instrument_id"))
    op.drop_table("forecast_cache")
