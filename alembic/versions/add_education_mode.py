"""Add education mode fields to users

Revision ID: add_education_mode
Revises:
Create Date: 2026-02-03 14:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'add_education_mode'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    """Add education_mode and consented_to_live_trading columns to users table"""
    # This root can run before 001_initial on an empty database; the merge
    # revision then adds the columns once users exists. Conditional DDL keeps
    # offline (--sql) generation working because nothing is reflected here.
    op.execute(
        "ALTER TABLE IF EXISTS users "
        "ADD COLUMN IF NOT EXISTS education_mode BOOLEAN NOT NULL DEFAULT true, "
        "ADD COLUMN IF NOT EXISTS consented_to_live_trading BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade():
    """Remove education mode columns"""

    op.drop_column('users', 'consented_to_live_trading')
    op.drop_column('users', 'education_mode')
