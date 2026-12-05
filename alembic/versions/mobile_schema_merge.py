"""Join the historical mobile revisions without rewriting either revision."""
from alembic import op
import sqlalchemy as sa

revision = "mobile_schema_merge"
down_revision = ("001_initial", "add_education_mode")
branch_labels = None
depends_on = None


EDUCATION_COLUMNS = (
    ("education_mode", "true"),
    ("consented_to_live_trading", "false"),
)


def upgrade():
    """Add education columns skipped when add_education_mode ran before users existed."""
    present = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("users")}
    for name, default in EDUCATION_COLUMNS:
        if name not in present:
            op.add_column("users", sa.Column(name, sa.Boolean(), nullable=False, server_default=default))


def downgrade():
    """The merge itself adds no schema objects."""
