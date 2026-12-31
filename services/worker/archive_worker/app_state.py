"""The worker's own small state (sign-in tokens, the last check, ...): one JSON value per key in ``app_state``."""

from __future__ import annotations

from typing import Any

from archive_common.db import execute, get_sessionmaker
from archive_common.models import AppState
from sqlalchemy.dialects.postgresql import insert


async def get(key: str) -> dict[str, Any] | None:
    async with get_sessionmaker()() as s:
        row = await s.get(AppState, key)
    return row.value if row else None


async def put(key: str, value: dict[str, Any]) -> None:
    stmt = insert(AppState).values(key=key, value=value)
    await execute(stmt.on_conflict_do_update(index_elements=[AppState.key], set_={"value": value}))
