"""reserve rider capacity for pending offers

Revision ID: 20261225reservations
Revises: 20261225initial
Create Date: 2026-12-25
"""
from alembic import op
import sqlalchemy as sa

revision = "20261225reservations"
down_revision = "20261225initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "riders",
        sa.Column("reserved_load", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "uq_one_pending_offer_per_order",
        "offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
        sqlite_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    op.drop_index("uq_one_pending_offer_per_order", table_name="offers")
    op.drop_column("riders", "reserved_load")
