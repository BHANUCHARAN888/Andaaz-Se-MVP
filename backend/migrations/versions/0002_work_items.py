"""Add durable work item state without changing existing application tables."""
from alembic import op
import sqlalchemy as sa

revision = "0002_work_items"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "work_items",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("worker_id", sa.String(128), nullable=True),
        sa.Column("claim_token", sa.String(36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("error_details", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("job_id", "kind", name="uq_work_items_job_kind"),
        sa.CheckConstraint("kind IN ('preprocessing', 'pipeline', 'transcription', 'visual_analysis', 'recipe_generation')", name="ck_work_items_kind"),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="ck_work_items_status"),
        sa.CheckConstraint("max_attempts >= 1 AND attempt_count >= 0 AND attempt_count <= max_attempts", name="ck_work_items_attempts"),
    )
    op.create_index("ix_work_items_queue", "work_items", ["status", "available_at", "created_at"])
    op.create_index("ix_work_items_lease", "work_items", ["status", "lease_expires_at"])


def downgrade():
    op.drop_index("ix_work_items_lease", table_name="work_items")
    op.drop_index("ix_work_items_queue", table_name="work_items")
    op.drop_table("work_items")
