"""A live recording's long gaps (a server outage, not an ad break): ``gap_review`` pauses the job for them,
``gap_fill`` fills the ones the review chose from the VOD copy; ``split`` leaves out the parts of the skipped ones.

The review (``payload.gap_review``) lists each hole of GAP_REVIEW_SECONDS or more with its ``decision``: ``fill``
(the VOD copy's segments go into the recording), ``skip`` (the part(s) holding it are not uploaded) or None (the
upload keeps the hole, as it keeps every ad break). Holes are matched by their wall-clock start (``wall``), which a
fill elsewhere in the recording does not move.
"""

from __future__ import annotations

from typing import Any

from archive_common.timeutil import format_hhmmss
from vex_platform.actor import Actor

from .. import planning
from ..context import JobContext, StepError
from .capture import fill_from_vod
from .media import finalize

DECISIONS = ("fill", "skip")


def long_holes(timeline: list[list[float]]) -> list[tuple[float, float, float]]:
    return [h for h in planning.timeline_holes(timeline) if h[2] >= planning.GAP_REVIEW_SECONDS]


async def gap_review(ctx: JobContext) -> None:
    """Pause before ``gap_fill`` when the recording has a long hole. Resuming without answering keeps every hole."""
    if ctx.payload.get("gap_review") or not ctx.payload.get("timeline"):
        return  # resumed (or re-run), or a recording without a timeline
    holes = long_holes(ctx.payload["timeline"])
    if not holes:
        return
    start = (await ctx.get_vod()).created_at.timestamp()
    ctx.payload["gap_review"] = {
        "holes": [
            {"at": rec, "wall": wall, "vod_at": round(wall - start, 3), "seconds": n, "decision": None}
            for rec, wall, n in holes
        ]
    }
    what = ", ".join(f"{format_hhmmss(n)} at {format_hhmmss(wall - start)} of the VOD" for _, wall, n in holes)
    if ctx.run is None:
        raise StepError(f"needs a gap review: {what}")  # a legacy job cannot pause itself
    ctx.log.warning("needs a gap review before upload (fill from the VOD, skip the part, or keep): %s", what)
    # Running, so it pauses at the next step boundary: before gap_fill.
    await ctx.run.runtime.pause(ctx.job_id, actor=Actor("job", str(ctx.job_id), ctx.kind, "job"))


async def gap_fill(ctx: JobContext) -> None:
    """Fill the holes the review chose to fill, then convert the recording to its MP4 again."""
    holes: list[dict[str, Any]] = (ctx.payload.get("gap_review") or {}).get("holes") or []
    todo = [h for h in holes if h.get("decision") == "fill" and not h.get("filled")]
    if todo:
        start = (await ctx.get_vod()).created_at.timestamp()
        added = await fill_from_vod(ctx, [(h["wall"], h["wall"] + h["seconds"]) for h in todo], start)
        for h in todo:
            h["filled"] = True
        ctx.payload["refinalize"] = True  # the MP4 no longer matches the segments, even after a crash here
        await ctx.save()
        ctx.log.info("filled %d gap(s) with %s of the VOD copy", len(todo), format_hhmmss(added))
    if ctx.payload.get("refinalize"):
        ctx.default_mp4.unlink(missing_ok=True)
        ctx.payload.pop("duration", None)
        await finalize(ctx)
        ctx.payload.pop("refinalize")
