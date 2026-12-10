"""indexes for hot read paths (as-of lookups, per-user latest window, per-user alerts)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10 07:30:00

"""
from typing import Sequence, Union

from alembic import op

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index("ix_user_windows_window_end", "user_windows", ["window_end"])
    op.create_index("ix_user_windows_user_end", "user_windows", ["user_id", "window_end"])
    op.create_index("ix_alerts_user_start", "alerts", ["user_id", "start"])


def downgrade() -> None:
    op.drop_index("ix_alerts_user_start", table_name="alerts")
    op.drop_index("ix_user_windows_user_end", table_name="user_windows")
    op.drop_index("ix_user_windows_window_end", table_name="user_windows")
