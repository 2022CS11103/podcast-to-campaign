"""Choose which slices of the source survive: dead air, fillers, manual removals.

Whisper's word edges are approximate, so a cut is only made where the audio is
actually quiet. That keeps laughter and stops words being clipped.
"""

from __future__ import annotations

import re

import numpy as np

from config.editing_style import FILLER_DROP

# Longest pause left alone, then the breath kept on each side of a cut.
LEVELS = {
    "off": None,
    "natural": {"gap": 0.36, "before": 0.14, "after": 0.12},
    "tight": {"gap": 0.28, "before": 0.07, "after": 0.07},
}
LEAD_IN = 0.10
TAIL_OUT = 0.28


def words_in(segments, start, end):
    """Timed words in a window. Lines without word timings are spread evenly."""
    rows = []
    for seg in segments or []:
        try:
            s0, s1 = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if s1 <= start or s0 >= end:
            continue
        words = seg.get("words") or []
        estimated = not words
        if estimated:
            tokens = (seg.get("text") or "").split()
            weights = [len(t) + 2 for t in tokens]
            clock, total = s0, sum(weights) or 1
            words = []
            for token, weight in zip(tokens, weights):
                step = (s1 - s0) * weight / total
                words.append({"word": token, "start": clock, "end": clock + step})
                clock += step
        for word in words:
            token = (word.get("word") or "").strip()
            try:
                a, b = float(word["start"]), float(word["end"])
            except (KeyError, TypeError, ValueError):
                continue
            # Midpoint test: a word belongs to the window it is mostly in.
            if token and start <= (a + b) / 2 < end:
                rows.append({
                    "word": token, "start": round(a, 3), "end": round(max(b, a + 0.04), 3),
                    "estimated": estimated,
                })
    rows.sort(key=lambda r: r["start"])
    return rows


def is_filler(token):
    return re.sub(r"[^a-z']", "", (token or "").lower()) in FILLER_DROP


def _level(audio, rate, origin, a, b):
    i, j = int(max(0, a - origin) * rate), int(max(0, b - origin) * rate)
    chunk = audio[i:j]
    if len(chunk) < rate * 0.03:
        return 0.0
    hop = max(1, int(rate * 0.03))
    return float(max(
        np.sqrt(np.mean(np.square(chunk[k:k + hop]))) for k in range(0, len(chunk), hop)
    ))


def keep_ranges(words, start, end, level="natural", removed=None, drop_fillers=True,
                audio=None, rate=16000, origin=0.0, keep_tail=False, hold=()):
    """Source (start, end) slices to keep, in order and never overlapping.

    `hold` lists dramatic pauses: silence there is shortened to about 0.7 s, not cut.
    """
    rules = LEVELS.get(level, LEVELS["natural"])
    removed = [(float(a), float(b)) for a, b in removed or [] if float(b) > float(a)]

    def cut_by_hand(word):
        mid = (word["start"] + word["end"]) / 2
        return any(a <= mid < b for a, b in removed)

    kept, skipped_before = [], []
    skipped = False
    for word in words:
        if cut_by_hand(word) or (drop_fillers and not word["estimated"] and is_filler(word["word"])):
            skipped = True
            continue
        kept.append(word)
        skipped_before.append(skipped)
        skipped = False
    if not kept:
        return [(start, end)]

    speech = None
    if audio is not None and len(audio):
        levels = [_level(audio, rate, origin, w["start"], w["end"]) for w in kept[:80]]
        speech = float(np.median([v for v in levels if v > 0] or [0])) or None

    def quiet(a, b):
        # Unknown loudness counts as quiet: the gap itself is the evidence.
        if speech is None:
            return True
        return _level(audio, rate, origin, a + 0.08, b - 0.04) < speech * 0.45

    first, last = kept[0], kept[-1]
    head = max(start, first["start"] - LEAD_IN)
    tail = min(end, last["end"] + TAIL_OUT)
    ended_early = skipped  # the closing words were removed by hand
    if not ended_early and (keep_tail or not quiet(last["end"], end)) and end - last["end"] > TAIL_OUT:
        tail = end

    ranges = [[head, None]]
    for prev, word, dropped in zip(kept, kept[1:], skipped_before[1:]):
        gap = word["start"] - prev["end"]
        if dropped:
            # Stay clear of the removed word on both sides.
            pad = 0.03
            if gap > 0.02:
                ranges[-1][1] = min(prev["end"] + pad, word["start"])
                ranges.append([max(word["start"] - pad, ranges[-1][1]), None])
        elif rules and gap > rules["gap"] and not prev["estimated"] and quiet(prev["end"], word["start"]):
            before, after = rules["before"], rules["after"]
            if any(prev["end"] - 0.4 <= t <= word["start"] + 0.4 for t in hold):
                if gap <= 0.9:
                    continue
                before, after = 0.45, 0.25
            ranges[-1][1] = prev["end"] + before
            ranges.append([word["start"] - after, None])
    ranges[-1][1] = tail
    return [(round(a, 3), round(b, 3)) for a, b in ranges if b - a >= 0.08] or [(start, end)]


def split_at(ranges, shots, zooms=None, fps=30.0):
    """Cut kept ranges at camera changes and zoom edges, on whole output frames.

    Whole frames matter: rounding each piece separately is how captions and
    lips slowly drift apart over a clip with twenty cuts.
    """
    zooms = zooms or []
    pieces = []
    for number, (a, b) in enumerate(ranges):
        marks = {a, b}
        for shot in shots:
            if a + 0.2 < shot["start"] < b - 0.2:
                marks.add(shot["start"])
        for z in zooms:
            for t in (z["start"], z["end"]):
                if a + 0.3 < t < b - 0.3:
                    marks.add(t)
        points = sorted(marks)
        clock = a
        for p, q in zip(points, points[1:]):
            frames = int(round((q - clock) * fps))
            if frames < 1:
                continue
            mid = (p + q) / 2
            zoom = next((z["zoom"] for z in zooms if z["start"] <= mid < z["end"]), None)
            shot = next((s for s in shots if s["start"] <= mid < s["end"]), shots[-1])
            pieces.append({
                "src_start": round(clock, 4),
                "src_end": round(clock + frames / fps, 4),
                "frames": frames,
                "shot": shot,
                "zoom": zoom or 1.0,
                "range": number,
            })
            clock += frames / fps
    return pieces


def remap_span(a, b, pieces):
    """Where a source moment lands in the finished clip. (None, None) if cut."""
    clock, t0, t1 = 0.0, None, None
    for piece in pieces:
        lo, hi = max(a, piece["src_start"]), min(b, piece["src_end"])
        if hi > lo:
            if t0 is None:
                t0 = clock + lo - piece["src_start"]
            t1 = clock + hi - piece["src_start"]
        clock += piece["src_end"] - piece["src_start"]
    return t0, t1
