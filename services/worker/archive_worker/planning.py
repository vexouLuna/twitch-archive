"""Pure functions: chapters, part planning, YouTube titles/descriptions, DMCA.

Kept free of I/O so they are easy to unit test.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from dataclasses import dataclass
from fractions import Fraction
from typing import Any
from zoneinfo import ZoneInfo

from archive_common.config import TITLE_FIELDS, check_title
from archive_common.serialize import box_art_image
from archive_common.timeutil import format_hhmmss

# ── Chapters ──────────────────────────────────────────────────────────────
#
# Stored shape (kept from the legacy API; the frontend depends on it):
#   {gameId, name, image, duration, start, end, restricted}
# where ``duration`` is the chapter *start* as "HH:MM:SS" and ``end`` is the
# chapter *length* in seconds.

# What ``restricted_games`` (and the API's /v1/games-played) calls a chapter with no Twitch category:
# its ``name`` is null, so listing this name is how those chapters get cut.
NO_CATEGORY = "No category"


def chapters_from_moments(
    edges: list[dict[str, Any]], vod_duration: float, restricted_games: list[str]
) -> list[dict[str, Any]]:
    out = []
    for edge in edges:
        node = edge.get("node") or {}
        game = (node.get("details") or {}).get("game")
        pos_ms = node.get("positionMilliseconds") or 0
        dur_ms = node.get("durationMilliseconds") or 0
        start = pos_ms / 1000
        name = game.get("displayName") if game else None
        out.append(
            chapter(
                game.get("id") if game else None,
                name,
                game.get("boxArtURL") if game else None,
                start,
                dur_ms / 1000 if dur_ms else vod_duration - start,
                restricted_game(name, restricted_games),
            )
        )
    return fill_gaps(out, vod_duration, restricted_games)


GAP_TOLERANCE = 1.0  # seconds between two chapters that are rounding, not a stretch without one


def fill_gaps(chapters: list[dict[str, Any]], vod_duration: float, restricted_games: list[str]) -> list[dict[str, Any]]:
    """The chapters in order, with a "No category" chapter wherever none covers the VOD. Twitch leaves
    a stretch without a category out of a VOD's moments, and an uncovered stretch is uploaded, so
    without these listing "No category" in ``restricted_games`` would not cut it."""
    out: list[dict[str, Any]] = []
    t = 0.0
    for ch in sorted(chapters, key=lambda c: float(c.get("start") or 0)):
        start = float(ch.get("start") or 0)
        if start - t > GAP_TOLERANCE:
            out.append(chapter(None, None, None, t, start - t, restricted_game(None, restricted_games)))
        out.append(ch)
        t = max(t, start + float(ch.get("end") or 0))
    if out and vod_duration - t > GAP_TOLERANCE:
        out.append(chapter(None, None, None, t, vod_duration - t, restricted_game(None, restricted_games)))
    return out


def merge_short_chapters(
    chapters: list[dict[str, Any]], min_seconds: float, into_next: bool, restricted_games: list[str]
) -> list[dict[str, Any]]:
    """Chapters shorter than ``min_seconds`` (a mistaken category change) absorbed by a neighbour: the following
    chapter, or the previous one when ``into_next`` is off; the first or last falls back to its only neighbour,
    and a VOD with one chapter is left alone. The absorbing chapter keeps its game and grows over the span; its
    ``restricted`` is its own, so the absorbing game decides: a short chapter merged into a restricted game
    is cut with it, and a short restricted one merged into an unrestricted game is uploaded. A "No category" gap
    counts like any other chapter. 0 turns it off. Running it again changes nothing.
    Remember ``end`` is a LENGTH: a chapter's end time is ``start + end``."""
    if min_seconds <= 0 or len(chapters) < 2:
        return chapters
    out = [dict(c) for c in chapters]
    changed = False
    i = 0
    while i < len(out) and len(out) > 1:
        ch = out[i]
        if float(ch.get("end") or 0) >= min_seconds:
            i += 1
            continue
        order = (i + 1, i - 1) if into_next else (i - 1, i + 1)
        j = next(j for j in order if 0 <= j < len(out))
        a, b = out[min(i, j)], out[max(i, j)]
        start = float(a.get("start") or 0)
        stop = max(start + float(a.get("end") or 0), float(b.get("start") or 0) + float(b.get("end") or 0))
        keeper = out[j]
        merged = keeper | {
            "duration": format_hhmmss(start),
            "start": num_seconds(start),
            "end": num_seconds(stop - start),
            "restricted": is_restricted(keeper, restricted_games),
        }
        out[min(i, j) : max(i, j) + 1] = [merged]
        changed = True
        i = min(i, j)  # the merged span may still be short
    return out if changed else chapters


def single_chapter(
    game: dict[str, Any] | None, box_art: str | None, vod_duration: float, restricted_games: list[str]
) -> dict[str, Any]:
    name = game.get("displayName") if game else None
    return chapter(
        game.get("id") if game else None,
        name,
        box_art_image(box_art),
        0,
        vod_duration,
        restricted_game(name, restricted_games),
    )


def chapter(
    game_id: str | None, name: str | None, image: str | None, start: float, length: float, restricted: bool
) -> dict[str, Any]:
    """One chapter in the legacy shape (see above: ``duration`` is the start, ``end`` the length)."""
    return {
        "gameId": game_id,
        "name": name,
        "image": image,
        "duration": format_hhmmss(start),
        "start": num_seconds(start),
        "end": num_seconds(length),
        "restricted": restricted,
    }


def num_seconds(v: float) -> int | float:
    v = round(float(v), 3)
    return int(v) if v.is_integer() else v


def restricted_game(name: str | None, restricted_games: list[str]) -> bool:
    """Whether chapters of this game are left out of uploads; ``None`` is a chapter with no category."""
    return (name or NO_CATEGORY) in restricted_games


def is_restricted(chapter: dict[str, Any], restricted_games: list[str]) -> bool:
    return bool(chapter.get("restricted")) or restricted_game(chapter.get("name"), restricted_games)


# ── Live recordings ───────────────────────────────────────────────────────
#
# A live recording is not on the VOD's timeline: it starts after the stream does, and ad breaks,
# reconnects and restarts leave holes in it. Its ``timeline`` maps it to wall-clock time, from the
# segments' EXT-X-PROGRAM-DATE-TIME: [recording start, wall-clock start (epoch s), length] for each
# stretch recorded without a gap. The VOD's own time is wall-clock time since ``vods.created_at``.

TIMELINE_TOLERANCE = 1.0  # seconds of clock jitter between segments that are not a gap
GAP_REVIEW_SECONDS = 300  # a hole this long (a server outage, not an ad break) pauses the live job for review


def timeline_holes(timeline: list[list[float]]) -> list[tuple[float, float, float]]:
    """(recording seconds, wall-clock start, seconds missing) of each hole between the timeline's stretches:
    where the recording jumps ahead in wall-clock time by more than TIMELINE_TOLERANCE."""
    holes: list[tuple[float, float, float]] = []
    if not timeline:
        return holes
    end = timeline[0][1] + timeline[0][2]
    for rec, wall, length in timeline[1:]:
        if wall - end > TIMELINE_TOLERANCE:
            holes.append((rec, round(end, 3), round(wall - end, 3)))
        end = max(end, wall + length)
    return holes


def part_at(parts: list[Part], rec: float) -> int | None:
    """The number of the part that holds recording second ``rec`` (the later one on a boundary, the last one at
    the end); None for a second no part holds (a restricted chapter, cut from every upload)."""
    return next(
        (p.number for p in parts if p.start <= rec < p.end),
        parts[-1].number if parts and rec == parts[-1].end else None,
    )


def skipped_parts(payload: dict[str, Any], parts: list[Part]) -> set[int]:
    """The parts of a live job holding a hole its gap review (steps/gaps.py) chose to skip, each found by its
    wall-clock start in the job's timeline as it is now (after any fill)."""
    skip = [h["wall"] for h in (payload.get("gap_review") or {}).get("holes") or [] if h.get("decision") == "skip"]
    out: set[int] = set()
    for rec, wall, _ in timeline_holes(payload.get("timeline") or []):
        if any(abs(wall - w) <= TIMELINE_TOLERANCE for w in skip) and (n := part_at(parts, rec)) is not None:
            out.add(n)
    return out


COMPILE_MAX = (1920, 1080, 60)


def video_target(sources: list[tuple[int, int, str]]) -> tuple[int, int, str]:
    """What a compile's windows are all converted to: the largest resolution (by pixels) and the highest
    frame rate among its sources (``(width, height, ffprobe rate)`` each), but no more than 1080p60 (scaled
    down to fit, aspect ratio kept), even sizes for H.264."""
    w, h, _ = max(sources, key=lambda s: (s[0] * s[1], s[1]))
    rate = max((s[2] for s in sources), key=Fraction)
    max_w, max_h, max_rate = COMPILE_MAX
    f = min(1.0, max_w / w, max_h / h)
    w, h = int(w * f), int(h * f)
    return w + w % 2, h + h % 2, rate if Fraction(rate) <= max_rate else f"{max_rate}/1"


def recording_timeline(segments: list[tuple[float, float | None]]) -> list[list[float]]:
    """(duration, wall-clock start or None) of each recorded segment, in order -> the spans.
    An untimed segment continues the span before it; none timed at all (old recordings) gives []."""
    spans: list[list[float]] = []
    rec = 0.0
    for duration, wall in segments:
        if spans and (wall is None or abs(wall - (spans[-1][1] + spans[-1][2])) <= TIMELINE_TOLERANCE):
            spans[-1][2] += duration
        elif wall is not None:
            spans.append([rec, wall, duration])
        rec += duration
    return [[round(r, 3), round(w, 3), round(n, 3)] for r, w, n in spans]


def recording_time(vod_seconds: float, vod_start: float, timeline: list[list[float]]) -> float:
    """Where ``vod_seconds`` into the VOD is in the recording. A moment that was not recorded
    maps to the next one that was (the recording's end, past the last)."""
    wall = vod_start + vod_seconds
    for rec, start, length in timeline:
        if wall < start:
            return rec
        if wall <= start + length:
            return rec + (wall - start)
    rec, _, length = timeline[-1]
    return rec + length


def chapters_on_recording(
    chapters: list[dict[str, Any]] | None, vod_start: float, timeline: list[list[float]]
) -> list[dict[str, Any]]:
    """The VOD's chapters moved onto a live recording; one that was not recorded at all is left out."""
    out = []
    for ch in chapters or []:
        s = float(ch.get("start") or 0)
        a = recording_time(s, vod_start, timeline)
        b = recording_time(s + float(ch.get("end") or 0), vod_start, timeline)
        if b > a:
            out.append(ch | {"duration": format_hhmmss(a), "start": num_seconds(a), "end": num_seconds(b - a)})
    return out


def recording_gaps(
    duration: float,
    vod_start: float,
    timeline: list[list[float]],
    cuts: list[tuple[float, float]],
    part_lengths: list[float],
) -> list[list[list[float]]]:
    """Each part's ``gaps``: [seconds into the part, VOD seconds missing there] for every stretch of
    the VOD the recording missed after its first frame (ad breaks, reconnects, an early end), less
    the cuts (restricted chapters, already out of every upload). What is missing before the first
    frame stays the timeline's ``delay``. Times are VOD seconds; ``cuts`` are (start, end)."""
    gaps: list[list[list[float]]] = [[] for _ in part_lengths]
    if not timeline or not part_lengths:
        return gaps
    covered = [(w - vod_start, w - vod_start + n) for _, w, n in timeline]
    holes, t = [], covered[0][1]
    for s, e in covered[1:]:
        if s - t > TIMELINE_TOLERANCE:
            holes.append((t, s))
        t = max(t, e)
    if duration - t > TIMELINE_TOLERANCE:
        holes.append((t, float(duration)))
    holes = _subtract(holes, cuts)
    missing = _union([(0.0, covered[0][0]), *cuts, *holes])
    starts = [sum(part_lengths[:i]) for i in range(len(part_lengths))]
    for s, e in holes:
        u = s - sum(max(0.0, min(b, s) - a) for a, b in missing)  # upload time where the hole starts
        i = next((i for i in range(len(starts)) if u <= starts[i] + part_lengths[i] + 0.001), len(starts) - 1)
        at = min(max(0.0, u - starts[i]), part_lengths[i])
        gaps[i].append([num_seconds(at), num_seconds(e - s)])
    return gaps


def _union(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for s, e in sorted(x for x in spans if x[1] > x[0]):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _subtract(spans: list[tuple[float, float]], minus: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out = []
    for s, e in spans:
        pieces = [(s, e)]
        for a, b in minus:
            pieces = [p for lo, hi in pieces for p in ((lo, min(hi, a)), (max(lo, b), hi)) if p[1] - p[0] > 0.001]
        out += [p for p in pieces if p[1] - p[0] > TIMELINE_TOLERANCE]
    return out


# ── Parts ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Part:
    number: int  # 1-based
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def part_gaps(
    vod_seconds: float,
    vod_start: float,
    chapters: list[dict[str, Any]] | None,
    restricted_games: list[str],
    timeline: list[list[float]],
    parts: list[Part],
    skipped: Collection[int] = (),
) -> dict[int, list[list[float]]]:
    """Part number -> its upload's ``gaps`` (recording_gaps), for parts cut from a live recording.
    ``parts`` are every part of the recording, in order; a part without gaps is left out. A ``skipped``
    part (not uploaded: the gap review's "skip") is all a gap of the next uploaded part, at its start (of
    the one before, at its end, when none follows), since players lay a track's uploads end to end."""
    if not vod_seconds or not timeline or not parts:
        return {}
    cuts = [
        (float(c.get("start") or 0), float(c.get("start") or 0) + float(c.get("end") or 0))
        for c in chapters or []
        if is_restricted(c, restricted_games)
    ]
    gaps = dict(
        zip(
            (p.number for p in parts),
            recording_gaps(vod_seconds, vod_start, timeline, cuts, [p.duration for p in parts]),
            strict=True,
        )
    )
    carry = 0.0  # VOD seconds of the skipped parts since the last uploaded one
    last: Part | None = None
    for p in parts:
        if p.number in skipped:
            carry += p.duration + sum(n for _, n in gaps.pop(p.number))
        elif carry:
            gaps[p.number].insert(0, [0, num_seconds(carry)])
            carry = 0.0
        if p.number not in skipped:
            last = p
    if carry and last:
        gaps[last.number].append([num_seconds(last.duration), num_seconds(carry)])
    return {n: g for n, g in gaps.items() if g}


def plan_parts(
    duration: float,
    chapters: list[dict[str, Any]] | None,
    restricted_games: list[str],
    split_duration: int,
    min_part: float = 1.0,
) -> list[Part]:
    """Split [0, duration) into parts of at most ``split_duration`` seconds,
    skipping restricted-game chapters entirely (a part never spans one)."""
    blocked: list[tuple[float, float]] = []
    for ch in chapters or []:
        if is_restricted(ch, restricted_games):
            s = float(ch.get("start") or 0)
            blocked.append((s, s + float(ch.get("end") or 0)))
    blocked.sort()

    allowed: list[tuple[float, float]] = []
    cursor = 0.0
    for s, e in blocked:
        if s > cursor:
            allowed.append((cursor, min(s, duration)))
        cursor = max(cursor, e)
    if cursor < duration:
        allowed.append((cursor, duration))

    parts: list[Part] = []
    for a, b in allowed:
        t = a
        while b - t >= min_part:
            e = min(t + split_duration, b)
            parts.append(Part(len(parts) + 1, t, e))
            t = e
    return parts


def select_parts(parts: list[Part], start_part: int | None, end_part: int | None) -> list[Part]:
    """``start_part``/``end_part`` are 1-based and inclusive."""
    lo = start_part or 1
    hi = end_part or len(parts)
    return [p for p in parts if lo <= p.number <= hi]


# ── YouTube metadata ──────────────────────────────────────────────────────


def local_date(created_at: dt.datetime, tz: str) -> str:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=dt.UTC)
    return created_at.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d")


__all__ = ["TITLE_FIELDS", "check_title"]  # also used from here (runtime_settings, tests)


def video_title(
    template: str,
    channel: str,
    kind: str,
    created_at: dt.datetime,
    tz: str,
    part: int,
    total_parts: int,
    vod_title: str | None = None,
) -> str:
    """``template`` filled in (TITLE_FIELDS; ``title`` is the VOD's own), and " PART n" when there are several."""
    label = "Live VOD" if kind == "live" else "VOD"
    date = local_date(created_at, tz)
    title = template.format(channel=channel, label=label, date=date, title=(vod_title or "").strip()).strip()
    if total_parts > 1:
        title += f" PART {part}"
    return title[:100]


def custom_title(title: str | None, part: int, total_parts: int) -> str:
    """A custom upload's title as typed, with " (part n/N)" when it is cut in several, within YouTube's 100."""
    suffix = f" (part {part}/{total_parts})" if total_parts > 1 else ""
    return (title or "Video").strip()[: 100 - len(suffix)].rstrip() + suffix


def base_description(domain: str, vod_id: str, stream_title: str | None, extra: str) -> str:
    clean = (stream_title or "").replace("<", "").replace(">", "")
    return f"Chat Replay: https://{domain}/youtube/{vod_id}\nStream Title: {clean}\n{extra}"


def chapter_lines(chapters: list[dict[str, Any]] | None, part: Part, restricted_games: list[str]) -> list[str]:
    lines = []
    for ch in chapters or []:
        if is_restricted(ch, restricted_games):
            continue
        s = float(ch.get("start") or 0)
        e = s + float(ch.get("end") or 0)
        if s < part.end and e > part.start:
            lines.append(f"{format_hhmmss(max(0.0, s - part.start))} {ch.get('name') or 'Unknown'}")
    return lines


def part_games(chapters: list[dict[str, Any]] | None, part: Part, restricted_games: list[str]) -> list[str]:
    """The games played in ``part``, in order, each once (what ``chapter_lines`` lists, without the times)."""
    names: list[str] = []
    for ch in chapters or []:
        s = float(ch.get("start") or 0)
        e = s + float(ch.get("end") or 0)
        name = str(ch.get("name") or "").strip()
        if name and name not in names and s < part.end and e > part.start and not is_restricted(ch, restricted_games):
            names.append(name)
    return names


def full_description(
    base: str,
    this_part: int,
    siblings: list[dict[str, Any]],
    chapters: list[str],
) -> str:
    """Rebuilt from scratch every time, so re-running describe is idempotent."""
    part_lines = [
        f"PART {s['part']}: https://youtube.com/watch?v={s['id']}"
        for s in sorted(siblings, key=lambda s: s.get("part") or 0)
        if s.get("part") != this_part
    ]
    text = ""
    if part_lines:
        text += "\n".join(part_lines) + "\n\n"
    text += base
    if chapters:
        text += "\n\n" + "\n".join(chapters)
    return text[:5000]


def privacy(kind: str, public: bool, live_record: bool, compiled_public: bool = False) -> str:
    """``public`` applies to the main copy only: the live copy when live_record is on, the VOD
    copy otherwise. multi_track only adds the VOD copy as an unlisted second upload. A compiled
    synthetic VOD has its own setting (``compiled_public``)."""
    if kind == "compiled":
        return "public" if compiled_public else "unlisted"
    main = "live" if live_record else "vod"
    return "public" if public and kind == main else "unlisted"


def youtube_thumbnail(video_id: str) -> str:
    """YouTube's default thumbnail, for when the API gave none."""
    return f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def upsert_youtube_entry(entries: list[dict[str, Any]] | None, entry: dict[str, Any]) -> list[dict]:  # type: ignore[type-arg]
    out = [e for e in (entries or []) if not (e.get("type") == entry["type"] and e.get("part") == entry["part"])]
    out.append(entry)
    out.sort(key=lambda e: (e.get("type") != "vod", e.get("part") or 0))
    return out


# ── DMCA ──────────────────────────────────────────────────────────────────

BLOCKING_POLICIES = {"POLICY_TYPE_GLOBAL_BLOCK", "POLICY_TYPE_MOSTLY_GLOBAL_BLOCK", "POLICY_TYPE_BLOCK"}


@dataclass(frozen=True)
class DmcaPlan:
    mute: list[tuple[float, float]]
    blackout: list[tuple[float, float]]

    @property
    def empty(self) -> bool:
        return not self.mute and not self.blackout


def plan_dmca(claims: list[dict[str, Any]]) -> DmcaPlan:
    """Turn YouTube Studio claim objects into mute / blackout ranges."""
    mute: list[tuple[float, float]] = []
    black: list[tuple[float, float]] = []
    for claim in claims:
        policy = ((claim.get("claimPolicy") or {}).get("primaryPolicy") or {}).get("policyType")
        if policy not in BLOCKING_POLICIES:
            continue
        details = claim.get("matchDetails") or {}
        start = float(details.get("longestMatchStartTimeSeconds") or 0)
        length = float(details.get("longestMatchDurationSeconds") or 0)
        if length <= 0:
            continue
        rng = (start, start + length)
        kind = claim.get("type")
        if kind in ("CLAIM_TYPE_AUDIO", "CLAIM_TYPE_AUDIOVISUAL"):
            mute.append(rng)
        if kind in ("CLAIM_TYPE_VISUAL", "CLAIM_TYPE_AUDIOVISUAL"):
            black.append(rng)
    return DmcaPlan(_merge(mute), _merge(black))


def split_by_windows(
    ranges: list[tuple[float, float]], offset: float | None, windows: list[tuple[float, float]]
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """``ranges`` (seconds of a file starting ``offset`` seconds into its VOD) split into those that overlap
    one of ``windows`` (the VOD's time) and the rest, each unchanged. ``offset`` None (where the file sits
    is unknown) counts every range as overlapping."""
    inside: list[tuple[float, float]] = []
    outside: list[tuple[float, float]] = []
    for a, b in ranges:
        hit = offset is None or any(a + offset < end and b + offset > start for start, end in windows)
        (inside if hit else outside).append((a, b))
    return inside, outside


def _merge(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


# ── Censor (vods.censor) ──────────────────────────────────────────────────

# Ranges apply in list order, each on top of what the ones before it made, for video and audio alike.
COVER_VIDEOS = ("blur", "pixelate", "color", "black")


@dataclass(frozen=True)
class Cover:
    """One way a clip is covered: ``video`` over the whole frame, or only ``region`` (x, y, w, h fractions
    of the frame from its top-left corner); ``color`` (#rrggbb) for a ``color`` fill; ``text`` drawn over it."""

    video: str
    color: str | None = None
    region: tuple[float, float, float, float] | None = None
    text: str | None = None

    def __str__(self) -> str:
        what = self.color if self.video == "color" and self.color else self.video
        return (f"{what} box" if self.region else what) + (" + text" if self.text else "")


Covers = tuple[Cover, ...]


@dataclass(frozen=True)
class Sound:
    """What a stretch of audio gets: ``mute`` (silence), ``muffle`` (a low-pass), or ``song`` (the
    library song ``song`` looped over it at ``volume``, 0 to 1, the stream's own audio silenced)."""

    audio: str
    song: str | None = None
    volume: float = 1.0

    def __str__(self) -> str:
        return f"song {self.song} at {self.volume:g}" if self.audio == "song" else self.audio


@dataclass(frozen=True)
class CensorPlan:
    cover: list[tuple[float, float, Covers]]  # (start, end, how), sorted, not overlapping; how in list order
    audio: list[tuple[float, float, Sound]]  # (start, end, what), in list order, may overlap

    @property
    def empty(self) -> bool:
        return not self.cover and not self.audio

    @property
    def songs(self) -> list[str]:
        """The library songs the plan plays, each once."""
        return list(dict.fromkeys(s.song for _, _, s in self.audio if s.song))


def _cover_of(r: dict[str, Any]) -> Cover:
    region = r.get("region")
    box = (float(region["x"]), float(region["y"]), float(region["w"]), float(region["h"])) if region else None
    return Cover(r["video"], r.get("color") if r["video"] == "color" else None, box, r.get("text") or None)


def _sound_of(r: dict[str, Any]) -> Sound:
    """A muting range's sound: ``audio`` absent is silence (what ``mute`` always meant)."""
    audio = r.get("audio") or "mute"
    if audio == "song":
        return Sound("song", str(r["song"]), float(r.get("volume", 1.0)))
    return Sound(audio)


def _stretches[T](spans: list[tuple[float, float, T]], pick: Any) -> list[tuple[float, float, Any]]:
    """Overlapping ``spans`` cut into stretches that don't overlap, each given ``pick(what is over it)``,
    with neighbours that got the same joined."""
    points = sorted({p for a, b, _ in spans for p in (a, b)})
    out: list[tuple[float, float, Any]] = []
    for a, b in zip(points, points[1:], strict=False):
        found = [w for s, e, w in spans if s <= a and b <= e]
        if not found:
            continue
        how = pick(found)
        if out and out[-1][1] == a and out[-1][2] == how:
            out[-1] = (out[-1][0], b, how)
        else:
            out.append((a, b, how))
    return out


def plan_censor(ranges: list[dict[str, Any]] | None) -> CensorPlan:
    """``vods.censor`` ranges (on the file's timeline) -> what to cover and what to do to the audio.
    Ranges apply in list order, each on top of the ones before it: a stretch of video gets every cover over it,
    drawn in list order (a later one over an earlier one, whole-frame or box); the audio gets each range's sound
    in list order over the whole file (``ffmpeg.sound_args``), so a song after a mute plays, a mute after a song
    silences it, and a muffle after a song muffles the song."""
    covers: list[tuple[float, float, Cover]] = []
    sounds: list[tuple[float, float, Sound]] = []
    for r in ranges or []:
        a, b = float(r["start"]), float(r["end"])
        if b <= a:
            continue
        if r.get("video") in COVER_VIDEOS:
            covers.append((a, b, _cover_of(r)))
        if r.get("mute"):
            sounds.append((a, b, _sound_of(r)))
    return CensorPlan(_stretches(covers, tuple), sounds)


def censor_on_recording(
    ranges: list[dict[str, Any]] | None, vod_start: float, timeline: list[list[float]]
) -> list[dict[str, Any]]:
    """The VOD's censor ranges moved onto a live recording; one that was not recorded at all is left out."""
    out = []
    for r in ranges or []:
        a = recording_time(float(r["start"]), vod_start, timeline)
        b = recording_time(float(r["end"]), vod_start, timeline)
        if b > a:
            out.append(r | {"start": num_seconds(a), "end": num_seconds(b)})
    return out
