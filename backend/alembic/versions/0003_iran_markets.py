"""iran markets

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.persian import search_text

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trading_days",
        sa.Column("calendar", sa.String(length=16), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("calendar", "day", name=op.f("pk_trading_days")),
    )
    op.create_table(
        "corporate_actions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("ex_date", sa.Date(), nullable=False),
        sa.Column("price_before", sa.Double(), nullable=True),
        sa.Column("price_after", sa.Double(), nullable=True),
        sa.Column("shares_before", sa.Double(), nullable=True),
        sa.Column("shares_after", sa.Double(), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_corporate_actions_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_corporate_actions")),
        sa.UniqueConstraint(
            "instrument_id",
            "kind",
            "ex_date",
            name=op.f("uq_corporate_actions_instrument_id_kind_ex_date"),
        ),
    )
    with op.batch_alter_table("corporate_actions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_corporate_actions_instrument_id"), ["instrument_id"], unique=False
        )

    op.create_table(
        "disclosures",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("tracing_no", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("company_name", sa.String(length=256), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("letter_code", sa.String(length=32), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at_jalali", sa.String(length=32), nullable=False),
        sa.Column("url", sa.String(length=512), nullable=True),
        sa.Column("excel_url", sa.String(length=512), nullable=True),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_disclosures_instrument_id_instruments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_disclosures")),
        sa.UniqueConstraint("source", "tracing_no", name=op.f("uq_disclosures_source_tracing_no")),
    )
    with op.batch_alter_table("disclosures", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_disclosures_instrument_id"), ["instrument_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_disclosures_published_at"), ["published_at"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_disclosures_symbol"), ["symbol"], unique=False)

    with op.batch_alter_table("bars", schema=None) as batch_op:
        batch_op.add_column(sa.Column("official_close", sa.Double(), nullable=True))
        batch_op.add_column(sa.Column("turnover", sa.Double(), nullable=True))
        batch_op.add_column(sa.Column("trades", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("ref_price", sa.Double(), nullable=True))

    with op.batch_alter_table("instruments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("isin", sa.String(length=16), nullable=True))
        batch_op.add_column(
            sa.Column("search_text", sa.String(length=600), server_default="", nullable=False)
        )

    # Backfill normalized search text for existing rows.
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, symbol, name, name_fa FROM instruments")).all()
    for r in rows:
        bind.execute(
            sa.text("UPDATE instruments SET search_text = :t WHERE id = :id"),
            {"t": search_text(r.symbol, r.name, r.name_fa), "id": r.id},
        )


def downgrade() -> None:
    with op.batch_alter_table("instruments", schema=None) as batch_op:
        batch_op.drop_column("search_text")
        batch_op.drop_column("isin")

    with op.batch_alter_table("bars", schema=None) as batch_op:
        batch_op.drop_column("ref_price")
        batch_op.drop_column("trades")
        batch_op.drop_column("turnover")
        batch_op.drop_column("official_close")

    with op.batch_alter_table("disclosures", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_disclosures_symbol"))
        batch_op.drop_index(batch_op.f("ix_disclosures_published_at"))
        batch_op.drop_index(batch_op.f("ix_disclosures_instrument_id"))

    op.drop_table("disclosures")
    with op.batch_alter_table("corporate_actions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_corporate_actions_instrument_id"))

    op.drop_table("corporate_actions")
    op.drop_table("trading_days")
