"""
Reasoning layer: turn understanding (transcript, scores, visual energy)
into a sequence of editing operations — Mosaic-style, not "trim and ship".

The director reads config/editing_rules.md, sees the clip's transcript with
real timecodes, and emits an edit decision list the executor can render
without guessing.
"""

from __future__ import annotations

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

from config.clip_length import clip_length
from config.editing_style import (
    CAPTION,
    MIN_SHOT_SECONDS,
    PUNCH_HEAD_GUARD,
    PUNCH_MIN_SPACING,
    PUNCH_TAIL_GUARD,
    TRIM,
    normalize_pace,
    profile_for,
    rules_text,
)
from utils.sentences import snap_window, trim_to_max_duration, fit_conversation_window
from utils.show_detect import hook_sentence
from config.show_style import load_resolved
from utils.gemini_clients import generate_content
from utils.cost_tracker import log_gemini_call
from config.caption_looks import LOOKS
from scripts.ai.caption_words import check_clips
from scripts.ai.narrative_edit import pack_beats
from scripts.video.board import ICONS
from scripts.video.broll import api_key
from scripts.video.effects import clean_query
from scripts.video.romanize import spell_words

DIRECTOR_PROMPT = """You are a short-form video editor (TikTok/Reels/Shorts), not a clip exporter.

Creative goal: make this moment feel edited by a human — punchy, not a raw extract.

Follow this rule book exactly. Every number in it is enforced downstream.

--- RULE BOOK ---
{rules}

--- SHOW TYPE ---
{show_rules}
--- END RULE BOOK ---

Return ONLY JSON:
{{
  "goal": "funny|emotional|educational|hype|story",
  "topic": "{topics}",
  "pace": "fast|medium|hold",
  "reason": "one sentence of editorial intent",
  "hook_line": "the exact sentence from the transcript that should open the cut",
  "trim": {{"start": 12.0, "end": 44.5}},
  "drop_silences": true,
  "drop_fillers": true,
  "punch_ins": [
    {{"at_src": 12.4, "duration": 0.7, "zoom": 1.18, "why": "hook"}}
  ],
  "caption_mode": "keyword_pop",
  "emphasize": ["word1", "word2"],
  "payoff_at": 30.2,
  "beats": [
    {{"role": "hook", "start": 18.2, "end": 22.0}},
    {{"role": "context", "start": 12.0, "end": 18.0}},
    {{"role": "payoff", "start": 22.0, "end": 31.5}}
  ],
  "board": {{"items": [
    {{"at_src": 15.2, "head": "1950s", "text": "Turing theory", "icon": "mind"}},
    {{"at_src": 18.6, "head": "80s & 90s", "text": "neural networks", "icon": "network"}}
  ]}},
  "broll": [
    {{"at_src": 24.0, "query": "crowded mumbai street"}}
  ],
  "dramatic_pauses": [29.6],
  "retention_risk": "one sentence naming the likely drop-off point"
}}

Hard constraints:
- Every time value is seconds on the SOURCE timeline, inside clip_start..clip_end.
- "trim" opens on the first word of a complete sentence and ends on the last
  word of a complete sentence. Never start on a continuation (and/but/so/which).
  Never end mid-clause. Keep at least {min_keep}s and never cut more than
  {max_trim_pct}% of the window. Return the original window if it is already tight.
- The finished spoken cut must be <= {max_clip_seconds}s (Shorts/Reels body limit).
  If the window is longer, trim from the end on a sentence boundary.
- Podcast rule: if the window ends on a question to the guest, extend through their
  full answer until the exchange naturally closes. Never ship a question without the reply.
- Use the timed transcript below to place at_src, payoff_at, and trim on real
  spoken moments. Do not invent timecodes.
- punch_ins: {punch_lo} to {punch_hi} entries for this pace, zoom between
  {zoom_lo} and {zoom_hi}, duration {dur_lo}-{dur_hi}s, at least {spacing}s apart.
- emphasize: 3-{emph_max} single words that are really said, spread over the whole clip. They are
  shown in a large coloured font, so choose the one word that carries a sentence: the thing it is
  about, the surprise, the feeling. Never filler, never two next to each other. Numbers are automatic.
- topic: what the clip is about. It picks the caption font and colours. money = business and finance,
  power = motivation and success, smart = technology, science, learning, emotional = family, love, loss,
  fun = comedy, story = anything else.
- beats: 2-4 complete sentences that form hook → context → payoff. Drop rambling
  middle sentences. If the hook is later, list it first then rewind.
- board: a chalkboard that writes itself while the speaker explains. Use it once when
  2-4 things are said within about 10 seconds: steps, reasons, a timeline, a
  comparison, cause and effect. Look for one: most explaining clips have it. Leave
  items empty for a purely emotional story or a joke.
  at_src is the second that point starts being spoken. head is at most 14 characters,
  text at most 26. Use the speaker's own words, Hindi in English letters. Write only what is said,
  never add a fact, year or number. icon is one of: {icons}. Use "" if none fits.
- broll: {broll_rule}
- dramatic_pauses: 0-1. The second of a silence the speaker leaves on purpose just
  before the biggest line. Most clips have none.
- Nothing visual in the first 3s, and keep at least 3s between any two of
  punch_ins, board and broll. Numbers get a card automatically, so skip them.

clip_start: {start}
clip_end: {end}
hook: {hook}
angle: {angle}
highlight_reason: {why}
word_score: {words} visual: {visual} audio: {audio}

timed transcript (source seconds):
{timed}
"""


EMPHASIS_STOPWORDS = {
    "the", "a", "an", "to", "of", "and", "i", "i'm", "im", "just", "this",
    "that", "is", "was", "were", "it", "its", "it's", "for", "but", "so",
    "with", "you", "your", "they", "them", "not", "are", "has", "have",
}


BROLL_RULE = """0-2 stock shots, only where a place, a scene or an event is described.
  query is 2-4 plain English words for what the viewer should see. Never a person's
  name, a brand or a logo. Never on the most emotional line: the face matters there."""


def _hook_words(hook):
    words = re.findall(r"[A-Za-z']+", hook or "")
    kept = [w for w in words if w.lower() not in EMPHASIS_STOPWORDS and len(w) >= 3]
    return kept[:4] or words[:3]


def clip_segments(clip, segments):
    """Transcript segments overlapping the clip window."""
    start = float(clip["start"])
    end = float(clip["end"])
    rows = []
    for seg in segments or []:
        try:
            a = float(seg.get("start") or 0)
            b = float(seg.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if b <= start or a >= end:
            continue
        text = (seg.get("text") or "").strip()
        if text:
            rows.append({"start": a, "end": b, "text": text, "words": seg.get("words") or []})
    return rows


def timed_transcript(rows, limit=5000):
    lines = [f"[{row['start']:.1f}-{row['end']:.1f}] {row['text']}" for row in rows]
    out = "\n".join(lines)
    return out[:limit] if out else "(no transcript for this window)"


def fallback_plan(clip, rows=None):
    start = float(clip["start"])
    end = float(clip["end"])
    dur = max(1.0, end - start)
    reason = (clip.get("highlight_reason") or "").lower()
    angle = (clip.get("content_angle") or "").lower()
    funny = any(k in reason + " " + angle for k in ("loud", "funny", "emotion", "hype", "share"))
    pace = "fast" if funny else "medium"
    hook = clip.get("hook") or ""
    punchline_at = min(end - 0.8, start + dur * (0.62 if pace == "fast" else 0.72))
    # Cold-open on the first spoken word rather than on whatever silence the
    # ranker's window happened to start with.
    trim_start = start
    if rows:
        first = float(rows[0]["start"])
        if 0 < first - start <= TRIM["max_fraction"] * dur:
            trim_start = max(start, first - 0.15)
    trim_start, trim_end = snap_window(trim_start, end, rows)
    return {
        "goal": "funny" if funny else "hook",
        "pace": pace,
        "reason": (
            "Fast cuts and a payoff zoom - treat this like a Short, not a raw take."
            if pace == "fast"
            else "Hold the thought, punch in on the hook and the close."
        ),
        "hook_line": (rows[0]["text"] if rows else hook)[:180],
        "trim": {"start": round(trim_start, 2), "end": round(trim_end, 2)},
        "drop_silences": pace == "fast",
        "punch_ins": [
            {"at_src": round(trim_start + 0.35, 2), "duration": 0.8, "zoom": 1.16, "why": "open hook"},
            {"at_src": round(punchline_at, 2), "duration": 0.85, "zoom": 1.22, "why": "payoff"},
        ],
        "caption_mode": "keyword_pop",
        "emphasize": _hook_words(hook),
        "payoff_at": round(punchline_at, 2),
        "drop_fillers": True,
        "retention_risk": "Opening line has to land in the first two seconds.",
    }


def _parse(raw):
    cleaned = (raw or "").replace("```json", "").replace("```", "").strip()
    try:
        data = json.loads(cleaned)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return data


def _clamp_trim(plan, clip, rows, segments=None):
    """Keep the director's tightening inside the rule book's limits."""
    start = float(clip["start"])
    end = float(clip["end"])
    span = end - start
    trim = plan.get("trim") if isinstance(plan.get("trim"), dict) else {}
    try:
        t0 = float(trim.get("start", start))
        t1 = float(trim.get("end", end))
    except (TypeError, ValueError):
        t0, t1 = snap_window(start, end, segments or rows)
        return {"start": round(t0, 2), "end": round(t1, 2)}

    t0 = min(max(t0, start - 12.0), end)
    t1 = min(max(t1, start), end + 12.0)
    if t1 - t0 < MIN_SHOT_SECONDS:
        t0, t1 = start, end

    budget = TRIM["max_fraction"] * span
    if (t0 - start) + (end - t1) > budget and t1 <= end and t0 >= start:
        # Spend the trim budget on the head first: a cold open buys more
        # retention than a tidy ending.
        head = min(max(0.0, t0 - start), budget)
        t0 = start + head
        t1 = end - max(0.0, budget - head)
    length = clip_length()
    floor = min(length.shortest, span)
    if t1 - t0 < floor:
        t1 = min(end + 12.0, t0 + floor)
        if t1 - t0 < floor:
            t0 = max(start - 12.0, t1 - floor)

    pool = segments or rows
    show = load_resolved()
    if show.get("id") == "interview":
        t0, t1 = fit_conversation_window(
            t0, t1, pool, max_seconds=length.longest, min_seconds=length.shortest
        )
    else:
        t0, t1 = snap_window(t0, t1, pool)
        t0, t1 = trim_to_max_duration(
            t0, t1, pool, max_seconds=length.longest, min_seconds=length.shortest
        )
    if show.get("keep_reactions"):
        extra = float((clip.get("visual_signals") or {}).get("reaction_seconds") or 0)
        hold = float(show.get("reaction_hold") or 1.8)
        if extra >= 0.6:
            t1 = round(t1 + min(hold, extra), 2)
        else:
            t1 = round(t1 + 1.5, 2)
    return {"start": round(t0, 2), "end": round(t1, 2)}


def _clamp_punches(plan, pace, window):
    start, end = window
    profile = profile_for(pace)
    zoom_lo, zoom_hi = profile["zoom"]
    dur_lo, dur_hi = profile["punch_duration"]
    punch_lo, punch_hi = profile["punch_ins"]

    candidates = []
    for item in plan.get("punch_ins") or []:
        try:
            at = float(item.get("at_src"))
            dur = float(item.get("duration") or dur_lo)
            zoom = float(item.get("zoom") or zoom_lo)
        except (TypeError, ValueError):
            continue
        dur = min(dur_hi, max(dur_lo, dur))
        at = min(max(at, start + PUNCH_HEAD_GUARD), end - PUNCH_TAIL_GUARD - dur)
        if at < start:
            continue
        candidates.append({
            "at_src": round(at, 2),
            "duration": round(dur, 2),
            "zoom": round(min(zoom_hi, max(zoom_lo, zoom)), 2),
            "why": str(item.get("why") or "beat")[:60],
        })

    candidates.sort(key=lambda p: p["at_src"])
    spaced = []
    for punch in candidates:
        if spaced and punch["at_src"] - spaced[-1]["at_src"] < PUNCH_MIN_SPACING:
            continue
        spaced.append(punch)
        if len(spaced) >= punch_hi:
            break
    if len(spaced) < punch_lo:
        hook_at = start + PUNCH_HEAD_GUARD
        payoff_at = max(hook_at + PUNCH_MIN_SPACING, end - PUNCH_TAIL_GUARD - dur_hi)
        for at, why in ((hook_at, "open hook"), (payoff_at, "payoff")):
            if len(spaced) >= punch_lo:
                break
            if at <= start or at >= end - PUNCH_TAIL_GUARD:
                continue
            if any(abs(at - p["at_src"]) < PUNCH_MIN_SPACING for p in spaced):
                continue
            spaced.append({
                "at_src": round(at, 2),
                "duration": round(dur_hi, 2),
                "zoom": round(zoom_lo + (zoom_hi - zoom_lo) / 2, 2),
                "why": why,
            })
        spaced.sort(key=lambda p: p["at_src"])
    return spaced


def _beats_to_order(beats, window):
    start, end = window
    order = []
    for beat in beats or []:
        if not isinstance(beat, dict):
            continue
        try:
            a = float(beat.get("start") if beat.get("start") is not None else beat.get("src_start"))
            b = float(beat.get("end") if beat.get("end") is not None else beat.get("src_end"))
        except (TypeError, ValueError):
            continue
        a = min(max(a, start - 12.0), end)
        b = min(max(b, start), end + 12.0)
        if b - a < 0.45:
            continue
        role = str(beat.get("role") or beat.get("why") or "beat")[:40]
        order.append({
            "role": role,
            "src_start": round(a, 2),
            "src_end": round(b, 2),
            "why": role,
        })
    return order


def _clamp_overlays(plan, window):
    """Board points, footage and pauses that name a real second."""
    start, end = window

    board = plan.get("board")
    source = {**plan, "items": board.get("items") if isinstance(board, dict) else None}

    def rows(name, limit, build):
        out = []
        for item in source.get(name) if isinstance(source.get(name), list) else []:
            try:
                at = float(item.get("at_src") if isinstance(item, dict) else item)
            except (TypeError, ValueError):
                continue
            made = build(round(at, 2), item) if start <= at < end else None
            if made is not None:
                out.append(made)
        return out[:limit]

    def point(at, item):
        if not isinstance(item, dict):
            return None
        icon = item.get("icon")
        return {"at_src": at, "head": str(item.get("head") or "")[:16], "text": str(item.get("text") or "")[:28],
                "icon": icon if isinstance(icon, str) and icon in ICONS else ""}

    def footage(at, item):
        query = clean_query(item.get("query")) if isinstance(item, dict) else ""
        return {"at_src": at, "query": query} if query else None

    return {
        "board": {"items": rows("items", 4, point)},
        "broll": rows("broll", 2, footage),
        "dramatic_pauses": rows("dramatic_pauses", 1, lambda at, item: at),
    }


def _clamp_plan(plan, clip, rows, segments=None):
    pace = normalize_pace(plan.get("pace"), plan.get("goal"))
    trim = _clamp_trim(plan, clip, rows, segments)
    window = (trim["start"], trim["end"])

    emphasize = plan.get("emphasize") or _hook_words(clip.get("hook") or "")
    if isinstance(emphasize, str):
        emphasize = [emphasize]
    emphasize = [
        str(w).strip() for w in emphasize
        if len(str(w).strip().strip(".,!?'\"")) >= 3
        and str(w).strip().lower().strip(".,!?'\"") not in EMPHASIS_STOPWORDS
    ]

    # A payoff outside the window is a hallucinated timecode, not a late payoff.
    default_payoff = window[0] + (window[1] - window[0]) * 0.68
    try:
        payoff = float(plan.get("payoff_at"))
        if not window[0] <= payoff <= window[1]:
            payoff = default_payoff
    except (TypeError, ValueError):
        payoff = default_payoff
    payoff = round(payoff, 2)
    show = load_resolved()
    hook_line = str(plan.get("hook_line") or (rows[0]["text"] if rows else ""))[:180]
    shot_order = _beats_to_order(plan.get("beats"), window)
    if not shot_order and not show.get("keep_reactions") and show.get("hook_first"):
        packed = pack_beats(
            rows,
            hook_line,
            payoff_at=payoff,
            hook_first=False,
            min_keep=clip_length().shortest,
        )
        if packed:
            shot_order = packed
            hook_line = str(plan.get("hook_line") or (rows[0]["text"] if rows else ""))[:180]
    # Non-linear "hook first then rewind" replays the same lines — disabled for interviews.

    reaction_hold = 0.0
    if show.get("keep_reactions"):
        reaction_hold = float((clip.get("visual_signals") or {}).get("reaction_seconds") or 0)
        if reaction_hold < 0.6:
            reaction_hold = float(show.get("reaction_hold") or 1.8)

    if show.get("id") == "interview":
        shot_order = []
        drop_silences = False
    else:
        drop_silences = bool(plan.get("drop_silences", show.get("drop_silences", pace != "hold")))

    return {
        "goal": plan.get("goal") or show.get("goal") or "hook",
        "pace": pace if plan.get("pace") else show.get("pace") or pace,
        "reason": plan.get("reason") or fallback_plan(clip, rows)["reason"],
        "hook_line": hook_line,
        "trim": trim,
        "drop_silences": drop_silences,
        "punch_ins": _clamp_punches(plan, pace, window),
        "caption_mode": plan.get("caption_mode") or "keyword_pop",
        "emphasize": emphasize[: CAPTION["emphasize_max"]],
        "topic": plan.get("topic") if plan.get("topic") in LOOKS else "",
        "payoff_at": payoff,
        "retention_risk": str(plan.get("retention_risk") or "")[:200],
        "shot_order": shot_order,
        **_clamp_overlays(plan, window),
        "drop_fillers": bool(plan.get("drop_fillers", True)),
        "reaction_hold": round(reaction_hold, 2) if show.get("keep_reactions") else 0.0,
        "show_type": show.get("id"),
        "caption_style": show.get("caption_style") or "hormozi",
    }


def direct_clip(clip, segments=None):
    rows = clip_segments(clip, segments)
    show = load_resolved()
    pace_hint = profile_for(show.get("pace") or "medium")
    prompt = DIRECTOR_PROMPT.format(
        rules=rules_text(),
        show_rules=show.get("rules") or "",
        min_keep=int(clip_length().shortest),
        max_trim_pct=int(TRIM["max_fraction"] * 100),
        max_clip_seconds=int(clip_length().longest),
        punch_lo=pace_hint["punch_ins"][0],
        punch_hi=pace_hint["punch_ins"][1],
        zoom_lo=pace_hint["zoom"][0],
        zoom_hi=pace_hint["zoom"][1],
        dur_lo=pace_hint["punch_duration"][0],
        dur_hi=pace_hint["punch_duration"][1],
        spacing=PUNCH_MIN_SPACING,
        icons=", ".join(ICONS),
        broll_rule=BROLL_RULE if api_key() else "return an empty list.",
        topics="|".join(LOOKS),
        emph_max=CAPTION["emphasize_max"],
        start=clip.get("start"),
        end=clip.get("end"),
        hook=clip.get("hook") or "",
        angle=clip.get("content_angle") or "",
        why=clip.get("highlight_reason") or "",
        words=clip.get("word_score"),
        visual=clip.get("visual_score"),
        audio=clip.get("audio_energy"),
        timed=timed_transcript(rows),
    )
    try:
        response = generate_content(prompt)
        log_gemini_call("edit_director", response)
        parsed = _parse(response.text)
        if parsed:
            return _clamp_plan(parsed, clip, rows, segments)
    except Exception as exc:
        print(f"   director fallback ({exc})")
    return _clamp_plan(fallback_plan(clip, rows), clip, rows, segments)


def _clips_have_words(clips, transcript_file):
    """The scan already times words. Asking Whisper again would duplicate lines."""
    try:
        segments = (json.loads(transcript_file.read_text(encoding="utf-8")) or {}).get("segments") or []
    except (OSError, ValueError):
        return False
    return all(any(r["words"] for r in clip_segments(clip, segments)) for clip in clips)


def main():
    clips_file = PROJECT_ROOT / "output" / "clips.json"
    if not clips_file.exists():
        raise FileNotFoundError("clips.json missing — rank clips before directing edits.")
    with open(clips_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    clips = data.get("clips") or []

    transcript_file = PROJECT_ROOT / "output" / "transcript.json"
    video = None
    state_file = PROJECT_ROOT / "memory" / "state.json"
    if state_file.exists():
        try:
            video = (json.loads(state_file.read_text(encoding="utf-8")) or {}).get("video_path")
        except (OSError, ValueError):
            video = None
    if video:
        video = Path(video)
        if not video.is_absolute():
            video = PROJECT_ROOT / video
        if video.exists() and clips and not _clips_have_words(clips, transcript_file):
            from scripts.pipeline.transcribe_backend import fill_words_for_clips
            print("   word timings for ranked cuts only...")
            fill_words_for_clips(video, clips, transcript_file)
        # Before planning: cuts, cards and captions all read these words.
        check_clips(video, clips, transcript_file)

    segments = []
    if transcript_file.exists():
        with open(transcript_file, "r", encoding="utf-8") as f:
            segments = (json.load(f) or {}).get("segments") or []
    has_words = any(seg.get("words") for seg in segments)

    plans = [None] * len(clips)
    print(f"Edit director: planning {len(clips)} cuts...")
    print(f"   rule book: {'loaded' if rules_text() else 'missing'} · "
          f"word timings: {'yes' if has_words else 'segment-level only'}")
    workers = min(3, max(1, len(clips)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(direct_clip, clip, segments): i for i, clip in enumerate(clips)}
        for future in as_completed(future_map):
            i = future_map[future]
            plans[i] = future.result()
            plan = plans[i]
            trimmed = plan["trim"]["end"] - plan["trim"]["start"]
            print(
                f"   clip {i + 1} [{plan['pace']} {plan['goal']}] "
                f"{trimmed:.1f}s · {len(plan['punch_ins'])} zooms · "
                f"{len(plan.get('shot_order') or [])} beats · "
                f"{len(plan['board']['items'])} board points · {len(plan.get('broll') or [])} stock shots · {plan['reason']}"
            )
    spoken = [row["text"] for clip in clips for row in clip_segments(clip, segments)]
    spoken += [w.get("word") or "" for clip in clips for row in clip_segments(clip, segments) for w in row["words"]]
    spell_words([*spoken, *(clip.get("hook") or "" for clip in clips)], lambda prompt: generate_content(prompt).text)
    payload = {
        "version": 3,
        "layer": "producer",
        "rule_book": "config/editing_rules.md",
        "word_timings": has_words,
        "clips": [
            {
                "index": i + 1,
                "chunk_id": clip.get("chunk_id"),
                "start": clip.get("start"),
                "end": clip.get("end"),
                **plan,
            }
            for i, (clip, plan) in enumerate(zip(clips, plans))
        ],
    }
    out = PROJECT_ROOT / "output" / "edit_plans.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"✅ Edit plans saved to {out}")


if __name__ == "__main__":
    main()
