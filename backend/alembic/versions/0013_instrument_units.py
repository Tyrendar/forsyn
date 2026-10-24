"""instrument price/volume units, tick and lot size

Revision ID: 0013
Revises: 0012
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    ("price_unit", sa.String(length=48)),
    ("volume_unit", sa.String(length=48)),
    ("tick_size", sa.Double()),
    ("lot_size", sa.Double()),
)


def upgrade() -> None:
    with op.batch_alter_table("instruments") as b:
        for name, type_ in COLUMNS:
            b.add_column(sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("instruments") as b:
        for name, _ in COLUMNS:
            b.drop_column(name)
