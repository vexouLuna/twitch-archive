"""File steps: HLS -> MP4, source resolution, splitting, DMCA edits, cleanup."""

from __future__ import annotations

import asyncio
import datetime as dt
import shutil
from pathlib import Path
from typing import Any

from archive_common.timeutil import format_hhmmss, parse_helix_duration
from vex_platform.actor import Actor
from vex_platform.jobs import JobRun, SkipTo

from .. import ffmpeg, job_rows, planning, songs
from ..context import JobContext, StepError, StepRefused
from ..job_rows import ACTIVE, vod_of
from ..kinds import KINDS
from ..vods import upsert_vod, vod_id_for_stream
from .capture import capture
from .metadata import file_chapters, vod_duration


async def resolve_vod(ctx: JobContext) -> None:
    """Live jobs start before Twitch has a VOD; attach the vod id by stream id."""
    if ctx.vod_id:
        return
    await _attach_vod(ctx)
    await _save_final_duration(ctx)


async def _attach_vod(ctx: JobContext) -> None:
    stream_id = str(ctx.payload["stream_id"])
    for _attempt in range(30):
        vod_id = await vod_id_for_stream(stream_id)
        if vod_id is None and ctx.deps.helix.configured:
            video = await ctx.deps.helix.video_for_stream(ctx.settings.twitch_id, stream_id)
            if video:
                await upsert_vod(video)
                vod_id = video["id"]
        if vod_id:
            ctx.vod_id = vod_id
            ctx.log.info("stream %s is vod %s", stream_id, vod_id)
            return
        await asyncio.sleep(60)
    raise StepError(f"no Twitch VOD found for stream {stream_id} (VODs disabled on the channel?)")


async def _save_final_duration(ctx: JobContext) -> None:
    """The stream is over, so Helix has the VOD's final length. An archive job measures it from its
    own file; without one (live_record without multi_track) the row would keep the length it had
    when the monitor first saw the VOD."""
    stream_id = str(ctx.payload["stream_id"])
    if not ctx.deps.helix.configured or await job_rows.exists_any("archive", stream_id=stream_id):
        return
    video = await ctx.deps.helix.video_for_stream(ctx.settings.twitch_id, stream_id)
    seconds = parse_helix_duration((video or {}).get("duration", ""))
    if seconds:
        await ctx.update_vod(duration=format_hhmmss(seconds))
        ctx.log.info("vod %s is %s long", ctx.vod_id, format_hhmmss(seconds))


async def finalize(ctx: JobContext) -> None:
    """Convert the captured HLS to the job's MP4 (kept if already done)."""
    if ctx.payload.get("path"):
        return  # a given file is the source; ensure_source checked it
    if ctx.video_type == "vod":
        await ctx.refuse_if_spliced()  # it sets the VOD's duration from the file
    out = ctx.default_mp4
    if not (out.exists() and ctx.payload.get("duration")):
        playlist = ctx.hls_dir / "index.m3u8"
        if not playlist.exists():
            raise StepError(f"{playlist} missing; nothing to convert")
        ctx.log.info("converting %s -> %s", playlist, out)
        await ffmpeg.hls_to_mp4(playlist, out, fmp4=bool(ctx.payload.get("fmp4")))
        ctx.payload["duration"] = await ffmpeg.probe_duration(out)
        await ctx.save()
    ctx.payload.pop("mp4", None)
    if ctx.video_type == "vod":
        await ctx.update_vod(duration=format_hhmmss(ctx.payload["duration"]))
    ctx.log.info("mp4 ready: %s (%s)", out, format_hhmmss(ctx.payload["duration"]))


def _have_source(ctx: JobContext) -> bool:
    return bool(ctx.payload.get("path")) or ctx.default_mp4.exists()


async def ensure_source(ctx: JobContext) -> None:
    """Pick the full-length MP4: a given path, or a previous download. Without
    either, ``fetch_vod`` and ``finalize`` download the VOD from Twitch again."""
    given = ctx.payload.get("path")
    if given:
        path = Path(given)
        if not path.exists():
            raise StepError(f"{path} does not exist")
        ctx.payload["mp4"] = str(path)
    elif not ctx.default_mp4.exists():
        if ctx.video_type == "live":
            raise StepError(f"live recording {ctx.default_mp4} not found")
        ctx.log.info("no local copy of %s; downloading", ctx.vod_id)
        return
    if not ctx.payload.get("duration"):
        ctx.payload["duration"] = await ffmpeg.probe_duration(ctx.source_mp4)


async def fetch_vod(ctx: JobContext) -> None:
    """One-shot HLS download of a past VOD, unless ensure_source found a source."""
    if not _have_source(ctx):
        await capture(ctx, one_shot=True)


async def split(ctx: JobContext) -> None:
    s = ctx.settings
    vod = await ctx.get_vod()
    duration = await vod_duration(ctx, vod)
    all_parts = planning.plan_parts(duration, file_chapters(ctx, vod), s.restricted_games, s.split_duration)
    if not all_parts:
        # Not a failure: nothing to do but clean up (a kind without cleanup just ends).
        then = "cleanup" if "cleanup" in KINDS[ctx.kind] else None
        raise SkipTo("nothing to upload (VOD is empty or entirely restricted)", then)
    parts = planning.select_parts(all_parts, ctx.payload.get("start_part"), ctx.payload.get("end_part"))
    if not parts:
        raise StepError(f"no parts in range (VOD has {len(all_parts)})")
    skipped = planning.skipped_parts(ctx.payload, all_parts)
    if skipped:
        ctx.payload["skipped_parts"] = sorted(skipped)  # upload's gaps cover them (planning.part_gaps)
        ctx.log.info("gap review: not uploading part(s) %s", ", ".join(map(str, sorted(skipped))))
        parts = [p for p in parts if p.number not in skipped]
        if not parts:
            then = "cleanup" if "cleanup" in KINDS[ctx.kind] else None
            raise SkipTo("nothing to upload: the gap review skipped every part", then)
    done = {p["number"]: p for p in ctx.payload.get("parts", []) if Path(p["path"]).exists()}
    src = ctx.source_mp4
    out: list[dict[str, Any]] = []
    for part in parts:
        if part.number in done:
            out.append(done[part.number])
            continue
        if len(all_parts) == 1 and part.start == 0 and part.end >= duration - 1:
            path = src  # whole video, no cut needed
        else:
            path = ctx.parts_dir / f"{src.stem}-part{part.number}.mp4"
            ctx.log.info(
                "cutting part %d: %s + %s", part.number, format_hhmmss(part.start), format_hhmmss(part.duration)
            )
            await ffmpeg.cut(src, path, part.start, part.duration)
        out.append({"number": part.number, "start": part.start, "end": part.end, "path": str(path)})
        ctx.payload["parts"] = out
        await ctx.save()  # cut parts survive a crash part-way through
        ctx.progress(len(out), len(parts), "parts", f"cut part {part.number} ({len(out)}/{len(parts)})")
    ctx.payload["parts"] = out
    ctx.payload["total_parts"] = len(all_parts)


async def dmca_edit(ctx: JobContext) -> None:
    """Mute / black out claimed ranges. ``dmca`` jobs edit the full source
    (claims are relative to it); ``part_dmca`` jobs edit the single cut part.

    Not idempotent once finished (it would edit the edited file again); the runner
    guarantees a finished step is not re-run."""
    plan = planning.plan_dmca(ctx.payload.get("claims") or [])
    if plan.empty:
        raise StepError("no blocking claims to mute or black out")
    targets = [Path(p["path"]) for p in ctx.payload.get("parts", [])] if ctx.kind == "part_dmca" else [ctx.source_mp4]
    work = ctx.work_dir / "dmca"
    edited: list[Path] = []
    for src in targets:
        cur = src
        if plan.blackout:
            nxt = work / f"{src.stem}-black.mp4"
            ctx.log.info("blackout %s: %s", src.name, ", ".join(f"{a:.0f}-{b:.0f}" for a, b in plan.blackout))
            await ffmpeg.blackout(cur, nxt, plan.blackout, work)
            cur = nxt
        if plan.mute:
            nxt = work / f"{src.stem}-muted.mp4"
            ctx.log.info("muting %d range(s) in %s", len(plan.mute), src.name)
            await ffmpeg.mute(cur, nxt, plan.mute)
            if cur != src:
                cur.unlink(missing_ok=True)
            cur = nxt
        edited.append(cur)
    if ctx.kind == "part_dmca":
        for p, path in zip(ctx.payload["parts"], edited, strict=True):
            p["path"] = str(path)
    else:
        ctx.payload["mp4"] = str(edited[0])
        ctx.payload.pop("parts", None)


async def censor(ctx: JobContext) -> None:
    """Cover the video (blur, black, pixelate or fill, text over it) and silence, muffle or put a library song
    over the audio of the VOD's censor ranges (``vods.censor``, set
    from the dashboard) in the full source, before ``split`` cuts it. A live recording's ranges are
    moved onto its own timeline. Nothing to do without ranges.

    Safe to re-run part-way: it always starts from the source it found the first time (``censor_from``)."""
    vod = await ctx.get_vod()
    ranges = vod.censor or []
    timeline = ctx.payload.get("timeline")
    if ranges and ctx.video_type == "live" and timeline:
        ranges = planning.censor_on_recording(ranges, vod.created_at.timestamp(), timeline)
    plan = planning.plan_censor(ranges)
    if plan.empty:
        ctx.log.info("no censor ranges for %s", ctx.vod_id)
        return
    song_files = _song_files(ctx, plan)  # before any work: a missing song fails the job at once
    src = Path(ctx.payload.setdefault("censor_from", str(ctx.source_mp4)))
    await ctx.save()
    work = ctx.work_dir / "censor"
    cur = src
    if plan.cover:
        nxt = work / f"{src.stem}-covered.mp4"
        spans = ", ".join(
            f"{'+'.join(map(str, how))} {format_hhmmss(a)}-{format_hhmmss(b)}" for a, b, how in plan.cover
        )
        ctx.log.info("covering %s: %s", src.name, spans)
        await ffmpeg.cover(cur, nxt, plan.cover, work)
        cur = nxt
    if plan.audio:
        nxt = work / f"{src.stem}-censored.mp4"
        spans = ", ".join(f"{how} {format_hhmmss(a)}-{format_hhmmss(b)}" for a, b, how in plan.audio)
        ctx.log.info("audio of %s: %s", src.name, spans)
        await ffmpeg.censor_audio(cur, nxt, plan.audio, song_files)
        if cur != src:
            cur.unlink(missing_ok=True)
        cur = nxt
    ctx.payload["mp4"] = str(cur)
    ctx.payload.pop("parts", None)  # cut from the uncensored file


def _song_files(ctx: JobContext, plan: planning.CensorPlan) -> dict[str, Path]:
    """Each song the plan plays -> its file; StepError naming the ranges whose song is gone (it is never
    left out: that would upload the muted audio without anyone choosing it)."""
    files = {sid: songs.path(ctx.settings.data_dir, sid) for sid in plan.songs}
    gone = sorted(sid for sid, f in files.items() if f is None)
    if gone:
        where = ", ".join(f"{format_hhmmss(a)}-{format_hhmmss(b)}" for a, b, how in plan.audio if how.song in gone)
        raise StepRefused(
            f"censor range(s) {where} play song(s) {', '.join(gone)}, no longer in the song library: "
            "pick another song or another audio option for them, then retry"
        )
    return {sid: f for sid, f in files.items() if f is not None}


def _work_dir_of(ctx: JobContext, run: JobRun) -> Path | None:
    try:
        return JobContext(run.id, run.kind, vod_of(run.subject), run.payload, ctx.deps).work_dir
    except (StepError, KeyError):  # no VOD id or stream id yet
        return None


async def _newer_owner(ctx: JobContext) -> int | None:
    """A run that still needs this delayed cleanup's files: one that is active, or one that failed
    since the run that queued the cleanup (a retry needs its files)."""
    if ctx.run is None:
        return None
    me = ctx.run.run
    since = me.parent_id or me.id
    # shortcut: the newest 500 such runs, plenty while failed runs get retried or cancelled.
    for run in await ctx.run.runtime.list(states=[*ACTIVE, "failed"], limit=500):
        # Only a pipeline that ends in its own cleanup step takes the files over.
        ends_in_cleanup = run.kind != "cleanup" and "cleanup" in KINDS.get(run.kind, ())
        if not ends_in_cleanup or (run.state == "failed" and run.id < since):
            continue
        if _work_dir_of(ctx, run) == ctx.work_dir:
            return int(run.id)
    return None


async def _cancel_waiting_cleanups(ctx: JobContext) -> None:
    if ctx.run is None:
        return
    actor = Actor("job", str(ctx.job_id), ctx.kind, "job")
    for run in await ctx.run.runtime.list(states=["queued"], kind="cleanup", limit=500):
        if run.queued_key == str(ctx.work_dir):
            await ctx.run.runtime.cancel(run.id, actor=actor)
            ctx.log.info("cancelled cleanup job %d of the same files", run.id)


async def cleanup(ctx: JobContext) -> None:
    """Remove the job's files, or with ``keep_files_days`` queue a ``cleanup`` run that does it then."""
    s = ctx.settings
    if s.dry_run:
        ctx.log.info("dry run: keeping files in %s", ctx.work_dir)
        return
    if ctx.kind == "cleanup" and (owner := await _newer_owner(ctx)):
        ctx.log.info("keeping files in %s: job %d uses them and queues its own cleanup", ctx.work_dir, owner)
        return
    if ctx.kind != "cleanup" and s.keep_files_days > 0:
        at = dt.datetime.now(dt.UTC) + dt.timedelta(days=s.keep_files_days)
        keep: dict[str, Any] = {k: ctx.payload[k] for k in ("type", "stream_id") if k in ctx.payload}
        await _cancel_waiting_cleanups(ctx)  # an earlier run's, so the files are kept from now on
        child = await ctx.enqueue("cleanup", ctx.vod_id, keep, not_before=at, queued_key=str(ctx.work_dir))
        ctx.log.info("keeping files in %s until %s (cleanup job %d)", ctx.work_dir, f"{at:%Y-%m-%d %H:%M} UTC", child)
        return
    removed: list[Path] = []
    for d in (ctx.parts_dir, ctx.work_dir / "dmca", ctx.work_dir / "censor"):
        if d.exists():
            await asyncio.to_thread(shutil.rmtree, d, True)
            removed.append(d)
    if not s.keep_hls and ctx.hls_dir.exists():
        await asyncio.to_thread(shutil.rmtree, ctx.hls_dir, True)
        removed.append(ctx.hls_dir)
    if not s.keep_mp4 and ctx.default_mp4.exists():
        await asyncio.to_thread(ctx.default_mp4.unlink)  # freeing a multi-GB file can take a while
        removed.append(ctx.default_mp4)
    try:
        ctx.work_dir.rmdir()  # only if empty
    except OSError:
        pass
    ctx.log.info("cleanup removed: %s", ", ".join(p.name for p in removed) or "nothing")
