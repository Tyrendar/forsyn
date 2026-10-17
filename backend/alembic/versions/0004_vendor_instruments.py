"""vendor instruments

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("corporate_actions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("amount", sa.Double(), nullable=True))
        batch_op.add_column(sa.Column("ratio", sa.Double(), nullable=True))

    with op.batch_alter_table("instruments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("exchange", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("calendar", sa.String(length=16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("instruments", schema=None) as batch_op:
        batch_op.drop_column("calendar")
        batch_op.drop_column("exchange")

    with op.batch_alter_table("corporate_actions", schema=None) as batch_op:
        batch_op.drop_column("ratio")
        batch_op.drop_column("amount")
