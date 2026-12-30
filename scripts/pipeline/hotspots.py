"""Smart router: which few minutes of a long video deserve a listen?

Used when there is no transcript to read cheaply. Nothing here calls a model.

  known times   whatever the creator typed always goes first
  Most Replayed what viewers already rewatched (YouTube links)
  comedy/gaming where the room gets loud compared with the minutes around it
  podcast/talk  skip the intro, split the rest in six, late and middle first,
                and take the liveliest stretch of each part
"""

from __future__ import annotations

import numpy as np

SLICE_SECONDS = 300
MAX_SLICES = 10
INTRO_SECONDS = 360
OUTRO_SECONDS = 60
STEP = 5.0  # seconds per loudness reading


def _levels(rms):
    """(average, peak) loudness per 5 seconds."""
    if not rms or len(rms) < 2:
        return np.zeros(0), np.zeros(0)
    values = np.array([float(r["rms"]) for r in rms])
    # Grouped by clock time. Counting readings instead drifts minutes over hours.
    bins = (np.array([float(r["t"]) for r in rms]) // STEP).astype(int)
    total = int(bins.max()) + 1
    peak = np.zeros(total)
    np.maximum.at(peak, bins, values)
    counts = np.maximum(np.bincount(bins, minlength=total), 1)
    return np.bincount(bins, weights=values, minlength=total) / counts, peak


def excitement(rms):
    """How far each 5 s peak rises above its surrounding two minutes.

    Relative, so a quiet guest laughing counts and constant music does not.
    """
    _, peak = _levels(rms)
    out = np.zeros(len(peak))
    for i in range(len(peak)):
        around = np.median(peak[max(0, i - 12): i + 13])
        if around > 0:
            out[i] = max(0.0, peak[i] / around - 1.35)
    return out


def liveliness(rms):
    """Animated speech moves up and down. Flat speech and dead air do not."""
    mean, peak = _levels(rms)
    if not len(mean):
        return mean
    typical = np.median(mean[mean > 0]) if (mean > 0).any() else 1.0
    talking = np.clip(mean / max(typical, 1e-6), 0, 1)
    return talking * np.clip(peak / np.maximum(mean, 1e-6) - 1, 0, 3)


def _best_window(score, start, end, size):
    """Start time of the highest scoring `size` seconds inside [start, end]."""
    a, n = int(start // STEP), int(size // STEP)
    b = min(len(score), int(end // STEP))
    if b - a <= n:
        return start
    running = np.convolve(score[a:b], np.ones(n), "valid")
    return float((a + int(np.argmax(running))) * STEP)


def _spike_starts(rms, start, end, size, count):
    score = excitement(rms).copy()
    score[: int(start // STEP)] = 0
    score[int(end // STEP):] = 0
    starts = []
    n = int(size // STEP)
    while len(starts) < count and len(score) >= n and score.max(initial=0) > 0:
        at = int(np.argmax(np.convolve(score, np.ones(n), "valid")))
        if score[at:at + n].sum() <= 0:
            break
        # Centre the slice on what was loud: a joke needs its setup.
        loud = np.nonzero(score[at:at + n])[0]
        middle = (at + (loud[0] + loud[-1]) / 2) * STEP
        starts.append(max(0.0, middle - size / 2))
        score[at:at + n] = 0
    return starts


def _talk_starts(rms, start, end, size, count):
    score = liveliness(rms)
    part = (end - start) / 6
    # Endings (rapid fire, confessions) first, then the middle, the opening last.
    order = [5, 3, 2, 4, 1, 0]
    starts = [_best_window(score, start + part * i, start + part * (i + 1), size) for i in order]
    # Long parts have room for a second look, late and middle again first.
    for i, first in zip(order, list(starts)):
        lo, hi = start + part * i, start + part * (i + 1)
        before, after = first - lo, hi - (first + size)
        if max(before, after) >= size:
            starts.append(_best_window(score, lo, first, size) if before > after
                          else _best_window(score, first + size, hi, size))
    return starts[:count]


def find_slices(duration, rms, genre="auto", replayed=(), known=(), size=SLICE_SECONDS, count=MAX_SLICES):
    """[{start, end, why}] in the order they should be checked."""
    start = INTRO_SECONDS if duration > INTRO_SECONDS * 4 else duration * 0.1
    end = max(start + size, duration - OUTRO_SECONDS)
    picks = [(t - size * 0.3, "you marked it") for t in known if t < duration]
    picks += [((a + b) / 2 - size / 2, "most replayed") for a, b in replayed]
    loud = [(t, "loud reaction") for t in _spike_starts(rms, start, end, size, count)] if genre != "interview" else []
    talk = [(t, "lively talk") for t in _talk_starts(rms, start, end, size, count)] if genre != "comedy" or len(loud) < count else []
    if genre == "auto":
        picks += [p for pair in zip(talk, loud) for p in pair] + talk[len(loud):] + loud[len(talk):]
    else:
        picks += loud + talk
    out = []
    for at, why in picks:
        a = min(max(0.0, at), max(0.0, duration - size))
        b = min(duration, a + size)
        # A little overlap is fine. Mostly the same five minutes is not.
        if any(min(b, o["end"]) - max(a, o["start"]) > size * 0.35 for o in out):
            continue
        out.append({"start": round(a, 1), "end": round(b, 1), "why": why})
        if len(out) >= count:
            break
    return out
