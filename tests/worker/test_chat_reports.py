"""Chat reports end to end (needs the dev DB): archive-api's POST /api/v2/chat-reports stores them, the admin
API lists them, the purge job drops old reporters' addresses; and migration 0031 up and down."""

import datetime as dt
import importlib.util
import uuid
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from archive_common.audit import AUDIT_LOG
from archive_common.db import get_sessionmaker
from archive_common.models import BotLog, ChatReport, Log, Vod
from archive_worker import jobs
from archive_worker.admin import create_admin_app
from archive_worker.api_v2_chat_reports import IP_KEEP_DAYS, PURGE_SCHEDULE, purge_ips
from archive_worker.steps import STEPS
from pydantic import SecretStr
from sqlalchemy import delete, select
from vex_platform.jobs.schedules import next_after

VOD, HIDDEN = "test-chat-reports", "test-chat-reports-hidden"
REPLAY_ID, BOT_ID = uuid.UUID("00000000-0000-4000-8000-00000000c0de"), "test-chat-reports-bot"
KEY = {"Authorization": "Bearer k"}
PATH = Path(__file__).parents[2] / "migrations" / "versions" / "0031_chat_reports.py"


async def _reset():
    async with get_sessionmaker()() as s:
        await s.execute(delete(ChatReport).where(ChatReport.vod_id.in_((VOD, HIDDEN))))
        await s.execute(delete(Log).where(Log.id == REPLAY_ID))
        await s.execute(delete(BotLog).where(BotLog.id == BOT_ID))
        await s.execute(delete(Vod).where(Vod.id.in_((VOD, HIDDEN))))
        await s.commit()


@pytest.fixture
async def chat(db):
    await _reset()
    now = dt.datetime.now(dt.UTC)
    async with get_sessionmaker()() as s:
        s.add(Vod(id=VOD, title="t", created_at=now, duration="00:10:00"))
        s.add(Vod(id=HIDDEN, title="h", created_at=now, duration="00:10:00", hidden=True))
        await s.flush()
        look = {"message": [{"text": "buy "}, {"text": "followers"}], "user_badges": [], "user_color": "#fff"}
        s.add(Log(id=REPLAY_ID, vod_id=VOD, display_name="Someone", content_offset_seconds=30, **look))
        s.add(
            BotLog(
                id=BOT_ID,
                vod_id=VOD,
                kind="message",
                at=now,
                content_offset_seconds=40,
                user_id="42",
                user_login="someone",
                display_name="Someone",
                data={},
                **look,
            )
        )
        await s.commit()
    yield
    await _reset()


@pytest.fixture
async def admin(chat, deps, make_service):
    deps.settings.admin_api_key = SecretStr("k")
    app = create_admin_app(deps, await make_service(start=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://admin") as c:
        yield c


def _report(ip: str, **change):
    body = {"vod_id": VOD, "offset_seconds": 31.5, "source": "replay", "message_id": str(REPLAY_ID), "reason": "spam"}
    return {"json": {**body, **change}, "headers": {"X-Real-IP": ip}}


async def _stored() -> list[ChatReport]:
    async with get_sessionmaker()() as s:
        return list(
            (await s.execute(select(ChatReport).where(ChatReport.vod_id == VOD).order_by(ChatReport.id))).scalars()
        )


async def test_a_report_keeps_the_message_as_stored_and_the_address(api, chat):
    async with api as c:
        r = await c.post("/api/v2/chat-reports", **_report("203.0.113.10", note="  bot  "))
        assert (r.status_code, r.content) == (204, b"")
        r = await c.post(
            "/api/v2/chat-reports", **_report("203.0.113.10", source="bot", message_id=BOT_ID, reason="harassment")
        )
        assert r.status_code == 204
    replay, bot = await _stored()
    assert (replay.user_key, replay.user_id, replay.user_login, replay.display_name) == (
        "login:someone",
        None,
        "someone",
        "Someone",
    )
    assert (replay.message_text, replay.note, replay.offset_seconds) == ("buy followers", "bot", 31.5)
    assert str(replay.reporter_ip) == "203.0.113.10" and replay.ip_purged_at is None
    assert (bot.user_key, bot.user_id, bot.reason, bot.note) == ("login:someone", "42", "harassment", None)


async def test_a_repeat_from_one_address_is_dropped_quietly(api, chat):
    async with api as c:
        codes = [(await c.post("/api/v2/chat-reports", **_report("203.0.113.11"))).status_code for _ in range(2)]
        codes.append((await c.post("/api/v2/chat-reports", **_report("203.0.113.12"))).status_code)
    assert codes == [204, 204, 204]
    assert [str(r.reporter_ip) for r in await _stored()] == ["203.0.113.11", "203.0.113.12"]


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"vod_id": "test-chat-reports-missing"}, 404, "vod_not_found"),
        ({"vod_id": HIDDEN}, 404, "vod_not_found"),
        ({"offset_seconds": 600 + 61}, 422, "offset_out_of_range"),
        ({"message_id": str(uuid.uuid4())}, 404, "message_not_found"),
        ({"message_id": "not-a-uuid"}, 404, "message_not_found"),
        ({"source": "bot"}, 404, "message_not_found"),  # the replay's id is not a bot message
    ],
)
async def test_what_does_not_exist_is_refused(api, chat, change, status, code):
    async with api as c:
        r = await c.post("/api/v2/chat-reports", **_report("203.0.113.13", **change))
    assert (r.status_code, r.json()["code"]) == (status, code)
    assert await _stored() == []


async def test_admins_list_reported_users_and_their_reports(api, admin):
    async with api as c:
        for i in range(3):
            assert (await c.post("/api/v2/chat-reports", **_report(f"203.0.113.{20 + i}"))).status_code == 204
        bot = _report("203.0.113.20", source="bot", message_id=BOT_ID, reason="hate", note="again")
        assert (await c.post("/api/v2/chat-reports", **bot)).status_code == 204

    assert (await admin.get("/api/v2/chat-reports/users")).status_code == 401
    users = (await admin.get("/api/v2/chat-reports/users", headers=KEY)).json()
    mine = next(u for u in users["items"] if u["user_key"] == "login:someone")
    assert {k: mine[k] for k in ("user_id", "user_login", "display_name", "report_count", "reporter_count")} == {
        "user_id": "42",
        "user_login": "someone",
        "display_name": "Someone",
        "report_count": 4,
        "reporter_count": 3,
    }
    assert mine["latest_report_at"].endswith("Z")

    page = (await admin.get("/api/v2/chat-reports?user_key=login:someone&limit=3", headers=KEY)).json()
    assert [r["reason"] for r in page["items"]] == ["hate", "spam", "spam"]
    first = page["items"][0]
    assert {k: first[k] for k in ("vod_id", "offset_seconds", "source", "message_id", "note", "message_text")} == {
        "vod_id": VOD,
        "offset_seconds": 31.5,
        "source": "bot",
        "message_id": BOT_ID,
        "note": "again",
        "message_text": "buy followers",
    }
    assert (first["reporter_ip"], first["ip_purged"]) == ("203.0.113.20", False)
    rest = await admin.get(f"/api/v2/chat-reports?user_key=login:someone&cursor={page['next_cursor']}", headers=KEY)
    assert [r["reporter_ip"] for r in rest.json()["items"]] == ["203.0.113.20"]
    assert rest.json()["next_cursor"] is None
    bad = await admin.get("/api/v2/chat-reports?cursor=nope", headers=KEY)
    assert (bad.status_code, bad.json()["code"]) == (400, "bad_cursor")


async def test_the_purge_drops_addresses_past_the_keep(chat, make_ctx, admin):
    old = dt.datetime.now(dt.UTC) - dt.timedelta(days=IP_KEEP_DAYS + 1)
    common = {"vod_id": VOD, "offset_seconds": 1, "source": "replay", "message_id": str(REPLAY_ID)}
    async with get_sessionmaker()() as s:
        for ip, at in (("203.0.113.30", old), ("203.0.113.31", dt.datetime.now(dt.UTC))):
            s.add(
                ChatReport(
                    **common, user_key="login:someone", message_text="x", reason="spam", reporter_ip=ip, created_at=at
                )
            )
        await s.commit()
    await purge_ips(make_ctx("chat_report_ip_purge", None))
    await purge_ips(make_ctx("chat_report_ip_purge", None))  # again: nothing more to do
    purged, kept = await _stored()
    assert (purged.reporter_ip, purged.ip_purged_at is not None) == (None, True)
    assert (str(kept.reporter_ip), kept.ip_purged_at) == ("203.0.113.31", None)
    items = (await admin.get("/api/v2/chat-reports", headers=KEY)).json()["items"]
    assert {(r["reporter_ip"], r["ip_purged"]) for r in items if r["vod_id"] == VOD} == {
        (None, True),
        ("203.0.113.31", False),
    }


def test_the_purge_is_a_seeded_daily_kind():
    name, kind, cron = PURGE_SCHEDULE
    assert jobs.KINDS[kind] == [kind] and kind in STEPS
    assert kind not in jobs.SCHEDULABLE  # seeded at startup, not added by hand
    start = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    assert next_after(cron, start) - start < dt.timedelta(days=1)


def _migration():
    spec = importlib.util.spec_from_file_location("m0031", PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HAS = sa.text(
    "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'chat_reports'"
)


def _check(conn: sa.Connection) -> None:
    m0031 = _migration()
    with Operations.context(MigrationContext.configure(conn)):
        m0031.downgrade()
        assert conn.execute(HAS).scalar() == 0
        m0031.upgrade()
        assert conn.execute(HAS).scalar() == 1


async def test_migration_up_and_down(db):
    async with db.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(_check)
        finally:
            await trans.rollback()


async def _add(user_key: str, n: int) -> list[int]:
    common = {"vod_id": VOD, "offset_seconds": 1, "source": "replay", "message_id": str(REPLAY_ID)}
    async with get_sessionmaker()() as s:
        rows = [ChatReport(**common, user_key=user_key, message_text="x", reason="spam") for _ in range(n)]
        s.add_all(rows)
        await s.commit()
        return [r.id for r in rows]


async def test_handling_one_report_keeps_who_and_when(admin):
    first, _ = await _add("login:someone", 2)
    r = await admin.post(f"/api/v2/chat-reports/{first}/handle", headers=KEY)
    assert r.status_code == 200, r.text
    done = r.json()
    assert (done["id"], done["handled_by"]) == (first, "api-key") and done["handled_at"].endswith("Z")
    again = (await admin.post(f"/api/v2/chat-reports/{first}/handle", headers=KEY)).json()
    assert again["handled_at"] == done["handled_at"]
    missing = await admin.post("/api/v2/chat-reports/999999999/handle", headers=KEY)
    assert (missing.status_code, missing.json()["code"]) == (404, "chat_report_not_found")

    async def ids(state: str) -> list[int]:
        items = (await admin.get(f"/api/v2/chat-reports?user_key=login:someone&state={state}", headers=KEY)).json()
        return [i["id"] for i in items["items"]]

    assert await ids("open") == [first + 1]
    assert await ids("handled") == [first]
    assert await ids("all") == [first + 1, first]
    async with get_sessionmaker()() as s:
        actions = (
            await s.execute(select(AUDIT_LOG.c.action).where(AUDIT_LOG.c.target == f"chat_report:{first}"))
        ).all()
        await s.execute(delete(AUDIT_LOG).where(AUDIT_LOG.c.target == f"chat_report:{first}"))
        await s.commit()
    assert [a for (a,) in actions] == ["chat_report.handle"]


async def test_handling_a_user_marks_their_open_reports(admin):
    key = "name:a/b"  # a display name may hold a slash
    await _add(key, 3)
    path = "/api/v2/chat-reports/users/name:a%2Fb/handle"

    async def counts(state: str) -> int | None:
        items = (await admin.get(f"/api/v2/chat-reports/users?state={state}", headers=KEY)).json()["items"]
        return next((u["report_count"] for u in items if u["user_key"] == key), None)

    assert await counts("open") == 3
    r = await admin.post(path, headers=KEY)
    assert (r.status_code, r.json()) == (200, {"user_key": key, "handled_count": 3})
    assert (await admin.post(path, headers=KEY)).json()["handled_count"] == 0
    assert (await counts("open"), await counts("handled"), await counts("all")) == (None, 3, 3)
    await _add(key, 1)  # a report arriving afterwards is open
    assert await counts("open") == 1
    assert (await admin.get("/api/v2/chat-reports?state=closed", headers=KEY)).status_code == 422
    async with get_sessionmaker()() as s:
        await s.execute(delete(AUDIT_LOG).where(AUDIT_LOG.c.target == f"chat_report_user:{key}"))
        await s.commit()


HAS_HANDLED = sa.text(
    "SELECT count(*) FROM information_schema.columns WHERE table_name = 'chat_reports' AND column_name = 'handled_at'"
)


def _check_0032(conn: sa.Connection) -> None:
    spec = importlib.util.spec_from_file_location("m0032", PATH.with_name("0032_chat_report_handled.py"))
    assert spec and spec.loader
    m0032 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m0032)
    with Operations.context(MigrationContext.configure(conn)):
        m0032.downgrade()
        assert conn.execute(HAS_HANDLED).scalar() == 0
        m0032.upgrade()
        assert conn.execute(HAS_HANDLED).scalar() == 1


async def test_migration_0032_up_and_down(db):
    async with db.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(_check_0032)
        finally:
            await trans.rollback()
