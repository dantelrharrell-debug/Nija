"""Join the historical mobile revisions without rewriting either revision."""

revision = "mobile_schema_merge"
down_revision = ("001_initial", "add_education_mode")
branch_labels = None
depends_on = None


def upgrade():
    """The guarded mobile startup applies both predecessors in order."""


def downgrade():
    """The merge itself adds no schema objects."""
