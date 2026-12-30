"""What YouTube already knows about a video: captions, chapters, Most Replayed.

All of it arrives with the metadata yt-dlp fetches for the download anyway.
Captions let the scan skip transcribing hours of audio, and only listen
closely to the parts that might become clips. Everything here is optional: an
upload, a blocked request or a video without captions just returns nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

LINE_SECONDS = 12.0


def _signature(video: Path) -> str:
    stat = Path(video).stat()
    return f"{stat.st_size}-{int(stat.st_mtime)}"


def hints_path(video: Path) -> Path:
    return Path(video).with_suffix(".hints.json")


def _caption_url(info):
    """The original-language track. Machine translations are never used."""
    language = str(info.get("language") or "").split("-")[0]
    manual, auto = info.get("subtitles") or {}, info.get("automatic_captions") or {}
    names = []
    if language:
        names += [(manual, k) for k in manual if k.split("-")[0] == language]
        names += [(auto, f"{language}-orig"), (auto, language)]
    names += [(auto, k) for k in auto if k.endswith("-orig")]
    for tracks, name in names:
        for item in tracks.get(name) or []:
            if item.get("ext") == "json3" and item.get("url"):
                return item["url"]
    return None


def parse_captions(data):
    """YouTube json3 to ~12 second lines."""
    pieces = []
    for event in data.get("events") or []:
        begin = event.get("tStartMs")
        if begin is None:
            continue
        for seg in event.get("segs") or []:
            text = str(seg.get("utf8") or "").replace("\n", " ").strip()
            if text and not (text.startswith("[") and text.endswith("]")):
                pieces.append(((begin + (seg.get("tOffsetMs") or 0)) / 1000.0, text, event.get("dDurationMs") or 0))
    pieces.sort(key=lambda p: p[0])
    lines, bucket = [], []
    for i, (t, text, length) in enumerate(pieces):
        following = pieces[i + 1][0] if i + 1 < len(pieces) else t + min(4.0, max(0.5, length / 1000.0))
        bucket.append((t, text))
        full = following - bucket[0][0] >= LINE_SECONDS
        # Prefer ending on a sentence or a pause over a hard time limit.
        natural = text.endswith((".", "?", "!")) and following - bucket[0][0] >= LINE_SECONDS / 3
        if full or natural or following - t > 3.0 or i + 1 == len(pieces):
            end = min(following, t + 4.0)
            lines.append({"start": round(bucket[0][0], 2), "end": round(max(end, bucket[0][0] + 0.2), 2),
                          "text": " ".join(b[1] for b in bucket)})
            bucket = []
    return lines


def collect(ydl, info):
    """Called while yt-dlp is open, so captions use the same session."""
    if not isinstance(info, dict):
        return {}
    found = {
        "heatmap": [
            [h["start_time"], h["end_time"], h["value"]] for h in info.get("heatmap") or []
            if all(isinstance(h.get(k), (int, float)) for k in ("start_time", "end_time", "value"))
        ],
        "chapters": [
            {"start": c["start_time"], "title": str(c.get("title") or "")[:100]}
            for c in info.get("chapters") or [] if isinstance(c.get("start_time"), (int, float))
        ],
        "title": str(info.get("title") or "")[:200],
        "captions": [],
    }
    try:
        url = _caption_url(info)
        if url:
            found["captions"] = parse_captions(json.loads(ydl.urlopen(url).read().decode("utf-8")))
    except Exception as exc:
        print(f"YouTube captions not available ({str(exc)[:120]}). The audio will be transcribed instead.")
    print(f"From YouTube: {len(found['captions'])} caption lines, {len(found['chapters'])} chapters, "
          f"Most Replayed {'yes' if found['heatmap'] else 'no'}")
    return found


def save(video: Path, found: dict, start=None, end=None):
    """Store hints in the downloaded file's own time, which may be a section."""
    offset, stop = float(start or 0), float(end) if end is not None else float("inf")
    shifted = {
        "signature": _signature(video),
        "title": found.get("title") or "",
        "heatmap": [[round(a - offset, 2), round(b - offset, 2), v] for a, b, v in found.get("heatmap") or [] if b > offset and a < stop],
        "chapters": [{**c, "start": max(0.0, round(c["start"] - offset, 2))} for c in found.get("chapters") or [] if c["start"] < stop],
        "captions": [
            {**c, "start": round(c["start"] - offset, 2), "end": round(c["end"] - offset, 2)}
            for c in found.get("captions") or [] if c["start"] >= offset and c["end"] <= stop
        ],
    }
    hints_path(video).write_text(json.dumps(shifted, ensure_ascii=False), encoding="utf-8")


def load(video: Path, duration: float) -> dict:
    empty = {"heatmap": [], "chapters": [], "captions": [], "title": ""}
    try:
        data = json.loads(hints_path(video).read_text(encoding="utf-8"))
        if data.get("signature") != _signature(video):
            return empty  # left over from another video
    except (OSError, ValueError, AttributeError):
        return empty
    captions = data.get("captions") or []
    # Captions that stop early would hide the rest of the episode.
    if not captions or captions[-1]["end"] < duration * 0.8 or len(captions) < duration / 60:
        data["captions"] = []
    return {**empty, **data}


def known(video: Path) -> bool:
    """True when YouTube was already asked about exactly this file."""
    try:
        return json.loads(hints_path(video).read_text(encoding="utf-8")).get("signature") == _signature(video)
    except (OSError, ValueError, AttributeError):
        return False


def replayed_peaks(heatmap, count=8):
    """The most rewatched stretches. The opening is always high, so skip it."""
    rows = sorted((h for h in heatmap or [] if h[0] > 30), key=lambda h: h[2], reverse=True)
    values = sorted(h[2] for h in rows)
    if len(values) < 10:
        return []
    floor = values[len(values) // 2] * 1.25
    picked = []
    for a, b, v in rows:
        if v < floor or len(picked) >= count:
            break
        if all(abs(a - p[0]) > 45 for p in picked):
            picked.append((a, b))
    return sorted(picked)
