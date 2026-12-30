"""Clip editor API: read a clip's edit, preview a change, render it again."""

from __future__ import annotations

import json
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse

from api.job_manager import job_manager
from config.platform_specs import MASTER_CLIP_MAX_SECONDS
from config.show_style import load_resolved
from scripts.ai.episode_map import chapter_at, load_map
from scripts.video import edit_executor as editor
from scripts.video.brand_end_screen import append_end_screen
from scripts.video.cuts import keep_ranges, words_in
from scripts.video.recipe import (
    MIN_SECONDS,
    EDITOR_SLACK_SECONDS,
    check_length,
    clean_recipe,
    default_recipe,
    load_edits,
    save_edit,
)
from scripts.video.reframe import probe
from utils.brand_settings import load_brand

router = APIRouter(prefix="/editor", tags=["clip editor"])

OUTPUT = editor.OUTPUT
BANK_FILE = OUTPUT / "content_bank.json"
WORK_DIR = OUTPUT / "edit_work"
PEAKS_PER_SECOND = 12
MAX_CLIPS = 40

_lock = threading.Lock()
_renders: dict[int, dict] = {}


def _execution():
    data = editor.load_json(OUTPUT / "edit_execution.json")
    if not data or not data.get("clips"):
        raise HTTPException(404, "No edited clips yet. Generate a campaign first.")
    return data


def _source(data):
    """The original video, or an honest error if it has since been replaced."""
    path = Path(data.get("source") or "")
    if not path.is_file():
        raise HTTPException(409, "The original video is no longer on this machine, so this clip can't be re-edited.")
    if editor.source_signature(path) != data.get("source_signature"):
        raise HTTPException(409, "A different video has been loaded since this clip was made, so it can't be re-edited.")
    return path


def _clip(index: int):
    """(execution row, ranked clip, director plan, AI recipe, current recipe)"""
    data = _execution()
    row = next((r for r in data["clips"] if r.get("index") == index), None)
    clips, plans = editor.load_clips_and_plans()
    if row is None or not 1 <= index <= len(clips):
        raise HTTPException(404, "Clip not found.")
    clip, plan = clips[index - 1], plans.get(index) or {}
    ai = default_recipe(clip, plan, load_resolved(), load_brand().get("on_screen_captions_enabled", True))
    current = load_edits().get(str(index)) or row.get("recipe") or ai
    return data, row, clip, plan, ai, {**ai, **current}


def _play_url(index):
    path = editor.SHORTS_DIR / f"short_{index}.mp4"
    # The version stops the browser from replaying the previous render.
    return f"/media/final_shorts/{path.name}?v={path.stat().st_mtime_ns // 1_000_000}" if path.is_file() else None


def _segments():
    return (editor.load_json(OUTPUT / "transcript.json") or {}).get("segments") or []


def _checked(raw, ai, source):
    try:
        return clean_recipe(raw, ai, probe(source)["duration"])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/clips")
def list_clips():
    data = _execution()
    clips, _ = editor.load_clips_and_plans()
    edits = load_edits()
    out = []
    for row in data["clips"]:
        i = row.get("index") or 0
        if not 1 <= i <= len(clips):
            continue
        clip = clips[i - 1]
        out.append({
            "index": i,
            "hook": clip.get("hook") or (clip.get("text") or "")[:70],
            "score": clip.get("overall_score"),
            "type": clip.get("moment_type"),
            "start": clip.get("start"),
            "seconds": row.get("seconds"),
            "play_url": _play_url(i),
            "edited": str(i) in edits,
        })
    return {"clips": out}


@router.get("/insights")
def insights():
    """What the AI understood about the episode, and every moment it considered."""
    clips, _ = editor.load_clips_and_plans()
    used = {c.get("chunk_id"): i for i, c in enumerate(clips, start=1)}
    results = (editor.load_json(OUTPUT / "analysis.json") or {}).get("results") or []
    segments = _segments()
    if not segments:
        raise HTTPException(404, "No video has been analysed yet.")
    moments = [
        {
            "start": m.get("start"), "end": m.get("end"),
            "hook": m.get("hook") or (m.get("text") or "")[:80],
            "reason": m.get("reason") or m.get("judge_note") or "",
            "score": m.get("overall_score"), "type": m.get("moment_type"),
            "clip": used.get(m.get("chunk_id")),
        }
        for m in results if m.get("start") is not None
    ]
    # Clips made by hand were never "found", but belong on the same timeline.
    moments += [
        {"start": c["start"], "end": c["end"], "hook": c.get("hook"), "reason": "", "score": None,
         "type": "yours", "clip": i}
        for i, c in enumerate(clips, start=1) if c.get("manual")
    ]
    moments.sort(key=lambda m: m["start"])
    return {"map": load_map(), "seconds": segments[-1]["end"], "moments": moments}


@router.post("/clips", status_code=201)
def create_clip(body: dict = Body(...)):
    """Turn any part of the video into a clip. It is rendered from the editor."""
    data = _execution()
    source = _source(data)
    if job_manager.active_job():
        raise HTTPException(409, "A campaign is being generated. Try again when it finishes.")
    try:
        start, end = float(body["start"]), float(body["end"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "Start and end must be numbers of seconds.") from None
    end = min(end, probe(source)["duration"], start + MASTER_CLIP_MAX_SECONDS)
    if not (start >= 0 and end - start >= MIN_SECONDS):
        raise HTTPException(422, f"A clip needs at least {MIN_SECONDS:.0f} seconds inside the video.")

    # The render thread rewrites the same content file, so never overlap it.
    if not _lock.acquire(blocking=False):
        raise HTTPException(409, "Another clip is still rendering. Give it a moment.")
    try:
        document = editor.load_json(OUTPUT / "clips.json") or {}
        clips = document.get("clips") or []
        if len(clips) >= MAX_CLIPS:
            raise HTTPException(409, f"A campaign can hold {MAX_CLIPS} clips.")
        # Whole sentences: start where one begins, stop where one ends.
        lines = [s for s in _segments() if s["end"] > start and s["start"] < end]
        inside = [s for s in lines if s["start"] >= start - 1.5 and s["end"] <= end + 1.5]
        if inside and inside[-1]["end"] - inside[0]["start"] >= MIN_SECONDS:
            start, end = inside[0]["start"], inside[-1]["end"]
            lines = inside
        text = " ".join(s["text"] for s in lines).strip()
        title = str(body.get("title") or "").strip()[:80] or "My clip"
        index = max([len(clips), *(r.get("index") or 0 for r in data["clips"])]) + 1
        if index != len(clips) + 1:
            raise HTTPException(409, "This campaign's clip list is incomplete, so a clip can't be added.")
        chunk_id = max([0, *(int(c.get("chunk_id") or 0) for c in clips)]) + 10000
        clip = {
            "chunk_id": chunk_id, "start": round(start, 2), "end": round(end, 2),
            "duration_seconds": round(end - start, 2), "hook": title, "text": text,
            "summary": text[:200], "scores": {}, "overall_score": None, "manual": True,
            "moment_type": "yours", "chapter": chapter_at(load_map(), start),
        }
        clips.append(clip)
        _write(OUTPUT / "clips.json", {**document, "clips": clips, "total_selected": len(clips)})
        data["clips"].append({"index": index, "chunk_id": chunk_id, "ok": False, "manual": True})
        _write(OUTPUT / "edit_execution.json", data)
    finally:
        _lock.release()
    return {"index": index}


def _write(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def _add_to_board(bank, index, clip):
    """Give a hand-made clip a place on the Review board and calendar."""
    items = bank.setdefault("items", [])
    if any(i.get("chunk_id") == clip["chunk_id"] for i in items):
        return
    dates = [i.get("scheduled_date") for i in items if i.get("assigned_platform") == "youtube_shorts" and i.get("scheduled_date")]
    try:
        day = datetime.strptime(max(dates), "%Y-%m-%d") + timedelta(days=2)
    except ValueError:
        day = datetime.now() + timedelta(days=1)
    items.append({
        "id": f"clip_manual_{clip['chunk_id']}",
        "chunk_id": clip["chunk_id"], "clip_index": index,
        "video_file": str(editor.SHORTS_DIR / f"short_{index}.mp4"),
        "platform_video_file": str(OUTPUT / "youtube_shorts" / f"youtube_shorts_manual_{index}.mp4"),
        "hook": clip["hook"], "summary": clip["summary"], "assigned_platform": "youtube_shorts",
        "scheduled_date": max(day, datetime.now()).strftime("%Y-%m-%d"), "status": "ai_generated",
        "active_variant": "A", "variants": [], "overall_score": None,
        "review_reasons": ["you made this clip"], "transcript_excerpt": clip["text"][:280],
        "performance": {}, "repost_count": 0, "parent_id": None,
    })


@router.get("/source")
def source_video():
    path = _source(_execution())
    kind = {".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}
    return FileResponse(path, media_type=kind.get(path.suffix.lower(), "video/mp4"))


@router.get("/clips/{index}")
def get_clip(index: int):
    data, _row, clip, _plan, ai, recipe = _clip(index)
    source = _source(data)
    length = probe(source)["duration"]
    lo = max(0.0, min(recipe["start"], ai["start"]) - EDITOR_SLACK_SECONDS)
    hi = min(length, max(recipe["end"], ai["end"]) + EDITOR_SLACK_SECONDS)

    lines = []
    for seg in _segments():
        words = [
            {"id": f"{w['start']:.2f}", "text": w["word"], "start": w["start"], "end": w["end"]}
            for w in words_in([seg], lo, hi)
        ]
        if words:
            lines.append(words)

    audio = editor.read_audio(source, lo, hi)
    peaks = []
    if audio is not None:
        hop = editor.AUDIO_RATE // PEAKS_PER_SECOND
        mono = np.abs(audio).max(axis=1)
        mono = mono[: len(mono) // hop * hop].reshape(-1, hop).max(axis=1)
        peaks = [round(float(v), 3) for v in mono / max(1e-4, float(mono.max(initial=0)))]

    return {
        "index": index,
        "hook": clip.get("hook"),
        "score": clip.get("overall_score"),
        "scores": clip.get("scores") or {},
        "type": clip.get("moment_type"),
        "reason": clip.get("reason") or clip.get("judge_note") or clip.get("highlight_reason"),
        "window": {"start": round(lo, 3), "end": round(hi, 3)},
        "peaks": peaks,
        # False when the backup transcriber was used: cuts are then approximate.
        "word_timings": any(s.get("words") for s in _segments() if s["end"] > lo and s["start"] < hi),
        "lines": lines,
        "recipe": recipe,
        "ai_recipe": ai,
        "play_url": _play_url(index),
        "render": _renders.get(index),
    }


@router.post("/clips/{index}/preview")
def preview(index: int, recipe: dict = Body(...)):
    """Exactly which parts of the source survive, without rendering anything."""
    data, _row, _clip_row, _plan, ai, _current = _clip(index)
    source = _source(data)
    r = _checked(recipe, ai, source)
    audio = editor.read_audio(source, r["start"], r["end"])
    ranges = keep_ranges(
        words_in(_segments(), r["start"], r["end"]), r["start"], r["end"],
        level=r["cut_level"], removed=r["removed"], drop_fillers=r["drop_fillers"],
        audio=audio.mean(axis=1) if audio is not None else None,
        rate=editor.AUDIO_RATE, origin=r["start"],
        keep_tail=bool(load_resolved().get("keep_reactions")),
    )
    seconds = sum(b - a for a, b in ranges)
    warning = None
    try:
        check_length(seconds)
    except ValueError as exc:
        warning = str(exc)
    return {"ranges": ranges, "seconds": round(seconds, 2), "warning": warning}


def _publish(index, clip, rendered, seconds):
    """Swap the new cut in everywhere the old one was used."""
    master = editor.SHORTS_DIR / f"short_{index}.mp4"
    editor.SHORTS_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(rendered, master.with_suffix(".new"))
    master.with_suffix(".new").replace(master)

    bank = editor.load_json(BANK_FILE)
    if not isinstance(bank, dict):
        return
    if clip.get("manual"):
        _add_to_board(bank, index, clip)
    for item in bank.get("items") or []:
        if item.get("chunk_id") != clip.get("chunk_id") or not item.get("platform_video_file"):
            continue
        target = Path(item["platform_video_file"])
        if not target.is_absolute():
            target = editor.PROJECT_ROOT / target
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(master, target.with_suffix(".new"))
        target.with_suffix(".new").replace(target)
        item["duration_seconds"] = round(seconds, 2)
        item["edited"] = True
    _write(BANK_FILE, bank)


def _render(index, data, clip, plan, recipe, source):
    state = _renders[index]
    try:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        rendered = WORK_DIR / f"short_{index}.mp4"
        done, report, used = editor.render_checked(
            source, recipe, _segments(), rendered,
            editor.SUBTITLE_DIR / f"short_{index}.ass", plan,
        )
        brand, seconds = load_brand(), done["seconds"]
        if brand.get("end_screen_enabled") and (brand.get("brand_name") or "").strip():
            ok, extra, reason = append_end_screen(rendered, brand)
            if ok:
                seconds += extra
            else:
                print(f"end screen skipped on edited clip {index}: {reason}")
        # A campaign may have started during the render and moved on to new clips.
        if job_manager.active_job() or editor.source_signature(source) != data["source_signature"]:
            raise RuntimeError("A new campaign started while this clip was rendering, so the edit was not saved.")
        _publish(index, clip, rendered, seconds)
        save_edit(index, used)
        state.update({
            "status": "done", "seconds": round(seconds, 2),
            "issues": report["failures"], "fallback": bool(done.get("fallback")),
        })
    except Exception as exc:
        state.update({"status": "failed", "error": str(exc)[-400:]})
    finally:
        state["finished_at"] = time.time()
        shutil.rmtree(WORK_DIR, ignore_errors=True)
        _lock.release()


@router.post("/clips/{index}/render", status_code=202)
def render(index: int, recipe: dict = Body(...)):
    data, _row, clip, plan, ai, _current = _clip(index)
    source = _source(data)
    r = _checked(recipe, ai, source)
    if job_manager.active_job():
        raise HTTPException(409, "A campaign is being generated. Try again when it finishes.")
    if not _lock.acquire(blocking=False):
        raise HTTPException(409, "Another clip is still rendering. Give it a moment.")
    _renders[index] = {"status": "rendering", "started_at": time.time()}
    try:
        threading.Thread(target=_render, args=(index, data, clip, plan, r, source), daemon=True).start()
    except RuntimeError:
        _lock.release()
        raise
    return _renders[index]


@router.get("/clips/{index}/render")
def render_status(index: int):
    return {**(_renders.get(index) or {"status": "idle"}), "play_url": _play_url(index)}
