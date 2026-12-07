"""Step registry: job kinds in ``kinds.KINDS`` are sequences of these names."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from ..api_v2_chat_reports import purge_ips
from ..context import JobContext
from . import bot_chat, capture, compile, content_check, custom, gaps, previews, thumbnail
from .media import censor, cleanup, dmca_edit, ensure_source, fetch_vod, finalize, resolve_vod, split
from .metadata import chapters, chat, emotes, global_emotes_backfill, logs_manual, seventv_flags_backfill
from .publish import describe, live_gaps_backfill, upload

Step = Callable[[JobContext], Awaitable[None]]

STEPS: dict[str, Step] = {
    "capture": capture.capture,
    "live_record": capture.live_record,
    "resolve_vod": resolve_vod,
    "finalize": finalize,
    "ensure_source": ensure_source,
    "fetch_vod": fetch_vod,
    "chapters": chapters,
    "chat": chat,
    "emotes": emotes,
    "bot_chat": bot_chat.bot_chat,
    "bot_chat_backfill": bot_chat.bot_chat_backfill,
    "global_emotes_backfill": global_emotes_backfill,
    "seventv_flags_backfill": seventv_flags_backfill,
    "live_gaps_backfill": live_gaps_backfill,
    "logs_manual": logs_manual,
    "compile_sources": compile.compile_sources,
    "compile": compile.compile,
    "compiled": compile.compiled,
    "split": split,
    "dmca_edit": dmca_edit,
    "censor_check": content_check.censor_check,
    "censor": censor,
    "upload": upload,
    "thumbnail": thumbnail.thumbnail,
    "describe": describe,
    "previews": previews.previews,
    "previews_fetch": previews.previews_fetch,
    "previews_backfill": previews.previews_backfill,
    "cleanup": cleanup,
    "upload_source": custom.upload_source,
    "upload_review": custom.upload_review,
    "gap_review": gaps.gap_review,
    "gap_fill": gaps.gap_fill,
    "chat_report_ip_purge": purge_ips,
}
