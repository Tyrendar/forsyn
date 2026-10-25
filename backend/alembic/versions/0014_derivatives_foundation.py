"""derivative contract terms, quote snapshots, rate curves

Revision ID: 0014
Revises: 0013
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    ("contract_multiplier", sa.Double()),
    ("strike", sa.Double()),
    ("expiry_date", sa.Date()),
    ("option_right", sa.String(length=4)),
    ("exercise_style", sa.String(length=16)),
    ("settlement", sa.String(length=16)),
    ("terms_source", sa.String(length=200)),
)


def upgrade() -> None:
    with op.batch_alter_table("instruments") as b:
        b.add_column(sa.Column("underlying_id", sa.Integer(), nullable=True))
        b.create_foreign_key(op.f("fk_instruments_underlying_id_instruments"), "instruments",
                             ["underlying_id"], ["id"], ondelete="SET NULL")  # fmt: skip
        b.create_index(op.f("ix_instruments_underlying_id"), ["underlying_id"])
        for name, type_ in COLUMNS:
            b.add_column(sa.Column(name, type_, nullable=True))
    op.create_table(
        "quote_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_basis", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        *(sa.Column(c, sa.Double(), nullable=True) for c in (
            "bid", "bid_size", "ask", "ask_size", "last", "close", "volume")),
        sa.Column("trades", sa.Integer(), nullable=True),
        sa.Column("open_interest", sa.Double(), nullable=True),
        sa.Column("underlying_price", sa.Double(), nullable=True),
        sa.Column("flags", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"],
                                name=op.f("fk_quote_snapshots_instrument_id_instruments"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_quote_snapshots")),
        sa.UniqueConstraint("instrument_id", "ts", "source",
                            name=op.f("uq_quote_snapshots_instrument_id_ts_source")),
    )  # fmt: skip
    op.create_index(op.f("ix_quote_snapshots_instrument_id"), "quote_snapshots",
                    ["instrument_id"])  # fmt: skip
    op.create_table(
        "rate_points",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("curve", sa.String(length=48), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("maturity", sa.Date(), nullable=False),
        sa.Column("tenor_days", sa.Integer(), nullable=False),
        sa.Column("rate_cc", sa.Double(), nullable=False),
        sa.Column("rate_annual", sa.Double(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rate_points")),
        sa.UniqueConstraint(
            "curve", "as_of", "maturity", name=op.f("uq_rate_points_curve_as_of_maturity")
        ),
    )
    op.create_index(op.f("ix_rate_points_curve"), "rate_points", ["curve"])
    op.create_index(op.f("ix_rate_points_currency"), "rate_points", ["currency"])


def downgrade() -> None:
    op.drop_table("rate_points")
    op.drop_table("quote_snapshots")
    with op.batch_alter_table("instruments") as b:
        for name, _ in COLUMNS:
            b.drop_column(name)
        b.drop_index("ix_instruments_underlying_id")
        b.drop_constraint("fk_instruments_underlying_id_instruments", type_="foreignkey")
        b.drop_column("underlying_id")
