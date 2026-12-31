"""
Canonical rules for how long each piece of content should be,
which platforms it belongs on, and roughly what a job costs.

This is the source of truth the clip selector, ranker, router,
and cost estimator all read from — so duration / mix / pricing
decisions stay consistent instead of being hardcoded in scripts.
"""

import os

# Platforms that require a rendered vertical video file.
VIDEO_PLATFORMS = ("youtube_shorts", "instagram_reels", "tiktok")

# Platforms that reuse clip insights as text (no extra video render).
TEXT_PLATFORMS = ("linkedin", "twitter", "blog", "newsletter")

# Always produced once per long-form source, not allocated per-clip.
PILLAR_OUTPUTS = ("blog", "newsletter")

PLATFORM_SPECS = {
    "youtube_shorts": {
        "label": "YouTube Shorts",
        "format": "vertical_video",
        "min_seconds": 15,
        "ideal_seconds": 55,
        "max_seconds": 180,
        "hook_seconds": 3,
        "why": "Room for the setup, the point and the payoff. The hook still has to land in the first 3 seconds.",
        "posting_cadence_days": 3,
    },
    "instagram_reels": {
        "label": "Instagram Reels",
        "format": "vertical_video",
        "min_seconds": 12,
        "ideal_seconds": 50,
        "max_seconds": 180,
        "hook_seconds": 2,
        "why": "One complete idea. Every second has to earn the next one.",
        "posting_cadence_days": 3,
    },
    "tiktok": {
        "label": "TikTok",
        "format": "vertical_video",
        "min_seconds": 12,
        "ideal_seconds": 45,
        "max_seconds": 180,
        "hook_seconds": 1.5,
        "why": "First 1–2 seconds decide the loop. Prefer a question or bold claim on screen immediately.",
        "posting_cadence_days": 2,
    },
    "linkedin": {
        "label": "LinkedIn",
        "format": "text_post",
        "min_words": 500,
        "ideal_words": 800,
        "max_words": 1200,
        "why": "Thought-leadership posts in the 120–200 word range get more dwell time than dump-and-hashtag.",
        "posting_cadence_days": 7,
    },
    "twitter": {
        "label": "X",
        "format": "thread",
        "min_tweets": 5,
        "ideal_tweets": 8,
        "max_tweets": 15,
        "why": "A 5–7 tweet thread from one insight outperforms a single clip dump. Lead tweet is the hook.",
        "posting_cadence_days": 4,
    },
    "blog": {
        "label": "SEO blog",
        "format": "article",
        "min_words": 900,
        "ideal_words": 1200,
        "max_words": 1500,
        "why": "One pillar article per talk, targeting a searchable course/topic keyword. Shorts do not rank; this does.",
        "posting_cadence_days": 30,
    },
    "newsletter": {
        "label": "Newsletter",
        "format": "email",
        "min_words": 220,
        "ideal_words": 320,
        "max_words": 450,
        "why": "One email per talk. Warm recap + one clip CTA + course link. Not a transcript dump.",
        "posting_cadence_days": 14,
    },
}

# Candidate windows the parser will try to cut on. Each talk is sliced
# toward these targets, then scored. Ranker maps windows onto platforms.
CANDIDATE_TARGET_SECONDS = (20, 35, 50)
CANDIDATE_MIN_SECONDS = 12
CANDIDATE_MAX_SECONDS = 60
# Hard cap on Gemini analysis calls per job (cost control).
MAX_ANALYZED_CANDIDATES = 12

# Scan stops once this many unique moments look "good enough".
# The ranker keeps nothing below it, except moments the creator marked.
MIN_OVERALL_SCORE = 60

# Worth another look while scanning, never worth posting.
USABLE_SCORE_FLOOR = 48

# Encode distinct moments for Shorts vs Reels when we can.
# Cap keeps long talks cheap; still high enough for 5 Shorts + 5 Reels
# without copying the exact same cut into multiple slots.
MAX_UNIQUE_RENDERS = 12

# Transcribe/score the talk in slices. Keep going until we have enough
# high-score clips for the requested Reels + Shorts count.
# Long enough for several pieces to be transcribed together.
SCAN_WINDOW_SECONDS = 240
# Overlap so a sentence that straddles a chunk edge is not chopped in half.
SCAN_OVERLAP_SECONDS = 6
# Safety cap. Long podcasts often save the best story for the second hour.
HARD_MAX_SCAN_SECONDS = int(os.getenv("MAX_SCAN_MINUTES") or 180) * 60

# The scan is a funnel: map the whole episode in one call, then study only the
# best windows, most promising first, and stop when the plan is filled.
# Without captions, a quick scan of anything longer checks slices only.
SLICES_OVER_SECONDS = 25 * 60
CANDIDATE_POOL_MIN = 10
CANDIDATE_POOL_MAX = 24
CANDIDATE_CONTEXT_SECONDS = 25
# Uploads longer than this get a quick first transcript when the language is
# known to be English. The windows that matter are transcribed again properly.
COARSE_OVER_SECONDS = 40 * 60
COARSE_MODEL = os.getenv("WHISPER_COARSE_MODEL") or "tiny.en"

# Gemini reads the talk in stretches this long and marks the moments itself.
# One call covers ~5 minutes, versus one call per minute before.
MOMENT_BLOCK_SECONDS = 300
MOMENT_BLOCK_OVERLAP_SECONDS = 45
MOMENTS_PER_BLOCK = 4
# Finalists compared side by side in one last call, so a 78 from minute 5 and
# a 78 from minute 50 actually mean the same thing.
FINALIST_POOL = 24
# Stretches read by Gemini at the same time.
MOMENT_PARALLEL = 4

# Main clip must leave room for the brand end card inside platform limits.
# Shorts and Reels both accept up to three minutes.
SHORTS_PLATFORM_MAX_SECONDS = 180
REELS_PLATFORM_MAX_SECONDS = 180
END_SCREEN_BUFFER_SECONDS = 3
SHORTS_CONTENT_MAX_SECONDS = SHORTS_PLATFORM_MAX_SECONDS - END_SCREEN_BUFFER_SECONDS
REELS_CONTENT_MAX_SECONDS = REELS_PLATFORM_MAX_SECONDS - END_SCREEN_BUFFER_SECONDS
# One master render is copied to Shorts + Reels — cap at the Shorts body limit.
# The hard ceiling. The length actually aimed for is in config/clip_length.py.
MASTER_CLIP_MAX_SECONDS = SHORTS_CONTENT_MAX_SECONDS

# Picture energy is skipped during scan so Whisper can finish a chunk
# and score it immediately. Caption/zoom still use the transcript.
VIDEO_ANALYSIS_ENABLED = False

# A/B: three hook/caption variants per clip. Variant A ships first;
# B/C are held for tests or used if A underperforms.
AB_VARIANT_IDS = ("A", "B", "C")

# Repost a winner after this many days on a second platform or with
# the winning variant as the thumbnail/hook.
REPOST_AFTER_DAYS = 14
WINNER_MIN_VIEWS = 500
WINNER_MIN_ENGAGEMENT_RATE = 0.04  # likes+comments / views


def video_platform_keys(plan: dict) -> list:
    return [k for k in plan.keys() if k in VIDEO_PLATFORMS]


def text_platform_keys(plan: dict) -> list:
    return [k for k in plan.keys() if k in TEXT_PLATFORMS]


def video_slot_demand(plan: dict) -> int:
    """How many platform video files to copy (2 Reels + 1 Short = 3)."""
    total = 0
    for k in video_platform_keys(plan):
        try:
            total += int(plan[k].get("count", 0))
        except (TypeError, ValueError):
            pass
    return total


def video_clip_demand(plan: dict) -> int:
    """
    Unique ffmpeg renders. Shorts and Reels should be different moments
    when the talk has enough strong clips, so demand is the sum of video
    slots, capped — not max(platform).
    """
    return min(video_slot_demand(plan), MAX_UNIQUE_RENDERS) or 0


def clips_wanted(plan: dict, quick: bool) -> int:
    """How many different moments a run looks for.

    Quick: enough to fill the fullest platform, so 4 Reels and 5 Shorts need
    five, and the same clip may go to both apps. Thorough: a different moment
    for every slot.
    """
    largest = min(largest_video_count(plan), MAX_UNIQUE_RENDERS)
    return largest if quick else video_clip_demand(plan)


def largest_video_count(plan: dict) -> int:
    counts = []
    for k in video_platform_keys(plan):
        try:
            n = int(plan[k].get("count", 0))
        except (TypeError, ValueError):
            continue
        if n > 0:
            counts.append(n)
    return max(counts) if counts else 0


def duration_fit(duration_seconds: float, platform: str) -> float:
    """
    0–1 score of how well a clip length matches a platform.
    Used by the ranker so a 55s explainer is not sent to Reels.
    """
    spec = PLATFORM_SPECS.get(platform) or {}
    lo = spec.get("min_seconds")
    hi = spec.get("max_seconds")
    ideal = spec.get("ideal_seconds")
    if lo is None or hi is None or ideal is None:
        return 0.5
    if duration_seconds < lo or duration_seconds > hi:
        return 0.0
    # triangular peak at ideal
    span = max(ideal - lo, hi - ideal, 1)
    return max(0.0, 1.0 - abs(duration_seconds - ideal) / span)


def platforms_for_duration(duration_seconds: float) -> list:
    return [
        p
        for p in VIDEO_PLATFORMS
        if duration_fit(duration_seconds, p) > 0
    ]


def platform_label(platform) -> str:
    """The name as the platform writes it: YouTube, LinkedIn, TikTok."""
    return (PLATFORM_SPECS.get(platform) or {}).get("label") or str(platform or "Post").replace("_", " ").title()
