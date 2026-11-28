"""Widen test_results.client_record_id for full race and challenge composite IDs

Revision ID: 0008_widen_client_record_id
Revises: 0007_unique_race_placement
Create Date: 2026-11-28 23:55:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008_widen_client_record_id"
down_revision: Union[str, None] = "0007_unique_race_placement"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("test_results") as batch_op:
        batch_op.alter_column(
            "client_record_id",
            existing_type=sa.String(length=64),
            type_=sa.String(length=160),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("test_results") as batch_op:
        batch_op.alter_column(
            "client_record_id",
            existing_type=sa.String(length=160),
            type_=sa.String(length=64),
            existing_nullable=False,
        )
