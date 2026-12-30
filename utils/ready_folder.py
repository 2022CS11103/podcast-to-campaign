"""output/ready_to_post: only finished videos and their text, nothing else.

The rest of output/ is working files the app needs. This folder is the one a
person opens to post from.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT = PROJECT_ROOT / "output"
READY = OUTPUT / "ready_to_post"
VIDEO = ("youtube_shorts", "instagram_reels", "tiktok")
NOT_POSTED = {"rejected", "skipped"}


def _name(text, fallback):
    slug = "-".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))[:40].strip("-")
    return slug or fallback


def _active(item):
    variants = [v for v in item.get("variants") or [] if isinstance(v, dict)]
    return next((v for v in variants if v.get("id") == item.get("active_variant", "A")), variants[0] if variants else {})


def _path(value):
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


def build(output=None):
    """Rebuild the folder from the content bank. Returns (videos, posts)."""
    output = Path(output or OUTPUT)
    ready = output / READY.name
    try:
        items = json.loads((output / "content_bank.json").read_text(encoding="utf-8")).get("items") or []
    except (OSError, ValueError, AttributeError):
        items = []
    # A preview left open in Windows can lock one file. Replace the rest anyway.
    shutil.rmtree(ready, ignore_errors=True)
    ready.mkdir(parents=True, exist_ok=True)

    counts, plan, videos, posts = {}, [], 0, 0
    for item in sorted(items, key=lambda i: str(i.get("scheduled_date") or "")):
        platform = str(item.get("assigned_platform") or "posts")
        if item.get("status") in NOT_POSTED or not re.fullmatch(r"\w+", platform):
            continue
        source = None
        if platform in VIDEO:
            choices = [_path(item[k]) for k in ("platform_video_file", "video_file") if item.get(k)]
            source = next((p for p in choices if p.is_file()), None)
            if source is None:
                continue
        active = _active(item)
        hook = active.get("hook") or item.get("hook") or ""
        caption = active.get("caption") or item.get("summary") or ""
        counts[platform] = counts.get(platform, 0) + 1
        stem = f"{counts[platform]:02d}_{_name(hook, str(item.get('id') or 'post'))}"
        folder = ready / platform
        folder.mkdir(parents=True, exist_ok=True)
        if source:
            shutil.copy2(source, folder / f"{stem}.mp4")
            videos += 1
            text = f"TITLE\n{hook}\n\nCAPTION\n{caption}\n"
        else:
            posts += 1
            text = f"{caption or hook}\n"
        (folder / f"{stem}.txt").write_text(text, encoding="utf-8")
        plan.append(f"{item.get('scheduled_date') or 'any day'}   {platform}/{stem}")

    for name in ("blog.md", "newsletter.md"):
        if (output / name).is_file():
            (ready / "articles").mkdir(exist_ok=True)
            shutil.copy2(output / name, ready / "articles" / name)
    if plan:
        (ready / "POSTING_PLAN.txt").write_text("\n".join(plan) + "\n", encoding="utf-8")
    return videos, posts
