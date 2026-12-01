"""POST /api/v2/chat-reports without a database: what is refused before any query, the report limit, and the
helpers (tests/worker/test_chat_reports.py has the stored reports)."""

from typing import Any

import httpx
import pytest
from archive_api.chat_reports import MESSAGE_MAX, POINTS, message_text, stored_ip, user_key
from archive_api.main import create_app
from archive_common.config import Settings

GOOD = {"vod_id": "1", "offset_seconds": 12.5, "source": "replay", "message_id": "m", "reason": "spam"}


@pytest.fixture
def client():
    app = create_app(Settings(rate_limit_points=1_000_000, cache_ttl_seconds=0))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api")


def _problem(r: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    assert r.headers["content-type"] == "application/problem+json"
    body = r.json()
    assert (body["status"], body["code"]) == (status, code)
    assert body["request_id"] == r.headers["x-request-id"]
    return body  # type: ignore[no-any-return]  # r.json() is Any


@pytest.mark.parametrize(
    "change",
    [
        {"reason": "rude"},
        {"source": "chat"},
        {"offset_seconds": -1},
        {"note": "x" * 501},
        {"vod_id": ""},
        {"message_id": "m" * 129},
        {"user_login": "someone"},  # who said it is read from the message, never sent
    ],
)
async def test_bodies_that_do_not_validate_are_422(client, change):
    async with client as c:
        r = await c.post("/api/v2/chat-reports", json={**GOOD, **change}, headers={"X-Real-IP": "203.0.113.1"})
    assert _problem(r, 422, "invalid")["errors"]


async def test_every_request_counts_toward_the_limit_per_address(client):
    async with client as c:
        bad = {**GOOD, "reason": "rude"}
        codes = [
            (await c.post("/api/v2/chat-reports", json=bad, headers={"X-Real-IP": "203.0.113.2"})).status_code
            for _ in range(POINTS + 1)
        ]
        assert codes == [422] * POINTS + [429]
        r = await c.post("/api/v2/chat-reports", json=bad, headers={"X-Real-IP": "203.0.113.2"})
        _problem(r, 429, "rate_limited")
        assert int(r.headers["retry-after"]) > 0
        other = await c.post("/api/v2/chat-reports", json=bad, headers={"X-Real-IP": "203.0.113.3"})
        assert other.status_code == 422


async def test_v2_errors_are_problems_and_the_legacy_routes_keep_theirs(client):
    async with client as c:
        _problem(await c.get("/api/v2/chat-reports"), 405, "method_not_allowed")
        _problem(await c.get("/api/v2/nothing"), 404, "not_found")
        assert (await c.post("/vods")).json()["className"] == "method-not-allowed"
        assert (await c.get("/v1/nothing")).json() == {"error": True, "msg": "Missing route"}


async def test_browsers_may_post_from_any_site(client):
    async with client as c:
        r = await c.options(
            "/api/v2/chat-reports",
            headers={
                "Origin": "https://vods.example.net",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] in ("*", "https://vods.example.net")


def test_message_text_joins_fragments_and_is_capped():
    assert message_text([{"text": "hi "}, {"text": "Kappa", "emoticon": {}}, "junk"]) == "hi Kappa"
    assert message_text(None) == ""
    assert len(message_text([{"text": "x" * 2000}])) == MESSAGE_MAX


def test_user_key_prefers_the_login():
    assert user_key("42", "someone", "Someone") == "login:someone"
    assert user_key("42", None, "名前") == "id:42"
    assert user_key(None, None, "名前") == "name:名前"


def test_stored_ip_takes_only_addresses():
    assert stored_ip("203.0.113.9") == "203.0.113.9"
    assert stored_ip("2001:db8::1") == "2001:db8::1"
    assert stored_ip("unknown") is None
    assert stored_ip("1.2.3.4, 5.6.7.8") is None


def test_the_insert_asks_for_nothing_back():
    """archive-api may only INSERT into chat_reports; a RETURNING would need SELECT (permission denied in
    production, where tests' superuser doesn't run)."""
    from archive_common.models import ChatReport

    assert ChatReport.__table__.implicit_returning is False  # type: ignore[attr-defined]  # a Table at runtime
