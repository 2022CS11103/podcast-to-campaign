"""Two jobs, both on this computer. Close the server first (Ctrl+C).

    python ready.py          remake the current clips with captions, then
                             collect everything to post in output/ready_to_post
    python ready.py check    say in a few seconds why captions are missing
    python ready.py empty    empty the output folder for a fresh start
"""

import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "output"


def server_running():
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", 8000)) == 0


def size_of(path):
    if path.is_symlink() or path.is_file():
        return path.lstat().st_size
    return sum(f.lstat().st_size for f in path.rglob("*") if f.is_file())


def empty():
    if OUTPUT.is_symlink() or OUTPUT.resolve() != OUTPUT:
        sys.exit("The output folder is a link to another place, so it was left alone.")
    rows = sorted(OUTPUT.iterdir()) if OUTPUT.is_dir() else []
    if not rows:
        print("The output folder is already empty.")
        return
    total = sum(size_of(p) for p in rows)
    print(f"This will permanently delete everything in:\n  {OUTPUT}\n")
    for path in rows:
        print(f"  {path.name}{'/' if path.is_dir() else ''}")
    print(f"\n{len(rows)} items, {total / 1e6:,.0f} MB. Your input videos, .env and brand settings stay.")
    if input("Type YES to delete: ").strip() != "YES":
        print("Nothing was deleted.")
        return
    locked = []
    for path in rows:
        try:
            shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
        except OSError:
            locked.append(path.name)
    if locked:
        print("\nStill open in another program: " + ", ".join(locked) + "\nClose it and run this again.")
    else:
        print("\nDone. The output folder is empty. Start the server and make a new campaign.")


def right_python():
    """Run again with the Python that has the app's libraries, if this one doesn't."""
    try:
        import cv2, dotenv, numpy, PIL  # noqa: E401,F401
        return
    except ImportError:
        pass
    if not os.environ.get("READY_RETRY"):
        for base in (ROOT, ROOT.parent):
            for name in (".venv", "venv", "env"):
                for inner in ("Scripts/python.exe", "bin/python"):
                    python = base / name / inner
                    if python.is_file():
                        env = {**os.environ, "READY_RETRY": "1"}
                        sys.exit(subprocess.run([str(python), str(Path(__file__).resolve()), *sys.argv[1:]], env=env).returncode)
    sys.exit("This Python is missing the app's libraries. Run this once, then try again:\n"
             f'  "{sys.executable}" -m pip install -r requirements.txt')


def prepare():
    right_python()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))


def check():
    """Every link between the speech and the text on screen. Changes nothing."""
    prepare()
    from scripts.video.captions import caption_moment, captions_drawn
    from scripts.video.cuts import words_in
    from scripts.video.edit_executor import load_json
    from utils.brand_settings import load_brand

    print("\n--- CAPTION CHECK ---")
    print("setting now      :", "ON" if load_brand().get("on_screen_captions_enabled", True) else "OFF")
    print("ffmpeg           :", (subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout or "?").splitlines()[0][:70])
    segments = (load_json(OUTPUT / "transcript.json") or {}).get("segments") or []
    rows = (load_json(OUTPUT / "edit_execution.json") or {}).get("clips") or []
    print("transcript lines :", len(segments), "| clips:", len(rows))
    for row in rows:
        recipe, i = row.get("recipe") or {}, row.get("index")
        ass, srt = (OUTPUT / "subtitles" / f"short_{i}.{kind}" for kind in ("ass", "srt"))
        text = ass.read_text(encoding="utf-8") if ass.is_file() else ""
        lines = sum(1 for line in text.splitlines() if line.startswith("Dialogue") and ",Cap," in line)
        words = len(words_in(segments, float(recipe.get("start") or 0), float(recipe.get("end") or 0)))
        painted = "no caption lines"
        if lines and srt.is_file():
            painted = "yes" if captions_drawn(ass, caption_moment(srt.read_text(encoding="utf-8"))) else "NO"
        print(f"short_{i}: captions={'ON' if recipe.get('captions') else 'OFF'} style={recipe.get('caption_style')} "
              f"words={words} cues={row.get('cues')} lines={lines} painted={painted} "
              f"fallback={bool(row.get('fallback'))} ok={row.get('ok')}")
    print("--- END ---")


def remake():
    prepare()
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg was not found. Install it and open a new PowerShell window.")
    filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    if " ass " not in filters:
        sys.exit("This ffmpeg cannot write captions (it has no 'ass' filter). Install the full build of ffmpeg.")

    from scripts.video import edit_executor as editor
    from scripts.video.brand_end_screen import apply_brand_end_screens
    from scripts.video.recipe import load_edits
    from utils.brand_settings import load_brand, merge_and_save
    from utils.ready_folder import READY, build

    old = editor.load_json(OUTPUT / "edit_execution.json") or {}
    if not (editor.load_json(OUTPUT / "clips.json") or {}).get("clips"):
        sys.exit("There is no campaign in the output folder. Start the server and make one.")
    source = Path(old.get("source") or ROOT / "input" / "video.mp4")
    if not source.is_file():
        sys.exit(f"The original video is gone ({source}). Make a new campaign.")
    if old.get("source_signature") and editor.source_signature(source) != old["source_signature"]:
        sys.exit("A different video was loaded after these clips were made. Make a new campaign.")

    on = load_brand().get("on_screen_captions_enabled", True)
    print(f"Captions setting in the app: {'ON' if on else 'OFF  <- videos made with this setting have no captions'}")
    if not on:
        merge_and_save({"on_screen_captions_enabled": True})
        print("Turned ON for the next campaigns too.")
    from scripts.ai.caption_words import check_clips
    clips = editor.load_json(OUTPUT / "clips.json")["clips"]
    right = check_clips(source, clips)
    print(f"Caption words checked: {right} of {len(clips)} clips")
    print("Remaking the clips with captions. This takes about a minute per clip.\n", flush=True)
    rows = editor.run_edits(source, saved=load_edits(), captions=True)

    # Put the new cuts where the app and the platform folders look for them.
    bank_file = OUTPUT / "content_bank.json"
    bank = editor.load_json(bank_file) or {}
    made = {row["index"]: row for row in rows if row.get("ok")}
    for item in bank.get("items") or []:
        row = made.get(item.get("clip_index"))
        if row and item.get("platform_video_file"):
            target = Path(item["platform_video_file"])
            target = target if target.is_absolute() else ROOT / target
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(row["file"], target)
            item["duration_seconds"] = row["seconds"]
    if bank:
        bank_file.write_text(json.dumps(bank, indent=2, ensure_ascii=False), encoding="utf-8")
    apply_brand_end_screens()

    videos, posts = build()
    print("\n" + "-" * 60)
    for row in rows:
        words = (f"captions on screen: {row['cues']} groups" if row.get("captions_drawn") else "NO CAPTIONS, run: python ready.py check") \
            if row.get("ok") else f"FAILED: {row.get('error', '')[-200:]}"
        print(f"  short_{row['index']}.mp4   {words}")
    print(f"\nReady to post: {videos} videos, {posts} text posts\n  {READY}")
    if sys.platform == "win32":
        os.startfile(READY)


if __name__ == "__main__":
    job = sys.argv[1].lower() if len(sys.argv) > 1 else "remake"
    if job not in ("remake", "empty", "check"):
        sys.exit(__doc__)
    if job == "check":
        check()
        sys.exit()
    if server_running():
        sys.exit("The server is still running. Press Ctrl+C in its window, then run this again.")
    empty() if job == "empty" else remake()
