"""
Find the clips with a coarse-to-fine funnel.

  1. Cheap signals for the whole source: a transcript (YouTube captions when
     there are any, Whisper otherwise), loud and laughing moments, Most Replayed.
  2. One Gemini call reads all of it, maps the chapters and names the best
     windows anywhere in the episode.
  3. Only those windows get precise transcription and detailed scoring, most
     promising first. Stops when enough of them pass.

Long videos without captions take a shortcut in a quick scan: hotspots.py picks
up to ten five-minute slices from loudness alone, and only those are heard, one
by one, until there are enough good clips.

If step 2 fails, every stretch is read in turn instead, so a run never depends
on one call.
"""

import gc
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

from concurrent.futures import ThreadPoolExecutor

from config.platform_specs import (
    CANDIDATE_CONTEXT_SECONDS,
    CANDIDATE_POOL_MAX,
    CANDIDATE_POOL_MIN,
    COARSE_MODEL,
    COARSE_OVER_SECONDS,
    FINALIST_POOL,
    HARD_MAX_SCAN_SECONDS,
    MIN_OVERALL_SCORE,
    MOMENT_BLOCK_OVERLAP_SECONDS,
    MOMENT_BLOCK_SECONDS,
    MOMENT_PARALLEL,
    MOMENTS_PER_BLOCK,
    SCAN_OVERLAP_SECONDS,
    SCAN_WINDOW_SECONDS,
    SLICES_OVER_SECONDS,
    USABLE_SCORE_FLOOR,
    VIDEO_ANALYSIS_ENABLED,
    clips_wanted,
)
from scripts.ai.clip_ranker import clip_is_complete, ranking_score, remove_time_overlap
from scripts.ai.episode_map import MAP_FILE, build_map, chapter_at, context_for, has_focus, known_times
from scripts.ai.moment_finder import audio_marks, find_moments, heuristic_moments, judge_finalists
from scripts.pipeline import hotspots, source_hints
from scripts.pipeline.clean_transcript import clean_text
from scripts.pipeline.transcribe_backend import close_worker, transcribe_wav_file
from scripts.pipeline.visual_energy import (
    fuse_editor_score,
    merge_audio,
    scan_video_window,
    score_span,
    wav_rms_series,
)
from utils.brand_settings import load_brand
from utils.content_plan import load_plan, plan_is_usable
from utils.cost_tracker import log_whisper_time
from utils.sentences import apply_to_clip, sentence_units
from config.clip_length import clip_length
from config.show_style import SHOW_FILE, load_resolved, requested_show_type, save_resolved
from utils.show_detect import detect_show, laughter_in_span

OUTPUT = PROJECT_ROOT / "output"
STOP_FLAG = OUTPUT / "job_stop.json"
PROGRESS_FILE = OUTPUT / "scan_progress.json"


def video_duration_seconds():
    meta_file = OUTPUT / "metadata.json"
    if meta_file.exists():
        with open(meta_file, "r", encoding="utf-8") as f:
            meta = json.load(f)
        try:
            return float((meta.get("format") or {}).get("duration") or 0)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def source_video():
    state_file = PROJECT_ROOT / "memory" / "state.json"
    if state_file.exists():
        with open(state_file, "r", encoding="utf-8") as f:
            path = json.load(f).get("video_path")
        if path:
            p = Path(path)
            if not p.is_absolute():
                p = PROJECT_ROOT / p
            if p.exists():
                return p
    fallback = PROJECT_ROOT / "input" / "video.mp4"
    return fallback if fallback.exists() else None


def stop_request():
    """Cooperative cancel written by POST /jobs/{id}/stop."""
    if not STOP_FLAG.exists():
        return None
    try:
        data = json.loads(STOP_FLAG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "finish_current"
    return data.get("mode") or "finish_current"


def write_progress(**kwargs):
    payload = {"updated_at": time.time()}
    if PROGRESS_FILE.exists():
        try:
            payload.update(json.loads(PROGRESS_FILE.read_text(encoding="utf-8")) or {})
        except (OSError, ValueError):
            pass
    payload.update(kwargs)
    write_json(PROGRESS_FILE, payload)


def clips_needed(quick):
    plan = load_plan(required=False)
    return (clips_wanted(plan, quick) if plan_is_usable(plan) else 0) or 3


def collect_segments(wav, window_start, duration, model=None):
    raw = transcribe_wav_file(wav, duration, word_timestamps=True, model=model)
    new_segments = []
    for seg in raw:
        text = clean_text((seg.get("text") or "").strip())
        if not text:
            continue
        words = []
        for word in seg.get("words") or []:
            token = (word.get("word") or "").strip()
            if not token:
                continue
            words.append({
                "word": token,
                "start": round(window_start + float(word.get("start") or 0), 2),
                "end": round(window_start + float(word.get("end") or 0), 2),
            })
        row = {
            "start": round(window_start + float(seg.get("start") or 0), 2),
            "end": round(window_start + float(seg.get("end") or duration), 2),
            "text": text,
        }
        # Word timings drive caption cues and jump-cut gaps when Whisper
        # supplies them; the Gemini audio fallback does not.
        if words:
            row["words"] = words
        new_segments.append(row)
    return new_segments


def extract_window(video: Path, start: float, duration: float, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", str(start),
            "-t", str(duration),
            "-i", str(video),
            "-vn",
            "-acodec", "pcm_s16le",
            "-ar", "16000",
            "-ac", "1",
            str(dest),
        ],
        check=True,
    )


def transcribe_window(audio, start, duration, model=None):
    """Timed segments for one stretch of the extracted audio."""
    print(f"  {time.strftime('%H:%M:%S')} transcribe {start:.0f}s -> {start + duration:.0f}s" + (f" ({model})" if model else ""))
    wav = OUTPUT / "scan_window.wav"
    extract_window(audio, start, duration, wav)
    t0 = time.time()
    segments = collect_segments(wav, start, duration, model)
    log_whisper_time(time.time() - t0)
    return segments


def watch_window(video, start, duration):
    if not VIDEO_ANALYSIS_ENABLED:
        return []
    try:
        print(f"  watching picture {start:.0f}s -> {start + duration:.0f}s")
        return scan_video_window(video, start, duration)
    except Exception as exc:
        print(f"  visual scan skipped: {exc}")
        return []


def good_clips(results):
    ranked = sorted(results, key=ranking_score, reverse=True)
    ranked = remove_time_overlap(ranked)
    strong = [c for c in ranked if float(c.get("overall_score") or 0) >= MIN_OVERALL_SCORE]
    usable = [c for c in ranked if float(c.get("overall_score") or 0) >= USABLE_SCORE_FLOOR]
    return strong, usable, ranked


def join_segments(previous, incoming, window_start):
    """Stitch two overlapping windows without losing or repeating words.

    Both windows heard the overlap. The first one heard its last seconds cut
    off, the second heard its first seconds cold, so hand over in the middle.
    """
    if not previous or not incoming:
        return list(previous) + list(incoming)
    seam = window_start + SCAN_OVERLAP_SECONDS / 2.0

    def clipped(rows, keep):
        out = []
        for row in rows:
            words = row.get("words")
            if not words:
                if keep((row["start"] + row["end"]) / 2.0):
                    out.append(row)
                continue
            kept = [w for w in words if keep((w["start"] + w["end"]) / 2.0)]
            if not kept:
                continue
            if len(kept) == len(words):
                out.append(row)
                continue
            out.append({
                **row,
                "start": kept[0]["start"],
                "end": kept[-1]["end"],
                "text": " ".join(w["word"] for w in kept),
                "words": kept,
            })
        return out

    return clipped(previous, lambda t: t < seam) + clipped(incoming, lambda t: t >= seam)


def score_block(units, rms_series, energy_map, episode=None, limit=MOMENTS_PER_BLOCK):
    """Moments in one stretch, with delivery blended into the word score."""
    try:
        clips = find_moments(
            units, rms_series, limit=limit,
            context=context_for(episode, units[0]["start"], units[-1]["end"]),
            focused=has_focus(),
        )
    except Exception as exc:
        print(f"  moment finder unavailable ({str(exc)[:160]}) - keyword fallback")
        clips = heuristic_moments(units, limit)
    marked = known_times()
    for clip in clips:
        clip["creator_pick"] = any(clip["start"] - 15 <= t <= clip["end"] for t in marked)
        clip["chapter"] = chapter_at(episode, clip["start"])
        energy = score_span(energy_map, clip["start"], clip["end"])
        laughed, tail = laughter_in_span(rms_series, clip["start"], clip["end"] + 2.0, units)
        signals = dict(energy.get("visual_signals") or {})
        signals["laughter"] = laughed
        signals["reaction_seconds"] = tail
        clip["visual_signals"] = signals
        clip["visual_score"] = energy["visual_score"]
        clip["audio_energy"] = energy["audio_energy"]
        clip["overall_score"] = fuse_editor_score(
            clip["word_score"], clip["audio_energy"], clip["visual_score"],
            enabled=VIDEO_ANALYSIS_ENABLED,
        )
        if clip["creator_pick"]:
            clip["overall_score"] = min(100.0, clip["overall_score"] + 10)
        clip["highlight_reason"] = "audience reaction" if laughed else clip.get("moment_type") or "insight"
        print(
            f"  moment {clip['start']:.0f}s-{clip['end']:.0f}s "
            f"[{clip.get('moment_type')}] {clip['overall_score']:.0f}  {clip.get('hook') or clip['text'][:60]}"
        )
    return clips


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def candidate_windows(episode, count, limit_seconds):
    """Windows to study, best first, with room to find a better start or end."""
    rows = list(episode["candidates"])
    # A time the creator typed is always studied, whatever the map thought of it.
    for t in known_times():
        if t < limit_seconds and not any(r["start"] - 10 <= t <= r["end"] + 10 for r in rows):
            rows.append({"start": t, "end": t + 75, "potential": 10.0, "why": "marked by the creator"})
    rows.sort(key=lambda r: r["potential"], reverse=True)
    out = []
    for row in rows:
        start = max(0.0, row["start"] - CANDIDATE_CONTEXT_SECONDS)
        end = min(limit_seconds, row["end"] + CANDIDATE_CONTEXT_SECONDS)
        # Always room for a full clip, also when the moment is near an edge.
        room = clip_length().longest + 20
        if end - start < room:
            start = max(0.0, min(start - (room - (end - start)) / 2, limit_seconds - room))
            end = min(limit_seconds, max(end, start + room))
        if end - start < 12:
            continue
        if any(min(end, o["end"]) - max(start, o["start"]) > 0.6 * (end - start) for o in out):
            continue
        out.append({**row, "start": start, "end": end})
        if len(out) >= count:
            break
    return out


def unread_windows(windows, end, shortest):
    """The stretches between windows already studied, in blocks one call can read."""
    out, at = [], 0.0
    for w in [*sorted(windows, key=lambda w: w["start"]), {"start": end, "end": end}]:
        gap = w["start"] - at
        if gap >= shortest:
            parts = max(1, round(gap / MOMENT_BLOCK_SECONDS))
            out += [{"start": at + gap * k / parts, "end": at + gap * (k + 1) / parts} for k in range(parts)]
        at = max(at, w["end"])
    return out


def replace_span(units, precise):
    """Swap the quick transcript for the careful one where both exist."""
    if not precise:
        return units
    start, end = precise[0]["start"], precise[-1]["end"]
    outside = [u for u in units if not start <= (u["start"] + u["end"]) / 2 <= end]
    return sorted(outside + precise, key=lambda u: u["start"])


def main():
    video = source_video()
    if video is None:
        raise FileNotFoundError("No source video found for highlight scan.")

    duration = video_duration_seconds()
    if duration <= 0:
        duration = 24 * 3600
    quick = load_brand().get("scan_depth") != "thorough"
    needed = clips_needed(quick)
    limit = min(float(duration), float(HARD_MAX_SCAN_SECONDS))
    PROGRESS_FILE.unlink(missing_ok=True)
    # Last campaign's comedy/interview verdict must not steer this one.
    SHOW_FILE.unlink(missing_ok=True)
    MAP_FILE.unlink(missing_ok=True)

    t0 = time.time()
    all_analysis = []
    scanned = 0.0
    stopped_early = False
    strong, usable = [], []
    slice_total = 0.0  # set when only slices are heard
    failure = None

    def progress(label, total=None):
        write_progress(
            stage="transcript", label=label,
            scanned_seconds=round(scanned, 1), max_scan_seconds=round(total or slice_total or limit, 1),
            source_seconds=round(duration, 1),
            found=len(usable), strong=len(strong), needed=needed,
        )

    # --- 1. cheap signals for the whole source -------------------------------
    progress("Listening to the full video")
    hints = source_hints.load(video, limit)
    audio = OUTPUT / "scan_audio.wav"
    extract_window(video, 0, limit, audio)
    all_rms = wav_rms_series(audio, 0.0, hop=0.4)
    captions = [c for c in hints["captions"] if c["end"] <= limit]
    quick_model = None
    slices = []
    if quick and not captions and limit > SLICES_OVER_SECONDS:
        slices = hotspots.find_slices(
            limit, all_rms, requested_show_type(),
            replayed=source_hints.replayed_peaks(hints["heatmap"]), known=known_times(),
        )
    if slices:
        units = []
        slice_total = sum(s["end"] - s["start"] for s in slices)
        print(f"Smart router ({requested_show_type()}): {len(slices)} slices to check, best first")
        for s in slices:
            print(f"  {s['start'] / 60:.0f}-{s['end'] / 60:.0f} min  {s['why']}")
    elif captions:
        units = captions
        scanned = limit
        print(f"Using {len(captions)} YouTube caption lines for the first pass.")
    else:
        if limit > COARSE_OVER_SECONDS and load_brand().get("spoken_language") == "en" and not os.getenv("WHISPER_MODEL"):
            quick_model = COARSE_MODEL
        segments = []
        start = 0.0
        while start < limit - 2:
            if stop_request():
                stopped_early = True
                print("  stop requested - using what was heard so far.")
                break
            window = min(SCAN_WINDOW_SECONDS, limit - start)
            segments = join_segments(segments, transcribe_window(audio, start, window, quick_model), start)
            gc.collect()
            scanned = start + window
            progress("Listening to the full video")
            if scanned >= limit - 2:
                break
            start += max(8.0, window - SCAN_OVERLAP_SECONDS)
        units = sentence_units(segments)
    # Captions and the quick model are good enough to choose, not to cut.
    rough = bool(captions) or bool(quick_model) or bool(slices)
    all_visual = watch_window(video, 0, limit)

    def precise(start, end):
        """Careful sentences for one window. The rough ones if that fails."""
        nonlocal units, failure
        if rough:
            try:
                found = sentence_units(transcribe_window(audio, start, end - start))
                if len(found) > 4:
                    # The window's edges fall mid-sentence. Leave those two alone.
                    found = found[1 if start > 0 else 0: -1 if end < limit else None]
                units = replace_span(units, found)
                return found or [u for u in units if u["start"] >= start and u["end"] <= end]
            except Exception as exc:
                failure = exc
                print(f"  precise transcript failed for {start:.0f}s ({str(exc)[:120]})")
        return [u for u in units if u["start"] >= start - 0.5 and u["end"] <= end + 0.5]

    def study(windows, per_window):
        """Detailed scoring for a few windows at once."""
        nonlocal strong, usable
        jobs = []
        for w in windows:
            rows = precise(w["start"], w["end"])
            if rows:
                rms = [r for r in all_rms if w["start"] - 5 <= r["t"] <= w["end"] + 5]
                near = [v for v in all_visual if w["start"] - 5 <= v["t"] <= w["end"] + 5]
                jobs.append((rows, rms, merge_audio(near, rms)))
        with ThreadPoolExecutor(max_workers=MOMENT_PARALLEL) as pool:
            length = clip_length()
            results = list(pool.map(lambda j: score_block(*j, episode, per_window), jobs))
        for clip in (c for clips in results for c in clips):
            clip["chunk_id"] = len(all_analysis) + 1
            apply_to_clip(clip, units, max_duration=length.longest, min_duration=length.shortest)
            all_analysis.append(clip)
        if not (episode and episode["show_type"]):
            detect_show(all_analysis)
        strong, usable, _ = good_clips(all_analysis)
        progress("Studying the best moments")
        return sum(1 for c in strong if clip_is_complete(c) and not c.get("is_promo"))

    # --- 2. one call that sees everything ------------------------------------
    progress("Understanding the whole conversation")
    marks = audio_marks(units, all_rms) if units else {}
    for a, b in source_hints.replayed_peaks(hints["heatmap"]):
        for i, u in enumerate(units):
            if u["start"] < b and u["end"] > a:
                marks[i] = f"{marks.get(i, '')} [REPLAYED]".strip()
    pool_size = min(CANDIDATE_POOL_MAX, max(CANDIDATE_POOL_MIN, needed * 2))
    # Slices are heard one at a time, so there is no full conversation to map.
    episode = None if slices else build_map(units, marks=marks, hints=hints, pool=pool_size)
    if episode and episode["show_type"] and requested_show_type() == "auto":
        save_resolved(episode["show_type"], "judged from the full conversation")

    # --- 3. study the best windows, most promising first ---------------------
    studied = 0
    if slices:
        for s in slices:
            ready = study([s], MOMENTS_PER_BLOCK)
            studied += 1
            scanned += s["end"] - s["start"]
            progress("Checking the best parts")
            waiting = any(o["why"] == "you marked it" for o in slices[studied:])
            if (ready >= needed and not waiting) or stop_request():
                stopped_early = studied < len(slices)
                print(f"  {ready} strong clips for {needed} - heard {scanned / 60:.0f} of {limit / 60:.0f} min, stopping.")
                break
        if not units and failure:
            raise RuntimeError(f"No part of the video could be transcribed: {failure}")
    elif episode and episode["candidates"]:
        windows = candidate_windows(episode, pool_size, scanned)
        # Too few? Continue with the most promising chapters nobody looked at.
        for chapter in sorted(episode["chapters"], key=lambda c: c["potential"], reverse=True):
            seen = any(w["start"] < chapter["end"] and w["end"] > chapter["start"] for w in windows)
            if chapter["potential"] >= 5 and not seen:
                windows.append({"start": chapter["start"], "end": min(chapter["end"], chapter["start"] + MOMENT_BLOCK_SECONDS)})
        print(f"\n{len(windows)} windows to study for {needed} clip(s), best first")
        must_see = known_times()
        ready = 0
        while studied < len(windows):
            # Only as many at once as could still be needed.
            batch = windows[studied:studied + min(MOMENT_PARALLEL, max(1, needed - ready))]
            ready = study(batch, 2)
            studied += len(batch)
            waiting = any(w["start"] <= t <= w["end"] for w in windows[studied:] for t in must_see)
            if (ready >= needed and not waiting) or stop_request():
                stopped_early = studied < len(windows)
                print(f"  {ready} strong clips for {needed} - {len(windows) - studied} windows not needed.")
                break
        if ready < needed and not stop_request():
            # The map named too few good ones. Read what it passed over before giving up.
            rest = unread_windows(windows, scanned, clip_length().shortest + 20)
            if rest:
                print(f"  {ready} strong clips for {needed} so far - reading {len(rest)} more part(s) of the video")
            for i in range(0, len(rest), MOMENT_PARALLEL):
                ready = study(rest[i:i + MOMENT_PARALLEL], MOMENTS_PER_BLOCK)
                studied += len(rest[i:i + MOMENT_PARALLEL])
                if ready >= needed or stop_request():
                    break
    else:
        windows, at = [], 0.0
        while at < scanned:
            end = at + MOMENT_BLOCK_SECONDS
            end = scanned if scanned - end < 90 else end  # no tiny leftover
            windows.append({"start": max(0.0, at - MOMENT_BLOCK_OVERLAP_SECONDS), "end": end})
            at = end
        study(windows, MOMENTS_PER_BLOCK)
        studied = len(windows)

    _, _, ranked = good_clips(all_analysis)
    progress("Comparing the best moments")
    judge_finalists(ranked[:FINALIST_POOL], context=context_for(episode))
    all_segments = units
    engine = "youtube-captions+whisper" if captions else f"{quick_model}+whisper" if quick_model else "whisper"
    for leftover in (audio, OUTPUT / "scan_window.wav"):
        leftover.unlink(missing_ok=True)

    elapsed = time.time() - t0
    show = load_resolved() if episode and episode["show_type"] else detect_show(all_analysis)
    print(f"Show type: {show['id']} — {show.get('reason') or show['label']}")
    write_json(OUTPUT / "rms_series.json", {"samples": all_rms})
    transcript = " ".join(s["text"] for s in all_segments)
    payload = {
        "language": "en",
        "duration": scanned,
        "source_duration": duration,
        "transcript": transcript,
        "segments": all_segments,
        "whisper_model": engine,
        "analysis_mode": "audio_visual" if VIDEO_ANALYSIS_ENABLED else "audio_first",
        "scan": {
            "stopped_early": stopped_early,
            "scanned_seconds": round(scanned, 1),
            "source_seconds": round(duration, 1),
            "mode": "slices" if slices else "funnel" if episode else "every stretch",
            "windows_studied": studied,
            "quick": quick,
            "moments_found": len(all_analysis),
            "min_score": MIN_OVERALL_SCORE,
            "usable_floor": USABLE_SCORE_FLOOR,
            "needed": needed,
            "visual_analysis": VIDEO_ANALYSIS_ENABLED,
            "show_type": show.get("id"),
        },
    }
    write_json(OUTPUT / "transcript.json", payload)
    write_json(OUTPUT / "clean_transcript.json", payload)

    chunks = []
    for i, item in enumerate(all_analysis, start=1):
        chunks.append({
            "chunk_id": item.get("chunk_id") or i,
            "start": item["start"],
            "end": item["end"],
            "text": item.get("text", ""),
            "duration_seconds": item.get("duration_seconds"),
            "word_count": item.get("word_count"),
        })
    write_json(OUTPUT / "chunks.json", {**payload, "chunk_count": len(chunks), "chunks": chunks})
    write_json(OUTPUT / "analysis.json", {
        "results": all_analysis,
        "scan_complete": True,
        "stopped_early": stopped_early,
        "analysis_mode": "audio_visual" if VIDEO_ANALYSIS_ENABLED else "audio_first",
        "show_type": show.get("id"),
    })

    print(
        f"\nScan done in {elapsed:.1f}s. "
        f"Covered {scanned:.0f}s of {duration:.0f}s. "
        f"Early stop={stopped_early}."
    )
    close_worker()


if __name__ == "__main__":
    main()
