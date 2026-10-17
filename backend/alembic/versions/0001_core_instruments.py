"""core instruments

Revision ID: 0001
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "venues",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_venues")),
        sa.UniqueConstraint("code", name=op.f("uq_venues_code")),
    )
    op.create_table(
        "instruments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("venue_id", sa.Integer(), nullable=False),
        sa.Column("external_id", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("name_fa", sa.String(length=256), nullable=True),
        sa.Column(
            "asset_class",
            sa.Enum(
                "equity",
                "etf",
                "metal",
                "forex",
                "crypto",
                "index",
                name="assetclass",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column(
            "instrument_type",
            sa.Enum(
                "stock",
                "fund",
                "rights",
                "spot",
                "perpetual",
                "future",
                "cfd",
                "index",
                name="instrumenttype",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("base_currency", sa.String(length=16), nullable=True),
        sa.Column("quote_currency", sa.String(length=16), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["venue_id"],
            ["venues.id"],
            name=op.f("fk_instruments_venue_id_venues"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_instruments")),
        sa.UniqueConstraint(
            "venue_id", "external_id", name=op.f("uq_instruments_venue_id_external_id")
        ),
    )
    with op.batch_alter_table("instruments", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_instruments_asset_class"), ["asset_class"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_instruments_symbol"), ["symbol"], unique=False)
        batch_op.create_index(batch_op.f("ix_instruments_venue_id"), ["venue_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("instruments", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_instruments_venue_id"))
        batch_op.drop_index(batch_op.f("ix_instruments_symbol"))
        batch_op.drop_index(batch_op.f("ix_instruments_asset_class"))

    op.drop_table("instruments")
    op.drop_table("venues")
