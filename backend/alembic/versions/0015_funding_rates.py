"""perpetual funding rates, mark price on quote snapshots

Revision ID: 0015
Revises: 0014
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("quote_snapshots") as b:
        b.add_column(sa.Column("mark_price", sa.Double(), nullable=True))
    op.create_table(
        "funding_rates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rate", sa.Double(), nullable=False),
        sa.Column("interval_hours", sa.Double(), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"],
                                name=op.f("fk_funding_rates_instrument_id_instruments"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_funding_rates")),
        sa.UniqueConstraint("instrument_id", "ts", name=op.f("uq_funding_rates_instrument_id_ts")),
    )  # fmt: skip
    op.create_index(op.f("ix_funding_rates_instrument_id"), "funding_rates", ["instrument_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_funding_rates_instrument_id"), table_name="funding_rates")
    op.drop_table("funding_rates")
    with op.batch_alter_table("quote_snapshots") as b:
        b.drop_column("mark_price")
