"""Find an ffmpeg that can do everything the app needs.

Some builds leave out the captions filter: `brew install ffmpeg` on a Mac is one.
Every script calls plain `ffmpeg`, so the right one is put first on PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
NEEDED = {"ass", "overlay", "loudnorm", "acompressor", "alimiter", "amix"}
FULL_BUILDS = ("/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin")
_chosen: str | None = None


def missing_parts(binary) -> set[str]:
    """What this ffmpeg cannot do. {"ffmpeg"} when it does not run at all."""
    def listing(flag):
        return subprocess.run(
            [str(binary), "-hide_banner", flag], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        ).stdout

    try:
        filters = {row.split()[1] for row in listing("-filters").splitlines() if "->" in row and len(row.split()) > 2}
        if not filters:
            return {"ffmpeg"}
        gone = NEEDED - filters
        return gone if "libx264" in listing("-encoders") else gone | {"libx264"}
    except (OSError, subprocess.SubprocessError):
        return {"ffmpeg"}


def _packaged():
    """The build that comes with `pip install -r requirements.txt`, under the name ffmpeg."""
    try:
        import imageio_ffmpeg

        real = Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve()
    except Exception:
        return None
    link = PROJECT_ROOT / ".tools" / "ffmpeg" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    try:
        if link.exists() and link.stat().st_size == real.stat().st_size:
            return link
        link.parent.mkdir(parents=True, exist_ok=True)
        link.unlink(missing_ok=True)
        if os.name == "nt":
            shutil.copy2(real, link)
        else:
            link.symlink_to(real)
        return link
    except OSError:
        return None


def _candidates():
    yield shutil.which("ffmpeg")
    for folder in FULL_BUILDS:
        yield shutil.which("ffmpeg", path=folder)
    yield _packaged()


def use_full_ffmpeg() -> str:
    """Put a complete ffmpeg first on PATH. Returns what is wrong, or "" when all is well."""
    global _chosen
    if _chosen and shutil.which("ffmpeg") == _chosen:
        return ""
    first_gap = None
    for binary in _candidates():
        if not binary:
            continue
        gap = missing_parts(binary)
        if gap:
            first_gap = first_gap or gap
            continue
        if shutil.which("ffmpeg") != str(binary):
            os.environ["PATH"] = str(Path(binary).parent) + os.pathsep + os.environ.get("PATH", "")
            print(f"Using the ffmpeg at {binary}", flush=True)
        if not shutil.which("ffprobe"):
            return f"ffprobe was not found. {install_hint()}"
        _chosen = shutil.which("ffmpeg")
        return ""
    if first_gap is None or first_gap == {"ffmpeg"}:
        return f"FFmpeg was not found. {install_hint()}"
    return f"This FFmpeg cannot make the videos (missing: {', '.join(sorted(first_gap))}). {install_hint()}"


def install_hint() -> str:
    how = {"darwin": "brew install ffmpeg", "win32": "winget install Gyan.FFmpeg"}.get(
        sys.platform, "sudo apt install ffmpeg")
    return f"Run: {how}, then: pip install -r requirements.txt, and start the server again."
