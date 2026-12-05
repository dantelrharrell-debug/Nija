"""Join the historical mobile revisions without rewriting either revision."""
from alembic import op

revision = "mobile_schema_merge"
down_revision = ("001_initial", "add_education_mode")
branch_labels = None
depends_on = None


def upgrade():
    """Add education columns skipped when add_education_mode ran before users existed."""
    op.execute(
        "ALTER TABLE users "
        "ADD COLUMN IF NOT EXISTS education_mode BOOLEAN NOT NULL DEFAULT true, "
        "ADD COLUMN IF NOT EXISTS consented_to_live_trading BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade():
    """The merge itself adds no schema objects."""
