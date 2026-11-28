"""Enforce unique non-null participant placement per race room

Revision ID: 0007_unique_race_placement
Revises: 0006_race_interval_consistency
Create Date: 2026-11-26 04:20:00.000000
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0007_unique_race_placement"
down_revision: Union[str, None] = "0006_race_interval_consistency"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("race_participants") as batch_op:
        batch_op.create_unique_constraint(
            "uq_room_participant_placement", ["room_id", "placement"]
        )


def downgrade() -> None:
    with op.batch_alter_table("race_participants") as batch_op:
        batch_op.drop_constraint("uq_room_participant_placement", type_="unique")
