"""Decide how each camera shot fills a 9:16 frame.

  follow  one speaker (or two close together): crop in and track them
  split   two speakers too far apart for one crop: stack them
  fit     nobody found (slides, wide stage): whole frame over a blurred copy
  fill    source is already vertical

Faces come from YuNet, a 230 KB model shipped in assets/models that runs inside
OpenCV. The Haar cascade used before missed most three-quarter faces, and it no
longer exists in OpenCV 5.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
import subprocess
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CACHE_DIR = PROJECT_ROOT / "output" / "tracking"
MODEL = PROJECT_ROOT / "assets" / "models" / "face_detection_yunet_2023mar.onnx"

LAYOUTS = ("auto", "follow", "split", "fit")
OUT_W, OUT_H = 1080, 1920
SAMPLE_FPS = 3
SAMPLE_WIDTH = 640
FACE_CONFIDENCE = 0.7


def probe(video: Path) -> dict:
    """Display size, fps, duration and whether there is sound."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "stream=codec_type,width,height,avg_frame_rate:stream_side_data=rotation:format=duration",
            "-of", "json", str(video),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        data = json.loads(result.stdout or "{}")
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    w, h = int(v.get("width") or 1920), int(v.get("height") or 1080)
    rotation = next((abs(int(d["rotation"])) for d in v.get("side_data_list") or [] if "rotation" in d), 0)
    if rotation in (90, 270):  # phone footage is stored sideways
        w, h = h, w
    try:
        num, den = (v.get("avg_frame_rate") or "30/1").split("/")
        fps = float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    return {
        "width": w,
        "height": h,
        "fps": fps if fps > 0 else 30.0,
        "duration": float((data.get("format") or {}).get("duration") or 0),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def _scene_cuts(video, t0, t1):
    """Camera changes in the source, so a crop never slides across a cut."""
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}",
            "-i", str(video), "-an", "-vf", "scale=320:-2,scdet=threshold=9", "-f", "null", "-",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return [round(t0 + float(m), 3) for m in re.findall(r"lavfi\.scd\.time: ?([0-9.]+)", result.stderr or "")]


def _faces(video, t0, t1, info):
    """[{t, boxes: [[cx, cy, w, h]]}] with every value a fraction of the frame."""
    if not MODEL.exists():
        print("    face model missing - using the full frame")
        return []
    w = SAMPLE_WIDTH
    h = max(2, int(round(info["height"] * w / info["width"] / 2)) * 2)
    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}",
            "-i", str(video), "-an", "-vf", f"fps={SAMPLE_FPS},scale={w}:{h}",
            "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
        ],
        capture_output=True,
    )
    frames = np.frombuffer(proc.stdout or b"", dtype=np.uint8)
    size = w * h * 3
    try:
        detector = cv2.FaceDetectorYN.create(str(MODEL), "", (w, h), FACE_CONFIDENCE, 0.3, 50)
    except cv2.error as exc:
        print(f"    face model could not load ({exc}) - using the full frame")
        return []
    rows = []
    for i in range(len(frames) // size):
        frame = frames[i * size:(i + 1) * size].reshape((h, w, 3))
        _, found = detector.detect(frame)
        boxes = []
        for face in found if found is not None else []:
            x, y, fw, fh = (float(v) for v in face[:4])
            boxes.append([
                round((x + fw / 2) / w, 4), round((y + fh / 2) / h, 4),
                round(fw / w, 4), round(fh / h, 4),
            ])
        if boxes:  # ignore audience members and posters behind the speakers
            tallest = max(b[3] for b in boxes)
            boxes = [b for b in boxes if b[3] >= tallest * 0.45]
        rows.append({"t": round(t0 + (i + 0.5) / SAMPLE_FPS, 3), "boxes": boxes})
    return rows


def analyze(video: Path, t0: float, t1: float, info: dict = None) -> dict:
    """Camera cuts and faces for a source window. Cached, so re-edits are quick."""
    video = Path(video)
    info = info or probe(video)
    stat = video.stat()
    key = hashlib.sha1(
        f"{video.resolve()}|{stat.st_size}|{int(stat.st_mtime)}|{t0:.1f}|{t1:.1f}|v2".encode()
    ).hexdigest()[:16]
    cache = CACHE_DIR / f"{key}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    data = {"cuts": _scene_cuts(video, t0, t1), "faces": _faces(video, t0, t1, info)}
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass
    return data


def _people(samples):
    """Group face boxes into people by where they sit in the frame."""
    groups = []
    for row in samples:
        for box in row["boxes"]:
            home = min(groups, key=lambda g: abs(g["x"] - box[0]), default=None)
            if home is None or abs(home["x"] - box[0]) > max(0.12, box[2]):
                home = {"x": box[0], "seen": []}
                groups.append(home)
            home["seen"].append((row["t"], box))
            home["x"] = statistics.median(b[0] for _, b in home["seen"])
    total = max(1, len(samples))
    people = []
    for group in groups:
        times = {t for t, _ in group["seen"]}
        people.append({
            "x": group["x"],
            "y": statistics.median(b[1] for _, b in group["seen"]),
            "h": statistics.median(b[3] for _, b in group["seen"]),
            "presence": len(times) / total,
            "seen": group["seen"],
        })
    return sorted(people, key=lambda p: p["presence"] * p["h"], reverse=True)


def _smooth_path(seen, dead_zone):
    """Hold the camera still until the speaker really moves, then glide."""
    rows = sorted(seen)
    xs = [b[0] for _, b in rows]
    steady = [statistics.median(xs[max(0, i - 2):i + 3]) for i in range(len(xs))]
    path = [(rows[0][0], steady[0])]
    held = steady[0]
    for (t, _), x in zip(rows[1:], steady[1:]):
        if abs(x - held) > dead_zone:
            if t - path[-1][0] > 0.8:
                path.append((round(t - 0.6, 3), held))
            path.append((t, x))
            held = x
    return [(round(t, 3), round(x, 4)) for t, x in path]


def shot_layout(samples, info, want="auto"):
    """Layout for one uninterrupted camera shot."""
    if info["width"] / info["height"] <= 0.66:
        return {"layout": "fill"}
    if want == "fit":
        return {"layout": "fit"}
    crop_w = (info["height"] * 9 / 16) / info["width"]
    people = [p for p in _people(samples) if p["presence"] >= 0.35]
    if not people:
        # Asked to follow, but no face: a centred crop is still what they chose.
        if want == "follow":
            return {"layout": "follow", "path": [(0, 0.5)], "y": 0.4, "face_h": 0.3}
        return {"layout": "fit"}

    lead = people[0]
    other = next((p for p in people[1:] if p["presence"] >= 0.5), None)
    apart = abs(other["x"] - lead["x"]) if other else 0.0
    if other and want != "follow" and (apart > crop_w * 0.72 or want == "split"):
        return {
            "layout": "split",
            "people": [
                {"x": round(p["x"], 4), "y": round(p["y"], 4), "h": round(p["h"], 4)}
                for p in sorted((lead, other), key=lambda p: p["x"])
            ],
        }
    if other and apart <= crop_w * 0.72:
        return {
            "layout": "follow", "path": [(0, round((lead["x"] + other["x"]) / 2, 4))],
            "y": round(lead["y"], 4), "face_h": 0.3,  # both must stay in: no base zoom
        }
    return {
        "layout": "follow",
        "path": _smooth_path(lead["seen"], crop_w * 0.14),
        "y": round(lead["y"], 4),
        "face_h": round(lead["h"], 4),
    }


def plan_shots(analysis, t0, t1, info, want="auto"):
    """[{start, end, layout, ...}] covering the window with no gaps."""
    edges = [t0] + [c for c in analysis.get("cuts") or [] if t0 + 0.3 < c < t1 - 0.3] + [t1]
    shots = []
    for a, b in zip(edges, edges[1:]):
        if b - a < 0.04:
            continue
        samples = [r for r in analysis.get("faces") or [] if a <= r["t"] < b]
        shots.append({"start": a, "end": b, **shot_layout(samples, info, want)})
    return shots


def _lerp_expr(points, scale, offset, lo, hi):
    """ffmpeg expression that walks x through keyframes, clamped to the frame."""
    def px(x):
        return min(hi, max(lo, x * scale - offset))

    if len(points) == 1:
        return f"{px(points[0][1]):.1f}"
    expr = f"{px(points[-1][1]):.1f}"
    for (ta, xa), (tb, xb) in reversed(list(zip(points, points[1:]))):
        a, b = px(xa), px(xb)
        expr = f"if(lt(t,{tb:.3f}),{a:.1f}+({b - a:.1f})*max(0,t-{ta:.3f})/{max(0.05, tb - ta):.3f},{expr})"
    return expr


def _even(value):
    return max(2, int(value) // 2 * 2)


def settle_filter(offset, fps, zoom, seconds):
    """Ease from `zoom` to 1.0 over `seconds`. `offset` is the clip time this piece starts at.

    perspective moves by fractions of a pixel, so the slow end does not shiver
    the way a frame-by-frame rescale does.
    """
    p = f"min(1,({offset:.4f}+on/{fps:.5f})/{seconds})"
    # Half the share of the frame that is cropped away, per side.
    m = f"(0.5-0.5/(1+{zoom - 1:.3f}*pow(1-{p},3)))"
    left, right, top, bottom = f"W*{m}", f"W*(1-{m})", f"H*{m}", f"H*(1-{m})"
    points = [left, top, right, top, left, bottom, right, bottom]
    names = ["x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3"]
    args = ":".join(f"{n}='{v}'" for n, v in zip(names, points))
    return f"perspective={args}:interpolation=cubic:sense=source:eval=frame"


def video_filter(shot, info, piece_start, piece_end, zoom=1.0):
    """The ffmpeg graph from [0:v] to an unlabelled 1080x1920 output."""
    w, h = info["width"], info["height"]
    layout = shot["layout"]

    if layout == "split":
        gap = abs(shot["people"][0]["x"] - shot["people"][1]["x"]) * w
        parts = ["[0:v]setpts=PTS-STARTPTS,split=2[a][b]"]
        for label, person in zip("ab", shot["people"]):
            ch = min(h, max(h * 0.4, person["h"] * h * 3.4))
            cw = min(w, ch * OUT_W / (OUT_H / 2), max(gap * 1.05, h * 0.4))
            ch = min(h, cw * (OUT_H / 2) / OUT_W)
            cw, ch = cw / max(1.0, zoom), ch / max(1.0, zoom)
            x = min(w - cw, max(0, person["x"] * w - cw / 2))
            y = min(h - ch, max(0, person["y"] * h - ch * 0.42))
            parts.append(
                f"[{label}]crop={_even(cw)}:{_even(ch)}:{x:.0f}:{y:.0f},"
                f"scale={OUT_W}:{OUT_H // 2}:flags=lanczos,setsar=1[{label}1]"
            )
        return ";".join(parts) + ";[a1][b1]vstack=inputs=2"

    if layout == "fit":
        return (
            "[0:v]setpts=PTS-STARTPTS,split=2[bg][fg];"
            f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=14,"
            f"eq=brightness=-0.10,scale={OUT_W}:{OUT_H}[blur];"
            f"[fg]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease:flags=lanczos[fit];"
            "[blur][fit]overlay=(W-w)/2:(H-h)/2"
        )

    if layout == "fill":
        return (
            f"[0:v]setpts=PTS-STARTPTS,scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={OUT_W}:{OUT_H}"
        )

    # follow: tighten on small faces, but not past the source's real detail
    base = min(1.45, max(1.0, 0.24 / max(shot.get("face_h") or 0.3, 0.05)))
    base = min(base, max(1.0, h / 620.0))
    total = base * max(1.0, zoom)
    ch = h / total
    cw = min(w, ch * OUT_W / OUT_H)
    y = min(h - ch, max(0.0, shot["y"] * h - ch * 0.38))
    path = [(max(0.0, t - piece_start), x) for t, x in shot["path"] if t < piece_end]
    path = path or [(0.0, shot["path"][0][1])]
    # Keyframes before this piece collapse to "wherever the camera already was".
    while len(path) > 1 and path[1][0] <= 0:
        path.pop(0)
    x_expr = _lerp_expr(path, w, cw / 2, 0.0, max(0.0, w - cw))
    return (
        f"[0:v]setpts=PTS-STARTPTS,crop={_even(cw)}:{_even(ch)}:x='{x_expr}':y={y:.0f},"
        f"scale={OUT_W}:{OUT_H}:flags=lanczos"
    )
