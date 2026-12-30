"""Vertical stock footage from Pexels, only when PEXELS_API_KEY is set in .env."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CACHE = PROJECT_ROOT / "data" / "broll"
SEARCH_URL = "https://api.pexels.com/v1/videos/search"
MAX_BYTES = 60_000_000


def api_key():
    key = (os.environ.get("PEXELS_API_KEY") or "").strip()
    if not key:
        try:
            from dotenv import dotenv_values
            key = (dotenv_values(PROJECT_ROOT / ".env").get("PEXELS_API_KEY") or "").strip()
        except ImportError:
            pass
    return key


def _pick(videos, seconds):
    """The first long-enough portrait result, at the size nearest 1080x1920."""
    for video in videos or []:
        files = [
            f for f in video.get("video_files") or []
            if f.get("file_type") == "video/mp4" and (f.get("height") or 0) > (f.get("width") or 0)
            and (f.get("height") or 0) >= 960 and str(f.get("link") or "").startswith("https://")
        ]
        if files and float(video.get("duration") or 0) >= seconds:
            return video, min(files, key=lambda f: abs(f["height"] - 1920))
    return None, None


def fetch(query, seconds=3.0):
    """{"path", "by", "url"} for a clip matching the query, or None. Never raises."""
    key = api_key()
    if not key or not query:
        return None
    name = "-".join(query.lower().split())
    path, note = CACHE / f"{name}.mp4", CACHE / f"{name}.json"
    try:
        if path.is_file() and note.is_file():
            return {**json.loads(note.read_text(encoding="utf-8")), "path": str(path)}
        found = requests.get(
            SEARCH_URL, headers={"Authorization": key}, timeout=12,
            params={"query": query, "orientation": "portrait", "per_page": 8},
        )
        found.raise_for_status()
        video, file = _pick(found.json().get("videos"), seconds)
        if not video:
            return None
        CACHE.mkdir(parents=True, exist_ok=True)
        # Two clips can want the same query at once, so each writes its own part file.
        part = path.with_suffix(f".{os.getpid()}-{id(video)}.part")
        try:
            size = 0
            with requests.get(file["link"], stream=True, timeout=20) as reply, open(part, "wb") as out:
                reply.raise_for_status()
                for block in reply.iter_content(1 << 18):
                    size += len(block)
                    if size > MAX_BYTES:
                        raise ValueError("stock clip is too large")
                    out.write(block)
            user = video.get("user") or {}
            credit = {"by": user.get("name") or "Pexels", "url": video.get("url") or "https://www.pexels.com"}
            note.write_text(json.dumps(credit, ensure_ascii=False), encoding="utf-8")
            shutil.move(str(part), str(path))
        finally:
            part.unlink(missing_ok=True)
        return {**credit, "path": str(path)}
    except (requests.RequestException, OSError, ValueError, KeyError) as exc:
        # The message can hold the request, so name the kind of error only.
        print(f"    B-roll '{query}' skipped ({type(exc).__name__})", flush=True)
        return None
