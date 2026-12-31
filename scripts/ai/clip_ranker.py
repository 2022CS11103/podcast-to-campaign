import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

from utils.content_plan import load_plan
from utils.sentences import apply_to_clip
from utils.show_detect import keyword_hits
from config.clip_length import clip_length
from config.show_style import load_resolved
from scripts.ai.episode_map import known_times
from utils.brand_settings import load_brand
from utils.brand_style import clean
from config.platform_specs import (
    clips_wanted,
    duration_fit,
    VIDEO_PLATFORMS,
    MIN_OVERALL_SCORE,
)


def overlap_ratio(a, b):
    inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    union = max(a["end"], b["end"]) - min(a["start"], b["start"])
    return inter / union if union else 0.0


def _too_similar(clip, others, iou_threshold=0.35):
    return any(overlap_ratio(clip, other) > iou_threshold for other in others)


def remove_time_overlap(results, iou_threshold=0.45):
    """Keep the higher-scoring clip when two windows cover the same moment."""
    unique = []
    for clip in results:
        if any(overlap_ratio(clip, kept) > iou_threshold for kept in unique):
            continue
        unique.append(clip)
    return unique


def virality_breakdown(clip):
    """Hook / emotion / info / completeness / picture / sound — 0 to 1, then a total."""
    scores = clip.get("scores") or {}

    def _ten(key, default=5):
        try:
            return min(1.0, max(0.0, float(scores.get(key, default)) / 10.0))
        except (TypeError, ValueError):
            return default / 10.0

    try:
        overall = min(1.0, max(0.0, float(clip.get("overall_score") or 0) / 100.0))
    except (TypeError, ValueError):
        overall = 0.0
    duration = float(clip.get("duration_seconds") or (clip.get("end", 0) - clip.get("start", 0)))
    fit = max((duration_fit(duration, p) for p in VIDEO_PLATFORMS), default=0.5)
    visual = min(1.0, max(0.0, float(clip.get("visual_score") or 50) / 100.0))
    audio = min(1.0, max(0.0, float(clip.get("audio_energy") or 50) / 100.0))
    hook = _ten("hook")
    emotion = _ten("emotion")
    info = max(_ten("education"), _ten("curiosity"))
    complete = _ten("completeness")
    social = _ten("shareability")
    total = (
        100.0 * overall * (0.55 + 0.20 * fit + 0.10 * complete)
        + 8.0 * hook
        + 5.0 * emotion
        + 4.0 * info
        + 3.0 * social
        + 2.0 * visual
        + 2.0 * audio
    )
    return {
        "hook": round(hook, 3),
        "emotion": round(emotion, 3),
        "info": round(info, 3),
        "completeness": round(complete, 3),
        "visual": round(visual, 3),
        "audio": round(audio, 3),
        "social": round(social, 3),
        "total": round(total, 2),
    }


def ranking_score(clip):
    """overall_score, with small nudges for platform length and show type.

    overall_score already blends the rubric, delivery and the side-by-side
    comparison, so nothing here is allowed to outvote it. Keyword hits used to
    add up to 25%, which ranked any mention of money above a better story.
    """
    clip["virality"] = virality_breakdown(clip)
    score = float(clip.get("overall_score") or 0)
    duration = float(clip.get("duration_seconds") or (clip.get("end", 0) - clip.get("start", 0)))
    length = clip_length()
    score += 4.0 * max(0.0, 1.0 - abs(duration - length.ideal) / length.ideal)
    if duration < length.finished:
        score -= 15.0
    signals = clip.get("visual_signals") or {}
    if load_resolved().get("id") == "comedy":
        if signals.get("laughter") or float(signals.get("reaction_seconds") or 0) >= 0.8:
            score += 10.0
    else:
        score += min(3.0, keyword_hits(clip.get("text") or ""))
    if clip.get("is_promo"):
        score -= 40.0
    return score


def get_top_k():
    """
    Unique renders, see clips_wanted. The router gives each platform a
    different clip first and shares clips between platforms only after that.
    """
    plan = load_plan(required=True)
    video_needed = clips_wanted(plan, quick=load_brand().get("scan_depth") != "thorough")
    if video_needed <= 0:
        total = 0
        for config in plan.values():
            if isinstance(config, dict):
                try:
                    total += int(config.get("count", 0))
                except (TypeError, ValueError):
                    pass
        return max(1, min(total, 3))
    return video_needed


def _said_the_same(a, b):
    """Two clips making one point, even from different parts of the talk."""
    stop = {"the", "a", "an", "and", "to", "of", "in", "is", "it", "that", "you", "i", "was",
            "for", "on", "we", "they", "this", "so", "but", "with", "my", "your", "be", "are"}

    def bag(clip):
        words = {w.strip(".,!?\"'").lower() for w in (clip.get("text") or "").split()}
        return {w for w in words if len(w) > 2 and w not in stop}

    x, y = bag(a), bag(b)
    return bool(x and y) and len(x & y) / min(len(x), len(y)) >= 0.62


def pick_clips(ranked, needed):
    """The best distinct moments that reach the quality bar, best first.

    Fewer good clips beats a full quota of weak ones: the router leaves the
    extra slots empty. At least one clip always ships so a run is never blank.
    """
    if not ranked:
        return []
    chosen = []
    times = known_times()
    ids = {c.get("chunk_id") for c in ranked}
    for clip in ranked:
        if len(chosen) >= max(1, needed):
            break
        # A moment the creator marked is their choice, whatever we scored it.
        marked = any(float(clip.get("start") or 0) <= t <= float(clip.get("end") or 0) for t in times)
        if clip.get("is_promo") or not (marked or float(clip.get("overall_score") or 0) >= MIN_OVERALL_SCORE):
            continue
        twin = clip.get("duplicate_of")
        if twin in ids and any(c.get("chunk_id") == twin for c in chosen):
            continue
        if _too_similar(clip, chosen, 0.2) or any(_said_the_same(clip, c) for c in chosen):
            continue
        chosen.append(clip)
    if not chosen:
        chosen = [ranked[0]]
        print(f"No moment reached {MIN_OVERALL_SCORE}. Keeping the single best one so the campaign is not empty.")
    print(f"Ranker: {len(ranked)} scored, picked {len(chosen)} (asked {needed}).")
    return chosen


def clip_is_complete(c):
    if c.get("ends_on_question"):
        return False
    if c.get("conversation_complete") is False:
        return False
    if c.get("payoff_arrives") is False:
        return False
    completeness = (c.get("scores") or {}).get("completeness")
    if completeness is not None and completeness < 5:
        return False
    return True


def main():

    top_k = get_top_k()
    print(f"Selecting top {top_k} distinct clips for video render...")

    input_file = PROJECT_ROOT / "output" / "analysis.json"

    if not input_file.exists():
        raise FileNotFoundError(f"Analysis file not found: {input_file}")

    with open(input_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    transcript_file = PROJECT_ROOT / "output" / "transcript.json"
    segments = []
    if transcript_file.exists():
        with open(transcript_file, "r", encoding="utf-8") as f:
            segments = (json.load(f) or {}).get("segments") or []

    results = data["results"]
    length = clip_length()
    for clip in results:
        apply_to_clip(clip, segments, max_duration=length.longest, min_duration=length.shortest)

    def order(clip):
        # Unfinished thoughts lose ground, but a great one can still beat a
        # complete clip nobody would watch.
        penalty = (0 if clip_is_complete(clip) else 12) + (8 if clip.get("starts_mid_thought") else 0)
        return ranking_score(clip) - penalty

    ranked_all = sorted(results, key=order, reverse=True)
    top_clips = pick_clips(ranked_all, top_k)
    strong = [c for c in top_clips if float(c.get("overall_score") or 0) >= MIN_OVERALL_SCORE]
    print(f"{len(strong)} of {len(top_clips)} picks score >= {MIN_OVERALL_SCORE}.")
    if len(top_clips) < top_k:
        print(
            f"Only {len(top_clips)} moments cleared the quality bar for {top_k} slots. "
            "The same clip can still go to more than one platform, but no weak clip is added."
        )
    complete_n = sum(1 for c in top_clips if clip_is_complete(c))
    print(f"Selected {len(top_clips)} render(s) ({complete_n} conversation-complete).")

    if not top_clips:
        raise RuntimeError(
            "No scored moments to cut. Try another source, or a later section of the talk."
        )

    brand = load_brand()
    for clip in top_clips:
        for key in ("hook", "summary"):
            clip[key] = clean(clip.get(key), brand)

    output = {
        "total_selected": len(top_clips),
        "requested": top_k,
        "clips": top_clips
    }

    output_file = PROJECT_ROOT / "output" / "clips.json"
    output_file.parent.mkdir(exist_ok=True)

    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=4, ensure_ascii=False)

    print("\n========== TOP CLIPS ==========")

    for clip in top_clips:
        duration = clip.get("duration_seconds", round(clip["end"] - clip["start"], 1))
        print(
            f"""
Chunk: {clip['chunk_id']}
Score: {clip.get('overall_score')}  rank={ranking_score(clip):.1f}  virality={clip.get('virality', {}).get('total')}  words={clip.get('word_score')}  visual={clip.get('visual_score')}  audio={clip.get('audio_energy')}
Why: {clip.get('highlight_reason')}
Time: {clip['start']}s -> {clip['end']}s  ({duration}s)
Hook: {clip.get('hook')}
"""
        )

    print(f"Saved to {output_file}")


if __name__ == "__main__":
    main()
