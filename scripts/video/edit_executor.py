"""Render recipes into finished 1080x1920 shorts.

  1. cuts.py      which slices of speech stay
  2. reframe.py   how each camera shot fills the frame
  3. captions.py  words timed to the new timeline
  4. here         picture pieces, one continuous audio track, one final encode

Audio is spliced as samples rather than per-piece AAC files, which clicked at
every join and drifted against the picture. Captions, loudness and the final
compression happen together, so the picture is only compressed once for real
instead of three times at "ultrafast".
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

os.environ.setdefault("PYTHONIOENCODING", "utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

from config.clip_length import clip_length
from config.show_style import load_resolved
from scripts.video.captions import FONT_DIR, output_words, write_captions
from scripts.video.cuts import keep_ranges, split_at, words_in
from scripts.video.edit_quality import evaluate, summarize
from scripts.video.recipe import EDITS_FILE, check_length, default_recipe
from scripts.video.reframe import analyze, plan_shots, probe, video_filter
from utils.brand_settings import load_brand

OUTPUT = PROJECT_ROOT / "output"
SHORTS_DIR = OUTPUT / "final_shorts"
SUBTITLE_DIR = OUTPUT / "subtitles"
AUDIO_RATE = 48000
JUMP_ZOOM = 1.10  # alternate framing across a jump cut so it reads as an angle change
GRADE = "eq=contrast=1.04:saturation=1.08"


def load_json(path: Path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _say(msg):
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        print(str(msg).encode("ascii", "replace").decode("ascii"), flush=True)


def _ffmpeg(args, cwd=None):
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(cwd) if cwd else None,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "").strip()[-1500:] or f"ffmpeg exit {result.returncode}")


def output_fps(info):
    """Keep film/PAL/NTSC rates. Everything else becomes 30."""
    fps = info.get("fps") or 30.0
    return fps if 23.0 <= fps <= 30.5 else 30.0


def read_audio(source, start, end):
    """Float stereo samples for a window, or None if the source is silent."""
    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(source),
            "-vn", "-ac", "2", "-ar", str(AUDIO_RATE), "-f", "s16le", "pipe:1",
        ],
        capture_output=True,
    )
    data = np.frombuffer(proc.stdout or b"", dtype=np.int16)
    if len(data) < 2:
        return None
    return data[: len(data) // 2 * 2].reshape(-1, 2).astype(np.float32) / 32768.0


def splice_audio(audio, pieces, origin):
    """Join the kept slices with 6 ms fades: inaudible, but no clicks."""
    out, clock = [], 0.0
    fade = int(AUDIO_RATE * 0.006)
    for i, piece in enumerate(pieces):
        # Lengths come from the running total so rounding never accumulates.
        begin = int(round(clock * AUDIO_RATE))
        clock += piece["src_end"] - piece["src_start"]
        size = int(round(clock * AUDIO_RATE)) - begin
        at = int(round((piece["src_start"] - origin) * AUDIO_RATE))
        chunk = np.zeros((size, 2), dtype=np.float32)
        have = audio[max(0, at):max(0, at) + size]
        chunk[: len(have)] = have
        joined = i > 0 and abs(pieces[i - 1]["src_end"] - piece["src_start"]) < 0.002
        carries_on = i + 1 < len(pieces) and abs(pieces[i + 1]["src_start"] - piece["src_end"]) < 0.002
        ramp = np.linspace(0, 1, fade, dtype=np.float32)[:, None]
        if not joined and size > fade * 2:
            chunk[:fade] *= ramp
        if not carries_on and size > fade * 2:
            chunk[-fade:] *= ramp[::-1]
        out.append(chunk)
    return np.concatenate(out)


def write_wav(samples, dest):
    import wave

    with wave.open(str(dest), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(AUDIO_RATE)
        wav.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def zoom_plan(recipe, plan, ranges, start, end):
    """Director punch-ins, plus a framing change on every other jump cut."""
    if not recipe.get("zooms"):
        return []
    zooms = []
    for punch in (plan or {}).get("punch_ins") or []:
        try:
            at, dur = float(punch["at_src"]), float(punch.get("duration") or 0.8)
            zoom = min(1.28, max(1.05, float(punch.get("zoom") or 1.15)))
        except (KeyError, TypeError, ValueError):
            continue
        if start <= at < end:
            zooms.append({"start": at, "end": at + max(0.9, dur), "zoom": zoom})
    for i, (a, b) in enumerate(ranges):
        if i % 2 == 1:
            zooms.append({"start": a, "end": b, "zoom": JUMP_ZOOM})
    return zooms


def build_timeline(source, recipe, segments, info, plan=None, analysis=None, audio=None, show=None):
    """Everything about the cut except the pixels."""
    start, end = float(recipe["start"]), float(recipe["end"])
    if info.get("duration"):
        end = min(end, info["duration"])
    words = words_in(segments, start, end)
    mono = audio.mean(axis=1) if audio is not None else None
    show = show or load_resolved()
    ranges = keep_ranges(
        words, start, end,
        level=recipe["cut_level"],
        removed=recipe.get("removed"),
        drop_fillers=recipe.get("drop_fillers", True),
        audio=mono, rate=AUDIO_RATE, origin=start,
        keep_tail=bool(show.get("keep_reactions")),
    )
    analysis = analysis if analysis is not None else analyze(source, start, end, info)
    shots = plan_shots(analysis, start, end, info, recipe["layout"])
    pieces = split_at(
        ranges, shots, zoom_plan(recipe, plan, ranges, start, end), output_fps(info)
    )
    return words, pieces


def _render_piece(source, piece, info, fps, dest):
    # tpad covers a source whose last frame lands a hair before its last sample.
    graph = (
        video_filter(piece["shot"], info, piece["src_start"], piece["src_end"], piece["zoom"])
        + f",{GRADE},fps={fps:.5f},tpad=stop_mode=clone:stop_duration=1,setsar=1,format=yuv420p[v]"
    )
    _ffmpeg([
        "-ss", f"{piece['src_start']:.4f}", "-t", f"{piece['src_end'] - piece['src_start'] + 0.2:.4f}",
        "-i", str(source), "-filter_complex", graph, "-map", "[v]", "-an",
        "-frames:v", str(piece["frames"]),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
        "-video_track_timescale", "90000", str(dest),
    ])


def render_recipe(source, recipe, segments, dest, subtitle, plan=None, info=None):
    """Render one clip. Writes `dest` only when the whole render worked."""
    source, dest = Path(source), Path(dest)
    info = info or probe(source)
    fps = output_fps(info)
    start = float(recipe["start"])
    audio = read_audio(source, start, float(recipe["end"])) if info["has_audio"] else None
    words, pieces = build_timeline(source, recipe, segments, info, plan, audio=audio)
    seconds = sum(p["src_end"] - p["src_start"] for p in pieces)
    check_length(seconds)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="creatoros_") as tmp:
        work = Path(tmp)
        paths = [work / f"p{i:03d}.mp4" for i in range(len(pieces))]
        with ThreadPoolExecutor(max_workers=min(3, os.cpu_count() or 1)) as pool:
            list(pool.map(lambda job: _render_piece(source, job[0], info, fps, job[1]), zip(pieces, paths)))
        (work / "list.txt").write_text("".join(f"file {p.name}\n" for p in paths), encoding="utf-8")

        track = splice_audio(audio, pieces, start) if audio is not None \
            else np.zeros((int(seconds * AUDIO_RATE), 2), dtype=np.float32)
        write_wav(track, work / "audio.wav")

        cues = write_captions(
            output_words(words, pieces, recipe.get("fixes")), pieces, work / "captions.ass",
            style=recipe["caption_style"], accent=recipe["accent"],
            title=recipe.get("title") or "", show_words=recipe["captions"],
        )
        # Relative names on purpose: a Windows drive letter breaks this filter.
        shutil.copytree(FONT_DIR, work / "fonts")
        loud = "highpass=f=70,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=2," \
               "loudnorm=I=-14:TP=-1.5:LRA=9,"
        # loudnorm turns digital silence into NaN, so leave silent tracks alone.
        chain = (loud if np.abs(track).max(initial=0) > 1e-4 else "") + f"aresample={AUDIO_RATE}"
        _ffmpeg([
            "-f", "concat", "-safe", "0", "-i", "list.txt", "-i", "audio.wav",
            "-map", "0:v", "-map", "1:a",
            "-vf", "ass=captions.ass:fontsdir=fonts", "-af", chain,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_RATE),
            "-t", f"{seconds:.4f}", "-movflags", "+faststart", "final.mp4",
        ], cwd=work)

        subtitle = Path(subtitle)
        subtitle.parent.mkdir(parents=True, exist_ok=True)
        for suffix in (".ass", ".srt"):
            shutil.copy2(work / f"captions{suffix}", subtitle.with_suffix(suffix))
        staged = dest.with_name(f".{dest.stem}.tmp.mp4")
        shutil.copy2(work / "final.mp4", staged)
        staged.replace(dest)
    return {
        "seconds": round(seconds, 2),
        "shots": len(pieces),
        "cues": len(cues) if recipe["captions"] else 0,
        "layouts": sorted({p["shot"]["layout"] for p in pieces}),
        "removed_seconds": round(float(recipe["end"]) - start - seconds, 2),
    }


def render_checked(source, recipe, segments, dest, subtitle, plan=None, info=None):
    """Render, measure the real file, and retry once in the safest style."""
    def attempt(r):
        done = render_recipe(source, r, segments, dest, subtitle, plan, info)
        return done, evaluate(Path(dest), expected_cues=done["cues"] if r["captions"] else None)

    try:
        done, report = attempt(recipe)
        if not report["critical_failures"]:
            return done, report, recipe
        problem = ", ".join(report["critical_failures"])
    except ValueError:
        raise  # a bad edit, not a bad render: tell the person instead
    except Exception as exc:
        problem = str(exc)[-300:]
    _say(f"    first render failed ({problem}) - retrying full frame, no jump cuts")
    safe = {**recipe, "layout": "fit", "cut_level": "off", "zooms": False}
    done, report = attempt(safe)
    return {**done, "fallback": True, "error": problem}, report, safe


def keep_minimum(source, recipe, segments, info):
    """Give pauses back when trimming them would leave a talk too short."""
    wanted = clip_length().finished
    start, end = float(recipe["start"]), float(recipe["end"])
    if recipe["cut_level"] == "off" or end - start < wanted:
        return recipe
    audio = read_audio(source, start, end) if info["has_audio"] else None
    for level in (recipe["cut_level"], "natural", "off"):
        ranges = keep_ranges(
            words_in(segments, start, end), start, end, level=level,
            removed=recipe.get("removed"), drop_fillers=recipe.get("drop_fillers", True),
            audio=audio.mean(axis=1) if audio is not None else None, rate=AUDIO_RATE, origin=start,
        )
        if sum(b - a for a, b in ranges) >= wanted:
            return {**recipe, "cut_level": level}
    return {**recipe, "cut_level": "off"}


def source_signature(source):
    stat = Path(source).stat()
    return f"{stat.st_size}-{int(stat.st_mtime)}"


def load_clips_and_plans():
    clips = (load_json(OUTPUT / "clips.json") or {}).get("clips") or []
    rows = (load_json(OUTPUT / "edit_plans.json") or {}).get("clips") or []
    return clips, {int(r.get("index") or i + 1): r for i, r in enumerate(rows)}


def cap_to_plan(clips):
    """Skip cuts the creator dropped from the plan while the job was running."""
    try:
        from config.platform_specs import video_clip_demand
        from utils.content_plan import load_plan

        demand = video_clip_demand(load_plan(required=False))
    except Exception:
        return clips
    if demand and 0 < demand < len(clips):
        _say(f"Plan needs {demand} cut(s) - skipping {len(clips) - demand} ranked clip(s)")
        return clips[:demand]
    return clips


def run_edits(source: Path):
    source = Path(source)
    if not source.is_absolute():
        source = PROJECT_ROOT / source
    source = source.resolve()
    if not source.exists():
        raise FileNotFoundError(source)

    clips, plans = load_clips_and_plans()
    clips = cap_to_plan(clips)
    if not clips:
        raise RuntimeError("No clips to edit. clips.json is empty.")
    segments = (load_json(OUTPUT / "transcript.json") or {}).get("segments") or []
    show = load_resolved()
    captions = load_brand().get("on_screen_captions_enabled", True)
    info = probe(source)
    EDITS_FILE.unlink(missing_ok=True)  # manual edits belong to the previous campaign
    _say(f"Editing {len(clips)} clips from {source.name}  [{show.get('id')}, {info['width']}x{info['height']}]")

    t0 = time.time()

    def edit_one(job):
        i, clip = job
        plan = plans.get(i) or {}
        recipe = keep_minimum(source, default_recipe(clip, plan, show, captions), segments, info)
        row, report = {"index": i, "chunk_id": clip.get("chunk_id")}, None
        try:
            done, report, recipe = render_checked(
                source, recipe, segments, SHORTS_DIR / f"short_{i}.mp4",
                SUBTITLE_DIR / f"short_{i}.ass", plan, info,
            )
            row.update({
                "file": str(SHORTS_DIR / f"short_{i}.mp4"), "ok": True,
                "quality_score": report["score"], "quality_passed": report["passed"], **done,
            })
            report = {**report, "index": i}
            _say(
                f"  short_{i}.mp4  {done['seconds']:.1f}s  {done['shots']} shots  "
                f"{'+'.join(done['layouts'])}  {done['cues']} cues  quality {report['score']}/100"
                + (f"  issues: {', '.join(report['failures'])}" if report["failures"] else "")
            )
        except Exception as exc:
            row.update({"ok": False, "error": str(exc)[-400:]})
            _say(f"  short_{i} failed: {str(exc)[-300:]}")
        row["recipe"] = recipe
        return row, report

    # Two at a time: one clip alone leaves cores idle while it analyses and joins.
    with ThreadPoolExecutor(max_workers=2 if (os.cpu_count() or 1) >= 4 else 1) as pool:
        finished = list(pool.map(edit_one, enumerate(clips, start=1)))
    executed = [row for row, _ in finished]
    reports = [report for _, report in finished if report]

    quality = summarize(reports)
    (OUTPUT / "edit_quality.json").write_text(json.dumps(quality, indent=2), encoding="utf-8")
    (OUTPUT / "edit_execution.json").write_text(json.dumps({
        "source": str(source),
        "source_signature": source_signature(source),
        "seconds": round(time.time() - t0, 1),
        "clips": executed,
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    made = sum(1 for r in executed if r.get("ok"))
    _say(f"\nEdits done in {time.time() - t0:.1f}s ({made} files, average quality {quality.get('average_score')}/100)")
    if not made:
        raise RuntimeError(f"No clip could be rendered. Last error: {executed[-1].get('error')}")
    return executed


def main():
    if len(sys.argv) < 2:
        _say("Usage: python scripts/video/edit_executor.py <source.mp4>")
        sys.exit(2)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass
    run_edits(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
