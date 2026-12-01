"""chat_reports: viewers' reports of chat messages, read by admins (additive).

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-01
"""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE chat_reports (
            id bigserial PRIMARY KEY,
            vod_id text NOT NULL REFERENCES vods(id) ON UPDATE CASCADE ON DELETE CASCADE,
            offset_seconds double precision NOT NULL CHECK (offset_seconds >= 0),
            source text NOT NULL CHECK (source IN ('replay', 'bot')),
            message_id text NOT NULL,
            user_key text NOT NULL,
            user_id text,
            user_login text,
            display_name text,
            message_text text NOT NULL,
            reason text NOT NULL,
            note text,
            reporter_ip inet,
            ip_purged_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # One report per address and message: a repeat is dropped (ON CONFLICT DO NOTHING).
    op.execute(
        "CREATE UNIQUE INDEX chat_reports_once ON chat_reports (reporter_ip, source, message_id)"
        " WHERE reporter_ip IS NOT NULL"
    )
    op.execute("CREATE INDEX chat_reports_user ON chat_reports (user_key, id)")
    op.execute("CREATE INDEX chat_reports_ip_due ON chat_reports (created_at) WHERE reporter_ip IS NOT NULL")


def downgrade() -> None:
    op.execute("DROP TABLE chat_reports")
