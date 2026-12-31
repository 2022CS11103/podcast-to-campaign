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
import re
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
from config.effects import HOOK_ZOOM
from config.show_style import load_resolved
from scripts.video import broll
from scripts.video.board import FACE, face_centres, render_board
from scripts.video.caption_place import place_captions
from scripts.video.captions import FONT_DIR, caption_moment, captions_drawn, card_box, output_words, topic_of, write_captions, write_mask
from scripts.video.cuts import keep_ranges, remap_span, split_at, words_in
from scripts.video.edit_quality import evaluate, summarize
from scripts.video.effects import dramatic_pauses, plan_effects, zooms_from
from scripts.video.recipe import EDITS_FILE, check_length, clean_recipe, default_recipe, save_edit
from scripts.video.reframe import analyze, plan_shots, probe, settle_filter, video_filter
from scripts.video.romanize import romanize
from scripts.video.sfx import build_bed, find_track
from utils.brand_settings import load_brand
from utils.ffmpeg_tools import use_full_ffmpeg

OUTPUT = PROJECT_ROOT / "output"
SHORTS_DIR = OUTPUT / "final_shorts"
SUBTITLE_DIR = OUTPUT / "subtitles"
AUDIO_RATE = 48000
JUMP_ZOOM = 1.10  # alternate framing across a jump cut so it reads as an angle change
GRADE = "eq=contrast=1.06:saturation=1.12"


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
        raise RuntimeError(ffmpeg_reason(result.stderr) or f"ffmpeg exit {result.returncode}")


def ffmpeg_reason(stderr):
    """The cause, on one line. ffmpeg repeats the whole filter list, which hides it."""
    rows = [re.sub(r"^\[[^\]]* @ [^\]]*\] ", "", r.strip()) for r in (stderr or "").splitlines() if r.strip()]
    return " | ".join(dict.fromkeys(r if len(r) < 200 else r[:140] + "..." for r in rows))[:900]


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


def cut_ranges(recipe, words, plan=None, audio=None, show=None):
    """What survives the cut. The editor's preview and the renderer both ask here."""
    show = show or load_resolved()
    start, end = float(recipe["start"]), float(recipe["end"])
    return keep_ranges(
        words, start, end,
        level=recipe["cut_level"], removed=recipe.get("removed"),
        drop_fillers=recipe.get("drop_fillers", True),
        audio=audio.mean(axis=1) if audio is not None else None, rate=AUDIO_RATE, origin=start,
        keep_tail=bool(show.get("keep_reactions")),
        hold=dramatic_pauses(plan) if recipe.get("effects", "full") != "off" else (),
    )


def _with_footage(recipe, plan, words, ranges):
    """Plan the effects, then again without any B-roll that could not be found."""
    missing = set()
    ready = bool(recipe.get("broll") and broll.api_key())
    while True:
        events = plan_effects(recipe, plan, words, ranges, ready, missing)
        for event in events:
            if event["type"] == "broll" and not event["hidden"]:
                event["footage"] = broll.fetch(event["query"], event["seconds"])
        failed = {e["id"] for e in events if e["type"] == "broll" and not e["hidden"] and not e["footage"]}
        if not failed:
            return events
        missing |= failed


def build_timeline(source, recipe, segments, info, plan=None, analysis=None, audio=None, show=None):
    """Everything about the cut except the pixels: words, picture pieces, effects."""
    start, end = float(recipe["start"]), float(recipe["end"])
    if info.get("duration"):
        end = min(end, info["duration"])
    recipe = {**recipe, "end": end}
    words = words_in(segments, start, end)
    ranges = cut_ranges(recipe, words, plan, audio, show)
    events = _with_footage(recipe, plan, words, ranges)
    analysis = analysis if analysis is not None else analyze(source, start, end, info)
    shots = plan_shots(analysis, start, end, info, recipe["layout"])
    fps = output_fps(info)
    zooms = zooms_from(events, ranges, JUMP_ZOOM) if recipe.get("zooms") else []
    pieces = split_at(ranges, shots, zooms, fps)
    # A slide shown in full is never zoomed, so a punch there would be a sound with no picture.
    events = [e for e in events if e["type"] != "punch"
              or next((s for s in shots if s["start"] <= e["src"] < s["end"]), shots[-1])["layout"] != "fit"]
    # Pieces are whole frames, so an effect moves with its word by a few milliseconds.
    spans = [{"src_start": a, "src_end": b} for a, b in ranges]
    for event in events:
        ideal = remap_span(event["src"], event["src"] + 0.05, spans)[0]
        real = remap_span(event["src"], event["src"] + 0.05, pieces)[0]
        if ideal is not None and real is not None:
            event["at"] = round(event["at"] + real - ideal, 3)
    clock = 0.0
    for piece in pieces:
        if recipe.get("zooms") and recipe.get("effects", "full") != "off" \
                and clock < HOOK_ZOOM[1] and piece["shot"]["layout"] != "fit":
            piece["settle"] = clock
        clock += piece["frames"] / fps
    return words, pieces, [e for e in events if not e["hidden"]]


def _look(recipe, layout):
    # Darkened corners would dirty the edges of a slide.
    dark = recipe.get("effects", "full") != "off" and layout != "fit"
    return GRADE + (",vignette=PI/5:dither=0" if dark else "")


def _render_piece(source, piece, info, fps, look, dest):
    settle = f",{settle_filter(piece['settle'], fps, *HOOK_ZOOM)}" if "settle" in piece else ""
    # tpad covers a source whose last frame lands a hair before its last sample.
    graph = (
        video_filter(piece["shot"], info, piece["src_start"], piece["src_end"], piece["zoom"])
        + f",fps={fps:.5f}{settle},{look},tpad=stop_mode=clone:stop_duration=1,"
        "setsar=1,format=yuv420p[v]"
    )
    _ffmpeg([
        "-ss", f"{piece['src_start']:.4f}", "-t", f"{piece['src_end'] - piece['src_start'] + 0.2:.4f}",
        "-i", str(source), "-filter_complex", graph, "-map", "[v]", "-an",
        "-frames:v", str(piece["frames"]),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
        "-video_track_timescale", "90000", str(dest),
    ])


def _faces(event, pieces):
    """(x, y, size) squares around the speakers. Empty when the framing changes mid-board."""
    clock, layouts = 0.0, set()
    for piece in pieces:
        end = clock + piece["src_end"] - piece["src_start"]
        if clock < event["at"] + event["seconds"] and end > event["at"]:
            layouts.add(piece["shot"]["layout"])
        clock = end
    if layouts == {"follow"}:
        return [(180, 370, 720)]
    if layouts == {"split"}:
        return [(210, 60, 660), (210, 1020, 660)]
    return []


def _overlay_graph(events, pieces, fps, look, first_input, work):
    """ffmpeg inputs and filters for footage, frosted cards and the sketch board, under the captions."""
    inputs, graph, last, n = [], [], "0:v", first_input
    for k, event in enumerate(events):
        at, dur = event["at"], event["seconds"]
        shown = f"enable='between(t,{at:.3f},{at + dur:.3f})'"
        if event["type"] == "broll":
            inputs += ["-t", f"{dur + 0.2:.3f}", "-i", event["footage"]["path"]]
            graph.append(
                f"[{n}:v]setpts=PTS-STARTPTS+{at:.3f}/TB,fps={fps:.5f},"
                f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,{look}[o{k}]"
            )
            graph.append(f"[{last}][o{k}]overlay=0:0:eof_action=pass:{shown}[v{k}]")
        elif event["type"] == "stat":
            x, y, w, h = card_box(event, pieces)
            write_mask(work / "card.png", w, h)
            inputs += ["-loop", "1", "-framerate", f"{fps:.5f}", "-i", str(work / "card.png")]
            # The blur arrives as the card finishes its bounce.
            ready = f"enable='between(t,{at + 0.07:.3f},{at + dur - 0.05:.3f})'"
            graph.append(
                f"[{last}]split[m{k}][c{k}];[c{k}]crop={w}:{h}:{x}:{y},gblur=sigma=20:{shown},"
                f"eq=brightness=-0.10,format=yuva420p[g{k}];[{n}:v]format=gray[k{k}];"
                f"[g{k}][k{k}]alphamerge[o{k}];[m{k}][o{k}]overlay={x}:{y}:eof_action=pass:{ready}[v{k}]"
            )
        elif event["type"] == "board":
            faces = _faces(event, pieces)
            size = FACE["size"]
            render_board(event["items"], dur, fps, work / f"board{k}.mp4", faces=len(faces))
            inputs += ["-i", f"board{k}.mp4"]
            graph.append(
                f"[{last}]split={len(faces) + 1}[m{k}]" + "".join(f"[f{k}{j}]" for j in range(len(faces)))
                + f";[{n}:v]format=yuva420p,fade=in:d=0.15:alpha=1,fade=out:st={dur - 0.2:.3f}:d=0.2:alpha=1,"
                f"setpts=PTS-STARTPTS+{at:.3f}/TB[o{k}];[m{k}][o{k}]overlay=0:0:eof_action=pass:{shown}[b{k}0]"
            )
            if faces:
                write_mask(work / f"face{k}.png", size, size, size // 2)
            for j, (box, x) in enumerate(zip(faces, face_centres(len(faces)))):
                n += 1
                inputs += ["-loop", "1", "-framerate", f"{fps:.5f}", "-i", f"face{k}.png"]
                # The speaker keeps talking in a circle, so the board never feels like a slide.
                ready = f"enable='between(t,{at + 0.1:.3f},{at + dur - 0.1:.3f})'"
                graph.append(
                    f"[f{k}{j}]crop={box[2]}:{box[2]}:{box[0]}:{box[1]},scale={size}:{size}:flags=bilinear,format=yuva420p[p{k}{j}];"
                    f"[{n}:v]format=gray[q{k}{j}];[p{k}{j}][q{k}{j}]alphamerge[r{k}{j}];"
                    f"[b{k}{j}][r{k}{j}]overlay={x - size // 2}:{FACE['y']}:eof_action=pass:{ready}[b{k}{j + 1}]"
                )
            graph.append(f"[b{k}{len(faces)}]null[v{k}]")
        else:
            continue
        last, n = f"v{k}", n + 1
    return inputs, graph, last


def _sounds(events, recipe):
    if not recipe.get("sfx") or recipe.get("effects", "full") == "off":
        return []
    return [("whoosh", 0.25), *((e["sound"], e["at"]) for e in events if e.get("sound")),
            *(("chalk", e["at"] + p["t"]) for e in events if e["type"] == "board" for p in e["items"])]


def _music(recipe, plan, seconds):
    if not recipe.get("music") or recipe.get("effects", "full") == "off":
        return None
    track = find_track((plan or {}).get("goal"), seed=float(recipe["start"]))
    return read_audio(track, 0, seconds + 1) if track else None


def _silences(plan, words, pieces):
    """Where a dramatic pause ended up in the finished clip."""
    out = []
    for t in dramatic_pauses(plan):
        for a, b in zip(words, words[1:]):
            if b["start"] - a["end"] > 0.3 and a["end"] - 0.4 <= t <= b["start"] + 0.4:
                p, q = remap_span(a["start"], a["end"], pieces)[1], remap_span(b["start"], b["end"], pieces)[0]
                if p is not None and q is not None and q > p:
                    out.append((p, q))
                break
    return out


def render_recipe(source, recipe, segments, dest, subtitle, plan=None, info=None, plain_audio=False):
    """Render one clip. Writes `dest` only when the whole render worked.

    `plain_audio` uses the recorded sound as it is: no filters, music or effects.
    """
    source, dest = Path(source), Path(dest)
    info = info or probe(source)
    fps = output_fps(info)
    start = float(recipe["start"])
    audio = read_audio(source, start, float(recipe["end"])) if info["has_audio"] else None
    words, pieces, events = build_timeline(source, recipe, segments, info, plan, audio=audio)
    seconds = sum(p["src_end"] - p["src_start"] for p in pieces)
    check_length(seconds)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="creatoros_") as tmp:
        work = Path(tmp)
        paths = [work / f"p{i:03d}.mp4" for i in range(len(pieces))]
        with ThreadPoolExecutor(max_workers=min(3, os.cpu_count() or 1)) as pool:
            list(pool.map(
                lambda job: _render_piece(source, job[0], info, fps, _look(recipe, job[0]["shot"]["layout"]), job[1]),
                zip(pieces, paths),
            ))
        (work / "list.txt").write_text("".join(f"file {p.name}\n" for p in paths), encoding="utf-8")

        track = splice_audio(audio, pieces, start) if audio is not None \
            else np.zeros((int(seconds * AUDIO_RATE), 2), dtype=np.float32)
        write_wav(track, work / "audio.wav")
        shown = output_words(words, pieces, recipe.get("fixes"), recipe.get("roman", True))
        bed = build_bed(
            len(track), AUDIO_RATE, _sounds(events, recipe), _music(recipe, plan, seconds),
            [(w["start"], w["end"]) for w in shown], _silences(plan, words, pieces),
        )
        write_wav(bed, work / "bed.wav")

        topic = recipe.get("caption_topic") or "auto"
        if topic == "auto":
            topic = topic_of(plan, shown)
        cues = write_captions(
            shown, pieces, work / "captions.ass",
            style=recipe["caption_style"], accent=recipe["accent"],
            title=romanize(recipe.get("title")) if recipe.get("roman", True) else recipe.get("title") or "", show_words=recipe["captions"],
            power=(plan or {}).get("emphasize"), cards=[e for e in events if e["type"] == "stat"],
            boards=[e for e in events if e["type"] == "board"], size=recipe.get("caption_size", "medium"),
            topic=topic,
            places=place_captions(pieces, paths) if recipe["captions"] else None,
        )
        # Relative names on purpose: a Windows drive letter breaks this filter.
        shutil.copytree(FONT_DIR, work / "fonts")
        inputs, graph, last = _overlay_graph(events, pieces, fps, _look(recipe, "follow"), 3, work)
        loud = "highpass=f=70,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=2," \
               "loudnorm=I=-14:TP=-1.5:LRA=9,"
        # loudnorm turns digital silence into NaN, so leave silent tracks alone.
        voice = loud if np.abs(track).max(initial=0) > 1e-4 else ""
        graph += [
            f"[{last}]ass=captions.ass:fontsdir=fonts,format=yuv420p[vout]",
        ]
        if not plain_audio:
            graph += [
                f"[1:a]{voice}aresample={AUDIO_RATE}[voice]",
                # The voice is levelled first: mixing before would let a whoosh turn it down.
                f"[voice][2:a]amix=inputs=2:duration=first:normalize=0,"
                f"alimiter=limit=0.84:level=false,aresample={AUDIO_RATE}[aout]",
            ]
        _ffmpeg([
            "-f", "concat", "-safe", "0", "-i", "list.txt", "-i", "audio.wav", "-i", "bed.wav", *inputs,
            "-filter_complex", ";".join(graph), "-map", "[vout]", "-map", "1:a" if plain_audio else "[aout]",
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
    kinds = [e["type"] for e in events]
    return {
        "seconds": round(seconds, 2),
        "shots": len(pieces),
        "cues": len(cues) if recipe["captions"] else 0,
        "topic": topic,
        "layouts": sorted({p["shot"]["layout"] for p in pieces}),
        "effects": {k: kinds.count(k) for k in ("punch", "stat", "board", "broll") if k in kinds},
        "footage": [{"by": e["footage"]["by"], "url": e["footage"]["url"]} for e in events if e["type"] == "broll"],
        "removed_seconds": round(float(recipe["end"]) - start - seconds, 2),
    }


def render_checked(source, recipe, segments, dest, subtitle, plan=None, info=None):
    """Render, measure the real file, and retry once in the safest style."""
    def attempt(r, **options):
        done = render_recipe(source, r, segments, dest, subtitle, plan, info, **options)
        return done, evaluate(Path(dest), expected_cues=done["cues"] if r["captions"] else None)

    try:
        done, report = attempt(recipe)
        if not report["critical_failures"]:
            return done, report, recipe
        problem = ", ".join(report["critical_failures"])
    except ValueError:
        raise  # a bad edit, not a bad render: tell the person instead
    except Exception as exc:
        problem = str(exc)[:300]
    _say(f"    first render failed ({problem}) - retrying full frame, no jump cuts, effects or sound processing")
    safe = {**recipe, "layout": "fit", "cut_level": "off", "zooms": False, "effects": "off"}
    done, report = attempt(safe, plain_audio=True)
    return {**done, "fallback": True, "error": problem}, report, safe


def keep_minimum(source, recipe, segments, info, plan=None):
    """Give pauses back when trimming them would leave a talk too short."""
    wanted = clip_length().finished
    start, end = float(recipe["start"]), float(recipe["end"])
    if recipe["cut_level"] == "off" or end - start < wanted:
        return recipe
    audio = read_audio(source, start, end) if info["has_audio"] else None
    for level in (recipe["cut_level"], "natural", "off"):
        ranges = cut_ranges({**recipe, "cut_level": level}, words_in(segments, start, end), plan, audio)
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


def run_edits(source: Path, saved=None, captions=None):
    """Render every clip. `saved` holds the creator's own edits to keep, by clip number."""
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
    if captions is None:
        captions = load_brand().get("on_screen_captions_enabled", True)
    if not captions:
        _say("WARNING: captions are OFF in your brand settings, so these videos will have none.")
    info = probe(source)
    EDITS_FILE.unlink(missing_ok=True)  # manual edits belong to the previous campaign
    _say(f"Editing {len(clips)} clips from {source.name}  [{show.get('id')}, {info['width']}x{info['height']}]")

    t0 = time.time()

    def edit_one(job):
        i, clip = job
        plan = plans.get(i) or {}
        recipe = keep_minimum(source, default_recipe(clip, plan, show, captions), segments, info, plan)
        kept = (saved or {}).get(str(i))
        if kept:
            try:
                recipe = clean_recipe({**recipe, **kept, "captions": captions}, recipe)
                save_edit(i, recipe)
            except ValueError as exc:
                _say(f"  short_{i}: your saved edit no longer fits, using the automatic one ({exc})")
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
            if recipe["captions"] and not done["cues"]:
                _say(f"  WARNING: short_{i}.mp4 has no captions because no speech was found in its transcript.")
            if recipe["captions"] and done["cues"]:
                srt = (SUBTITLE_DIR / f"short_{i}.srt").read_text(encoding="utf-8")
                row["captions_drawn"] = captions_drawn(SUBTITLE_DIR / f"short_{i}.ass", caption_moment(srt))
                if not row["captions_drawn"]:
                    _say(f"  WARNING: ffmpeg on this computer did not draw the captions of short_{i}.mp4.")
            _say(
                f"  short_{i}.mp4  {done['seconds']:.1f}s  {done['shots']} shots  "
                f"{'+'.join(done['layouts'])}  {done['cues']} cues ({done['topic']} look)  "
                f"{' '.join(f'{n} {k}' for k, n in done['effects'].items()) or 'no effects'}  quality {report['score']}/100"
                + (f"  issues: {', '.join(report['failures'])}" if report["failures"] else "")
            )
        except Exception as exc:
            row.update({"ok": False, "error": str(exc)[:400]})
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
    problem = use_full_ffmpeg()
    if problem:
        sys.exit(problem)
    run_edits(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
