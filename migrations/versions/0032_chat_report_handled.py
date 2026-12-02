"""chat_reports.handled_at and handled_by: an admin marked the report dealt with (additive).

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-01
"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE chat_reports ADD COLUMN handled_at timestamptz, ADD COLUMN handled_by text")
    # The admin list's default: the reports still open.
    op.execute("CREATE INDEX chat_reports_open ON chat_reports (user_key, id) WHERE handled_at IS NULL")


def downgrade() -> None:
    op.execute("DROP INDEX chat_reports_open")
    op.execute("ALTER TABLE chat_reports DROP COLUMN handled_at, DROP COLUMN handled_by")
