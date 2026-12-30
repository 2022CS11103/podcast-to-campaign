"""
Quality gate for rendered shorts.

Measures the finished file. A critical failure gets one retry with the safest
settings (see edit_executor.render_checked).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.append(str(PROJECT_ROOT))

from config.editing_style import QUALITY_RUBRIC

SILENCE_SCAN_SECONDS = 4.0


def probe(path: Path) -> dict:
    """Resolution, duration, and audio presence. Empty dict if ffprobe fails."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "stream=codec_type,width,height",
                "-show_entries", "format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if result.returncode != 0:
            return {}
        data = json.loads(result.stdout or "{}")
    except Exception:
        return {}

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {
        "width": int(video.get("width") or 0) if video else 0,
        "height": int(video.get("height") or 0) if video else 0,
        "duration": round(duration, 2),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def lead_silence(path: Path) -> float | None:
    """Seconds of silence before the first audio. None when undetectable."""
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-nostats", "-t", str(SILENCE_SCAN_SECONDS),
                "-i", str(path), "-af", "silencedetect=noise=-35dB:d=0.25",
                "-f", "null", "-",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except Exception:
        return None
    log = (result.stderr or "") + (result.stdout or "")
    if "silence_start" not in log:
        return 0.0
    starts = [float(m) for m in re.findall(r"silence_start: ([0-9.]+)", log)]
    ends = [float(m) for m in re.findall(r"silence_end: ([0-9.]+)", log)]
    if not starts or min(starts) > 0.15:
        return 0.0
    return round(min(ends), 2) if ends else SILENCE_SCAN_SECONDS


def loudness(path: Path) -> float | None:
    """Average volume in dB. None when undetectable."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except OSError:
        return None
    found = re.search(r"mean_volume: (-?[0-9.]+) dB", result.stderr or "")
    return float(found.group(1)) if found else None


def evaluate(video: Path, expected_cues: int = None) -> dict:
    """Score one rendered short. expected_cues=None means captions are off."""
    rubric = QUALITY_RUBRIC
    info = probe(video)
    checks = []

    def add(check_id, label, ok, detail, weight=1, critical=False):
        checks.append({
            "id": check_id, "label": label, "ok": bool(ok),
            "detail": detail, "weight": weight, "critical": critical,
        })

    if not info:
        add("readable", "File is readable", False, "ffprobe could not read the render",
            weight=4, critical=True)
        return _finalize(checks, info, 0)

    add(
        "frame", "Vertical 1080x1920",
        info["width"] == rubric["width"] and info["height"] == rubric["height"],
        f"{info['width']}x{info['height']}",
        weight=3, critical=True,
    )

    duration = info["duration"]
    lo = rubric["min_seconds"]
    hi = rubric["max_seconds"]
    add(
        "duration", "Duration inside platform range",
        lo <= duration <= hi, f"{duration}s (allowed {lo:.0f}-{hi:.0f}s)",
        weight=3, critical=True,
    )

    add(
        "audio", "Dialogue track present",
        info["has_audio"] or not rubric["require_audio"],
        "audio stream found" if info["has_audio"] else "no audio stream",
        weight=3, critical=True,
    )

    if expected_cues is not None:
        needed = max(1, int((duration / 10.0) * rubric["min_cues_per_10s"]))
        add(
            "captions", "Enough caption cues",
            expected_cues >= needed, f"{expected_cues} cues, {needed} needed for {duration}s",
            weight=2,
        )

    level = loudness(video) if info["has_audio"] else None
    add(
        "loudness", "Speech is loud enough",
        level is None or level >= -32,
        "unmeasured" if level is None else f"{level} dB average",
        weight=2,
    )

    silence = lead_silence(video)
    add(
        "cold_open", "No silent runway",
        silence is None or silence <= rubric["max_lead_silence"],
        "unmeasured" if silence is None else f"{silence}s before first audio",
        weight=2,
    )

    return _finalize(checks, info, None)


def _finalize(checks, info, forced_score):
    total = sum(c["weight"] for c in checks) or 1
    earned = sum(c["weight"] for c in checks if c["ok"])
    score = forced_score if forced_score is not None else round(100 * earned / total)
    critical_failed = [c["id"] for c in checks if c["critical"] and not c["ok"]]
    failures = [c["id"] for c in checks if not c["ok"]]
    return {
        "score": score,
        "passed": not critical_failed and score >= QUALITY_RUBRIC["pass_score"],
        "critical_failures": critical_failed,
        "failures": failures,
        "checks": checks,
        "probe": info,
    }


def summarize(reports: list) -> dict:
    scored = [r for r in reports if isinstance(r, dict) and r.get("score") is not None]
    if not scored:
        return {"clips": reports, "average_score": None, "passed": 0, "failed": 0}
    return {
        "clips": reports,
        "average_score": round(sum(r["score"] for r in scored) / len(scored)),
        "passed": sum(1 for r in scored if r.get("passed")),
        "failed": sum(1 for r in scored if not r.get("passed")),
        "rubric": QUALITY_RUBRIC,
    }


def main():
    if len(sys.argv) < 2:
        print("Usage: python scripts/video/edit_quality.py <short.mp4>")
        sys.exit(2)
    print(json.dumps(evaluate(Path(sys.argv[1])), indent=2))


if __name__ == "__main__":
    main()
