"""What several worker tests share that isn't a fixture."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import AsyncEngine

NEEDS_FFMPEG = pytest.mark.skipif(
    not shutil.which("ffmpeg") or sys.platform == "win32",
    reason="ffmpeg, and asyncio subprocesses (not on Windows' selector loop)",
)


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def load_migration(filename: str) -> Any:
    """``migrations/versions/<filename>`` as a module."""
    path = Path(__file__).parents[2] / "migrations" / "versions" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def run_migration(db: AsyncEngine, check: Callable[[sa.Connection], None]) -> None:
    """``check(conn)``, which may run a migration's upgrade and downgrade, in one transaction that's rolled back."""

    def run(conn: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            check(conn)

    async with db.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run)
        finally:
            await trans.rollback()
