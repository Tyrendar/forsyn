"""board reviews

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "board_reviews",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("analysis_run_id", sa.Integer(), nullable=True),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("confidence", sa.Double(), nullable=False),
        sa.Column("synthesis", sa.JSON(), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_board_reviews_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["workflow_runs.id"],
            name=op.f("fk_board_reviews_run_id_workflow_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_run_id"],
            ["workflow_runs.id"],
            name=op.f("fk_board_reviews_analysis_run_id_workflow_runs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_board_reviews")),
    )
    with op.batch_alter_table("board_reviews", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_board_reviews_input_hash"), ["input_hash"])
        batch_op.create_index(batch_op.f("ix_board_reviews_instrument_id"), ["instrument_id"])
        batch_op.create_index(batch_op.f("ix_board_reviews_run_id"), ["run_id"])


def downgrade() -> None:
    with op.batch_alter_table("board_reviews", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_board_reviews_run_id"))
        batch_op.drop_index(batch_op.f("ix_board_reviews_instrument_id"))
        batch_op.drop_index(batch_op.f("ix_board_reviews_input_hash"))
    op.drop_table("board_reviews")
