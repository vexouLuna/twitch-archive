"""Viewers' chat reports (archive-api's ``POST /api/v2/chat-reports``), read by admins, and the job that drops
the reporters' addresses after ``IP_KEEP_DAYS``.

    GET /api/v2/chat-reports/users   the reported users, most recently reported first: how many reports,
                                     from how many addresses, and when the latest came
    GET /api/v2/chat-reports         the reports, newest first; ``user_key`` keeps one user's
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any

from archive_common.db import get_sessionmaker
from archive_common.models import ChatReport
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import Text, func, select, update
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from vex_platform.api import LimitQuery, Page, UtcDatetime, decode_cursor, page_of

from .api_v2 import Auth
from .context import JobContext

IP_KEEP_DAYS = 90
PURGE_SCHEDULE = ("chat-report-ip-purge", "chat_report_ip_purge", "17 3 * * *")  # name, kind, cron (UTC)


class ReportedUser(BaseModel):
    user_key: str
    user_id: str | None
    user_login: str | None
    display_name: str | None
    report_count: int
    reporter_count: int  # distinct addresses still kept (a purged report counts in report_count only)
    latest_report_id: int
    latest_report_at: UtcDatetime


class Report(BaseModel):
    id: int
    vod_id: str
    offset_seconds: float
    source: str
    message_id: str
    user_key: str
    user_id: str | None
    user_login: str | None
    display_name: str | None
    message_text: str
    reason: str
    note: str | None
    reporter_ip: str | None
    ip_purged: bool
    created_at: UtcDatetime


def chat_reports_router(auth: Auth) -> APIRouter:
    router = APIRouter(tags=["chat-reports"], dependencies=[Depends(auth)])
    c = ChatReport.__table__.c

    @router.get("/chat-reports/users")
    async def reported_users(cursor: str | None = None, limit: LimitQuery = 50) -> Page[ReportedUser]:
        latest = func.max(c.id)

        def last(col: Any) -> Any:  # the value on the user's newest report that has one
            agg = func.array_agg(aggregate_order_by(col, c.id.desc()), type_=ARRAY(Text)).filter(col.is_not(None))
            return agg[1].label(col.name)

        stmt = (
            select(
                c.user_key,
                last(c.user_id),
                last(c.user_login),
                last(c.display_name),
                func.count().label("report_count"),
                func.count(c.reporter_ip.distinct()).label("reporter_count"),
                latest.label("latest_report_id"),
                func.max(c.created_at).label("latest_report_at"),
            )
            .group_by(c.user_key)
            .order_by(latest.desc())
            .limit(limit + 1)
        )
        if key := decode_cursor(cursor, size=1, ints=True):
            stmt = stmt.having(latest < key[0])
        async with get_sessionmaker()() as s:
            rows = [ReportedUser(**r._mapping) for r in (await s.execute(stmt)).all()]
        return page_of(rows, limit, lambda u: [u.latest_report_id])

    @router.get("/chat-reports")
    async def reports(
        user_key: Annotated[str | None, Query(max_length=200)] = None,
        cursor: str | None = None,
        limit: LimitQuery = 50,
    ) -> Page[Report]:
        stmt = select(ChatReport).order_by(c.id.desc()).limit(limit + 1)
        if user_key is not None:
            stmt = stmt.where(c.user_key == user_key)
        if key := decode_cursor(cursor, size=1, ints=True):
            stmt = stmt.where(c.id < key[0])
        async with get_sessionmaker()() as s:
            found = (await s.execute(stmt)).scalars().all()
        rows = [
            Report(
                **{f: getattr(r, f) for f in Report.model_fields if f not in ("reporter_ip", "ip_purged")},
                reporter_ip=None if r.reporter_ip is None else str(r.reporter_ip),
                ip_purged=r.ip_purged_at is not None,
            )
            for r in found
        ]
        return page_of(rows, limit, lambda r: [r.id])

    return router


async def purge_ips(ctx: JobContext) -> None:
    """Step ``chat_report_ip_purge``: forget the reporter's address on reports ``IP_KEEP_DAYS`` old. Run daily
    by the schedule the worker seeds (``PURGE_SCHEDULE``); running it again changes nothing."""
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=IP_KEEP_DAYS)
    async with get_sessionmaker()() as s:
        result = await s.execute(
            update(ChatReport)
            .where(ChatReport.reporter_ip.is_not(None), ChatReport.created_at < cutoff)
            .values(reporter_ip=None, ip_purged_at=func.now())
        )
        await s.commit()
    ctx.log.info("dropped the reporter address of %d chat reports older than %d days", result.rowcount, IP_KEEP_DAYS)
