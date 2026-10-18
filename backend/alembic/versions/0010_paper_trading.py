"""paper positions and alerts

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "paper_positions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("plan_id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("currency", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Double(), nullable=False),
        sa.Column("entry_low", sa.Double(), nullable=False),
        sa.Column("entry_high", sa.Double(), nullable=False),
        sa.Column("stop", sa.Double(), nullable=False),
        sa.Column("target", sa.Double(), nullable=False),
        sa.Column("risk_amount", sa.Double(), nullable=False),
        sa.Column("entry_valid_bars", sa.Integer(), nullable=True),
        sa.Column("max_holding_bars", sa.Integer(), nullable=True),
        sa.Column("fill_price", sa.Double(), nullable=True),
        sa.Column("fill_ts", sa.String(length=40), nullable=True),
        sa.Column("exit_price", sa.Double(), nullable=True),
        sa.Column("exit_ts", sa.String(length=40), nullable=True),
        sa.Column("exit_reason", sa.String(length=16), nullable=True),
        sa.Column("bars_waiting", sa.Integer(), nullable=False),
        sa.Column("bars_held", sa.Integer(), nullable=False),
        sa.Column("net_pnl", sa.Double(), nullable=True),
        sa.Column("costs", sa.Double(), nullable=True),
        sa.Column("last_bar_ts", sa.String(length=40), nullable=False),
        sa.Column("events", sa.JSON(), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_paper_positions_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["trade_plans.id"],
            name=op.f("fk_paper_positions_plan_id_trade_plans"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paper_positions")),
        sa.UniqueConstraint("plan_id", name=op.f("uq_paper_positions_plan_id")),
    )
    with op.batch_alter_table("paper_positions", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_paper_positions_instrument_id"), ["instrument_id"])
        batch_op.create_index(batch_op.f("ix_paper_positions_status"), ["status"])
    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("level", sa.String(length=8), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=True),
        sa.Column("position_id", sa.Integer(), nullable=True),
        sa.Column("acknowledged", sa.Boolean(), server_default=sa.false(), nullable=False),
        _ts("created_at"),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_alerts_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["position_id"],
            ["paper_positions.id"],
            name=op.f("fk_alerts_position_id_paper_positions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alerts")),
        sa.UniqueConstraint("key", name=op.f("uq_alerts_key")),
    )
    with op.batch_alter_table("alerts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_alerts_created_at"), ["created_at"])


def downgrade() -> None:
    with op.batch_alter_table("alerts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_alerts_created_at"))
    op.drop_table("alerts")
    with op.batch_alter_table("paper_positions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_paper_positions_status"))
        batch_op.drop_index(batch_op.f("ix_paper_positions_instrument_id"))
    op.drop_table("paper_positions")
