"""A live recording's long gaps: found, skipped as whole parts (a gap of the next upload), filled from the VOD."""

import json

import pytest
import respx
from archive_worker import ffmpeg, planning
from archive_worker.context import StepRefused
from archive_worker.steps import capture as cap

# Live job 1293 (keeki, 2026-12-06): a worker outage of 1627 s at 12:56 in the recording, ad breaks after.
TIMELINE = [
    [0.0, 1796522402.771, 25737.45],
    [25737.45, 1796548141.304, 20830.033],
    [46567.483, 1796570598.254, 48823.917],
    [95391.4, 1796619424.17, 13.133],
    [95404.533, 1796619434.319, 12.667],
    [95417.2, 1796619444.986, 20.3],
    [95437.5, 1796619463.286, 6.866],
    [95444.366, 1796619471.302, 2.967],
    [95447.333, 1796619473.236, 24.133],
    [95471.466, 1796619494.452, 2.0],
    [95473.466, 1796619494.452, 22.05],
    [95495.516, 1796619514.486, 5139.45],
    [100634.966, 1796624656.586, 6.534],
    [100641.5, 1796624664.586, 22.05],
    [100663.55, 1796624688.636, 68.983],
    [100732.533, 1796624756.254, 13718.101],
]
RECORDING = 114434.652333
VOD_SECONDS = 116072.554667
VOD_START = 1796522406.0
PARTS = [planning.Part(i + 1, i * 10800, min((i + 1) * 10800, RECORDING)) for i in range(11)]


def test_the_outage_is_the_one_long_hole():
    holes = planning.timeline_holes(TIMELINE)
    long = [h for h in holes if h[2] >= planning.GAP_REVIEW_SECONDS]
    assert long == pytest.approx([(46567.483, 1796568971.337, 1626.917)])
    assert all(h[2] < 3 for h in holes if h not in long)  # the rest are ad breaks
    assert planning.part_at(PARTS, 46567.483) == 5
    assert planning.part_at(PARTS, 10800) == 2  # a boundary is the later part's
    assert planning.part_at(PARTS, RECORDING) == 11


def _review(decision):
    return {"gap_review": {"holes": [{"wall": 1796568971.337, "seconds": 1626.917, "decision": decision}]}}


def test_skip_leaves_out_the_part_of_the_hole_and_its_time_is_a_gap_of_the_next():
    payload = {"timeline": TIMELINE, **_review("skip")}
    assert planning.skipped_parts(payload, PARTS) == {5}
    assert planning.skipped_parts({"timeline": TIMELINE, **_review(None)}, PARTS) == set()

    every = planning.part_gaps(VOD_SECONDS, VOD_START, [], [], TIMELINE, PARTS)
    gaps = planning.part_gaps(VOD_SECONDS, VOD_START, [], [], TIMELINE, PARTS, {5})
    assert 5 not in gaps
    missed = 10800 + sum(n for _, n in every[5])
    assert gaps[6][0] == [0, pytest.approx(missed, abs=0.01)]
    assert gaps[6][1:] == every.get(6, [])
    # The track still adds up to the VOD: the uploads plus their gaps are as long as with every part.
    total = sum(p.duration for p in PARTS if p.number != 5) + sum(n for g in gaps.values() for _, n in g)
    assert total == pytest.approx(RECORDING + sum(n for g in every.values() for _, n in g), abs=0.01)


def test_a_skipped_last_part_is_a_gap_at_the_end_of_the_one_before():
    gaps = planning.part_gaps(VOD_SECONDS, VOD_START, [], [], TIMELINE, PARTS, {10, 11})
    every = planning.part_gaps(VOD_SECONDS, VOD_START, [], [], TIMELINE, PARTS)
    tail = PARTS[9].duration + PARTS[10].duration + sum(n for k in (10, 11) for _, n in every.get(k, []))
    assert gaps[9][-1] == [10800, pytest.approx(tail, abs=0.01)]
    assert 10 not in gaps and 11 not in gaps


@respx.mock
async def test_fill_puts_the_vod_segments_whose_middle_is_in_the_hole(make_ctx, monkeypatch):
    ctx = make_ctx("live", "100", {"type": "live", "stream_id": "555"})
    d = ctx.hls_dir
    d.mkdir(parents=True)
    start = 1000.0
    rows = [{"name": f"{i:09d}.ts", "duration": 2.0, "disc": False, "pdt": start + 2 * i} for i in range(5)]
    rows += [{"name": f"{i:09d}.ts", "duration": 2.0, "disc": False, "pdt": start + 2 * i} for i in range(15, 18)]
    (d / "segments.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    vod = "#EXTM3U\n" + "".join(f"#EXTINF:2.000,\n{n}.ts\n" for n in range(20)) + "#EXT-X-ENDLIST\n"

    async def variant(_ctx):
        return "https://vod.example/chunked/index-dvr.m3u8", vod

    async def same(_path):
        return [{"codec_type": "video", "codec_name": "h264"}]

    monkeypatch.setattr(cap, "_resolve_variant", variant)
    monkeypatch.setattr(ffmpeg, "stream_format", same)
    for n in range(20):
        respx.get(f"https://vod.example/chunked/{n}.ts").respond(200, content=b"v")

    added = await cap.fill_from_vod(ctx, [(start + 10, start + 30)], start)

    assert added == 20
    names = [json.loads(line)["name"] for line in (d / "segments.jsonl").read_text().splitlines()]
    assert names[5:15] == [f"vod-{n}.ts" for n in range(5, 15)]
    assert ctx.payload["timeline"] == [[0.0, start, 36.0]]  # one stretch: the hole is gone
    assert (d / "index.m3u8").read_text().count("#EXT-X-DISCONTINUITY") == 2
    # A re-run (a crash before the job saved the hole as filled) adds nothing twice.
    assert await cap.fill_from_vod(ctx, [(start + 10, start + 30)], start) == 0
    assert len((d / "segments.jsonl").read_text().splitlines()) == 18


@respx.mock
async def test_fill_refuses_a_vod_copy_encoded_otherwise(make_ctx, monkeypatch):
    ctx = make_ctx("live", "100", {"type": "live", "stream_id": "556"})
    d = ctx.hls_dir
    d.mkdir(parents=True)
    rows = [{"name": f"{i:09d}.ts", "duration": 2.0, "disc": False, "pdt": 1000.0 + 2 * i} for i in (0, 10)]
    (d / "segments.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    async def variant(_ctx):
        return (
            "https://vod.example/v/index-dvr.m3u8",
            "#EXTM3U\n#EXTINF:2.000,\n0.ts\n#EXTINF:2.000,\n1.ts\n#EXTINF:2.000,\n2.ts\n",
        )

    async def probe(path):
        return [{"codec_type": "video", "height": 1080 if path.name.startswith("vod-") else 720}]

    monkeypatch.setattr(cap, "_resolve_variant", variant)
    monkeypatch.setattr(ffmpeg, "stream_format", probe)
    first = respx.get("https://vod.example/v/1.ts").respond(200, content=b"v")
    rest = respx.get("https://vod.example/v/2.ts").respond(200, content=b"v")

    with pytest.raises(StepRefused, match="not encoded as the live recording"):
        await cap.fill_from_vod(ctx, [(1002.0, 1006.0)], 1000.0)
    assert first.called and not rest.called  # refused before fetching the rest
    assert len((d / "segments.jsonl").read_text().splitlines()) == 2
