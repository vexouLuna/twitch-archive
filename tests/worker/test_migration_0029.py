"""Migration 0029 adds job_schedules and job_runs.schedule_id, up and down, rolled back after (needs the dev DB)."""

import sqlalchemy as sa
from archive_worker.jobs import KINDS, SCHEDULABLE

from .helpers import load_migration, run_migration

m0029 = load_migration("0029_job_schedules.py")

HAS = sa.text(
    "SELECT (SELECT count(*) FROM information_schema.tables"
    " WHERE table_schema = 'jobs' AND table_name = 'job_schedules'),"
    " (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'jobs' AND table_name = 'job_runs'"
    " AND column_name = 'schedule_id')"
)


def _check(conn: sa.Connection) -> None:
    m0029.downgrade()
    assert conn.execute(HAS).one() == (0, 0)
    m0029.upgrade()
    assert conn.execute(HAS).one() == (1, 1)


async def test_schedules_up_and_down(db):
    await run_migration(db, _check)


def test_schedulable_kinds_exist_and_need_no_vod():
    assert set(SCHEDULABLE) <= set(KINDS)
    assert "cleanup" not in SCHEDULABLE
