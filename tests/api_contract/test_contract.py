"""Replay recorded responses (golden.json) against archive-api: any difference is a change the sites see.

Needs a Postgres restored from the same dump the golden file was captured from
(see docs/development.md). Set ARCHIVE_DATABASE_URL; the test is skipped when
the database is unreachable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

GOLDEN = json.loads((Path(__file__).parent / "golden.json").read_text(encoding="utf-8"))


def _is_unordered_list(path: str) -> bool:
    return "$sort" not in urlsplit(path).query


@pytest.mark.parametrize("entry", GOLDEN, ids=[e["path"][:90] for e in GOLDEN])
async def test_golden(client: httpx.AsyncClient, entry: dict[str, Any]) -> None:
    path = entry["path"]
    resp = await client.get(path)
    assert resp.status_code == entry["status"], resp.text[:500]
    body, expected = resp.json(), entry["body"]

    if isinstance(expected, dict) and "data" in expected and _is_unordered_list(path):
        # No $sort: row order is whatever Postgres returns; compare the envelope.
        assert {k: body[k] for k in ("total", "limit", "skip")} == {k: expected[k] for k in ("total", "limit", "skip")}
        assert len(body["data"]) == len(expected["data"])
        if expected["total"] <= expected["limit"]:
            assert sorted(json.dumps(d, sort_keys=True) for d in body["data"]) == sorted(
                json.dumps(d, sort_keys=True) for d in expected["data"]
            )
        return

    assert body == expected


async def test_select_returns_only_selected_fields(client: httpx.AsyncClient) -> None:
    resp = await client.get("/vods?$select[]=id&$select[]=title&$limit=5&$sort[createdAt]=-1")
    assert resp.status_code == 200
    item = resp.json()["data"][0]
    assert set(item) == {"id", "title"}


async def test_chapter_filter_escapes_regex(client: httpx.AsyncClient) -> None:
    # Legacy interpolated this into a regex; "(" made Postgres error out.
    resp = await client.get("/vods?chapters[name]=(&$limit=5")
    assert resp.status_code == 200
    assert resp.json()["total"] == 0


async def test_chapter_filter_combines_with_other_filters(client: httpx.AsyncClient) -> None:
    all_jc = (await client.get("/vods?chapters[name]=Just%20Chatting&$limit=50")).json()["total"]
    some = (
        await client.get("/vods?chapters[name]=Just%20Chatting&createdAt[$gte]=2025-06-01T00:00:00.000Z&$limit=50")
    ).json()["total"]
    assert 0 < some < all_jc


async def test_writes_are_rejected(client: httpx.AsyncClient) -> None:
    resp = await client.post("/vods", json={"id": "x"})
    assert resp.status_code == 405
    assert resp.json()["className"] == "method-not-allowed"


async def test_bad_filter_value_is_400(client: httpx.AsyncClient) -> None:
    resp = await client.get("/vods?createdAt[$gte]=not-a-date")
    assert resp.status_code == 400


async def test_unknown_filter_is_400(client: httpx.AsyncClient) -> None:
    resp = await client.get("/vods?nope=1")
    assert resp.status_code == 400


def test_golden_has_cursor_pages() -> None:
    cursors = [e for e in GOLDEN if "cursor=" in e["path"] and e["status"] == 200]
    assert cursors, "golden file should exercise cursor paging"
    for e in cursors:
        assert parse_qs(urlsplit(e["path"]).query)["cursor"]
