"""POST /api/v2/chat-reports: a viewer reports a chat message. No account; the reporter's address is kept
(``reporter_ip``) to spot repeat reporters and spam, and the worker's ``chat_report_ip_purge`` job drops it after
90 days.

The public API's one write, so it trusts as little as it can: who sent the message and what it said are read
from the message's own row (``logs`` or ``bot_logs``), never taken from the reporter, so a report can't put
words in someone's mouth. Each address gets ``POINTS`` reports per ``WINDOW_S`` (every request counts, valid
or not), and a second report of one message from one address is dropped without saying so. Either way the
answer is a bare 204.
"""

from __future__ import annotations

import ipaddress
import re
import uuid
from typing import Annotated, Any, Literal, get_args

from archive_common.models import BotLog, ChatReport, Log, Vod
from archive_common.serialize import played_by_shown
from archive_common.timeutil import hhmmss_to_seconds
from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine
from vex_platform.api import ApiError, ApiModel

from .middleware import Networks, RateLimiter, client_ip

POINTS, WINDOW_S = 5, 600
NOTE_MAX = MESSAGE_MAX = 500
OFFSET_SLACK_S = 60  # past the VOD's stored duration, which is whole seconds and can lag a little
LOGIN = re.compile(r"[a-z0-9_]{1,25}")  # fullmatch; a Twitch login
Reason = Literal["spam", "harassment", "hate", "sexual", "violence", "other"]
REASONS = get_args(Reason)


class ChatReportIn(ApiModel):
    vod_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    offset_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    source: Literal["replay", "bot"]
    message_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    reason: Reason
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=NOTE_MAX)] | None = None


def message_text(fragments: Any) -> str:
    """The text of a ``message`` (a list of ``{text, ...}`` fragments), cut to ``MESSAGE_MAX``."""
    if not isinstance(fragments, list):
        return ""
    return "".join(str(f.get("text") or "") for f in fragments if isinstance(f, dict))[:MESSAGE_MAX]


def user_key(user_id: str | None, login: str | None, display_name: str | None) -> str:
    """What the admin list groups a user's reports by: the login when known (both chat sources have it, the
    replay only as the display name), else the Twitch id, else the display name."""
    if login:
        return f"login:{login}"
    if user_id:
        return f"id:{user_id}"
    return f"name:{display_name or ''}"


def stored_ip(value: str) -> str | None:
    """``client_ip`` as Postgres takes it; None for what isn't an address (a test client, a bad header)."""
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


async def _message(conn: Any, source: str, message_id: str) -> dict[str, Any] | None:
    if source == "bot":
        b = BotLog.__table__.c
        row = (
            await conn.execute(
                select(b.user_id, b.user_login, b.display_name, b.message).where(
                    b.id == message_id, b.kind.in_(("message", "notice"))
                )
            )
        ).first()
        if row is None:
            return None
        return {
            "user_id": row.user_id,
            "user_login": row.user_login,
            "display_name": row.display_name,
            "message_text": message_text(row.message),
        }
    try:
        uuid_id = uuid.UUID(message_id)
    except ValueError:
        return None
    lt = Log.__table__.c
    row = (await conn.execute(select(lt.display_name, lt.message).where(lt.id == uuid_id))).first()
    if row is None:
        return None
    # The replay keeps no login or id; a display name that is a login lowercased is one.
    login = (row.display_name or "").lower()
    return {
        "user_id": None,
        "user_login": login if LOGIN.fullmatch(login) else None,
        "display_name": row.display_name,
        "message_text": message_text(row.message),
    }


def chat_reports_router(engine: AsyncEngine, proxies: Networks) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["chat-reports"])
    limiter = RateLimiter(POINTS, WINDOW_S)  # shortcut: per process, like the API's other limiter
    vt = Vod.__table__.c

    schema = {"required": True, "content": {"application/json": {"schema": ChatReportIn.model_json_schema()}}}

    @router.post("/chat-reports", status_code=204, response_class=Response, openapi_extra={"requestBody": schema})
    async def report(request: Request) -> Response:
        # The body is validated here, after the limit, so a request that doesn't validate costs a point too
        # (FastAPI checks a declared body before any dependency could count it).
        ip = client_ip(request, proxies)
        allowed, headers = limiter.hit(ip)
        if not allowed:
            raise ApiError(429, "rate_limited", "Too many reports; try again later.", headers=headers)
        try:
            body = ChatReportIn.model_validate_json(await request.body())
        except ValidationError as exc:
            errors = [{**e, "loc": ("body", *e["loc"])} for e in exc.errors(include_url=False)]
            raise RequestValidationError(errors) from None
        async with engine.begin() as conn:
            vod = (await conn.execute(select(vt.hidden, vt.duration).where(vt.id == body.vod_id))).first()
            if vod is None or (vod.hidden and not (await conn.execute(select(played_by_shown(body.vod_id)))).scalar()):
                raise ApiError(404, "vod_not_found", "No such VOD.")
            duration = hhmmss_to_seconds(vod.duration)
            if duration and body.offset_seconds > duration + OFFSET_SLACK_S:
                raise ApiError(422, "offset_out_of_range", "offset_seconds is past the end of the VOD.")
            message = await _message(conn, body.source, body.message_id)
            if message is None:
                raise ApiError(404, "message_not_found", "No such chat message.")
            # No conflict target: a repeat (same address, same message) hits chat_reports_once and is dropped,
            # and the role needs no SELECT on the table.
            await conn.execute(
                insert(ChatReport)
                .values(
                    vod_id=body.vod_id,
                    offset_seconds=body.offset_seconds,
                    source=body.source,
                    message_id=body.message_id,
                    user_key=user_key(message["user_id"], message["user_login"], message["display_name"]),
                    reason=body.reason,
                    note=body.note or None,
                    reporter_ip=stored_ip(ip),
                    **message,
                )
                .on_conflict_do_nothing()
            )
        return Response(status_code=204)

    return router
