"""One clip's edit as plain data.

The AI writes the first recipe, the clip editor in the studio changes it, and
the renderer only ever reads a recipe. So a manual edit and an AI edit go
through exactly the same code.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from config.caption_looks import LOOKS
from config.effects import EFFECT_LEVELS
from config.platform_specs import SHORTS_PLATFORM_MAX_SECONDS
from scripts.video.captions import DEFAULT_ACCENT, SIZES, STYLES
from scripts.video.cuts import LEVELS
from scripts.video.reframe import LAYOUTS

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
EDITS_FILE = PROJECT_ROOT / "output" / "clip_edits.json"
MIN_SECONDS = 3.0
# How far past the AI's window the editor may reach.
EDITOR_SLACK_SECONDS = 45.0


def default_recipe(clip, plan=None, show=None, captions=True):
    """The AI's edit: director's trim and zooms, cutting level from the show."""
    plan, show = plan or {}, show or {}
    start, end = float(clip["start"]), float(clip["end"])
    trim = plan.get("trim") if isinstance(plan.get("trim"), dict) else {}
    try:
        a, b = float(trim.get("start", start)), float(trim.get("end", end))
        if b - a >= MIN_SECONDS:
            start, end = a, b
    except (TypeError, ValueError):
        pass
    pace = plan.get("pace") or "medium"
    if show.get("id") == "comedy" or pace == "fast":
        level = "tight"
    elif pace == "hold":
        level = "off"
    else:
        level = "natural"
    return {
        "start": round(start, 2),
        "end": round(end, 2),
        "removed": [],
        "fixes": {},
        "cut_level": level,
        "drop_fillers": bool(plan.get("drop_fillers", True)),
        "layout": "auto",
        "zooms": True,
        "effects": "full",
        "graphics": True,
        "broll": True,
        "sfx": True,
        "music": True,
        "hidden": [],
        "captions": bool(captions),
        "caption_style": "kinetic",
        "roman": True,
        "caption_size": "medium",
        "caption_topic": "auto",
        "accent": DEFAULT_ACCENT,
        "title": (clip.get("hook") or "").strip()[:80],
    }


def clean_recipe(raw, base, source_seconds=None):
    """Validate an edit from the browser. Raises ValueError with a fixable reason."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(base)

    def number(value, name):
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number of seconds.") from None
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"{name} must be a number of seconds.")
        return round(value, 3)

    out["start"] = max(0.0, number(raw.get("start", base["start"]), "Start"))
    out["end"] = number(raw.get("end", base["end"]), "End")
    if source_seconds:
        out["end"] = min(out["end"], round(source_seconds, 3))
    if out["end"] - out["start"] < MIN_SECONDS:
        raise ValueError(f"A clip needs at least {MIN_SECONDS:.0f} seconds.")

    removed = []
    for item in (raw.get("removed", base.get("removed")) or [])[:400]:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("Each removed part needs a start and an end.")
        a, b = number(item[0], "Removed start"), number(item[1], "Removed end")
        if b > a:
            removed.append([a, b])
    out["removed"] = sorted(removed)

    fixes = raw.get("fixes", base.get("fixes")) or {}
    if not isinstance(fixes, dict):
        raise ValueError("Caption fixes must be a word list.")
    out["fixes"] = {
        str(k): str(v)[:60] for k, v in list(fixes.items())[:400]
        if re.fullmatch(r"\d+\.\d{2}", str(k))
    }

    for key, allowed in (("cut_level", LEVELS), ("layout", LAYOUTS), ("caption_style", STYLES), ("caption_size", SIZES),
                         ("caption_topic", {"auto", *LOOKS}),
                         ("effects", EFFECT_LEVELS)):
        value = raw.get(key, base[key])
        if value not in allowed:
            raise ValueError(f"Unknown {key.replace('_', ' ')}: {value}")
        out[key] = value
    for key in ("drop_fillers", "zooms", "captions", "roman", "graphics", "broll", "sfx", "music"):
        out[key] = bool(raw.get(key, base[key]))
    hidden = raw.get("hidden", base.get("hidden")) or []
    if not isinstance(hidden, list):
        raise ValueError("Hidden effects must be a list.")
    out["hidden"] = [
        str(h) for h in hidden[:60] if re.fullmatch(r"(punch|stat|board|broll):\d+\.\d{2}", str(h))
    ]
    accent = str(raw.get("accent", base["accent"]))
    out["accent"] = accent if re.fullmatch(r"#[0-9a-fA-F]{6}", accent) else base["accent"]
    out["title"] = str(raw.get("title", base["title"]) or "").strip()[:80]
    return out


def check_length(seconds):
    if seconds > SHORTS_PLATFORM_MAX_SECONDS + 0.5:
        raise ValueError(
            f"This cut runs {seconds:.0f}s. Shorts allow {SHORTS_PLATFORM_MAX_SECONDS}s, so trim it a little."
        )


def load_edits():
    try:
        data = json.loads(EDITS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_saving = threading.Lock()


def save_edit(index, recipe):
    with _saving:
        edits = load_edits()
        edits[str(index)] = recipe
        EDITS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = EDITS_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(edits, indent=2, ensure_ascii=False), encoding="utf-8")
        temp.replace(EDITS_FILE)
