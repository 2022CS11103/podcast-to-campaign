"""A chalkboard that is written and drawn while the speaker explains.

Every line is a list of points, so an icon can be drawn stroke by stroke and a
word can be uncovered left to right, in step with the voice.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT = Path(__file__).resolve().parent.parent.parent / "assets" / "fonts" / "CaveatBrush-Regular.ttf"
WHITE, YELLOW, BLUE = (240, 240, 236), (250, 196, 60), (120, 200, 232)
W, H = 1080, 1920
FACE = {"size": 300, "y": 130}   # the speaker stays on screen in a circle
LEFT, RIGHT = 120, 918           # inside the app's own buttons
TOP, BOTTOM = 500, 1165          # captions keep their usual place below this


def _arc(cx, cy, r, a=0, b=360, ry=None):
    steps = max(8, int(abs(b - a) / 12))
    return [(cx + r * math.cos(math.radians(a + (b - a) * i / steps)),
             cy + (ry or r) * math.sin(math.radians(a + (b - a) * i / steps))) for i in range(steps + 1)]


def _box(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def _gear(cx, cy, r):
    points = []
    for i in range(8):
        for turn, reach in ((-14, 1), (-9, 1.32), (9, 1.32), (14, 1)):
            a = math.radians(i * 45 + turn)
            points.append((cx + r * reach * math.cos(a), cy + r * reach * math.sin(a)))
    return points + points[:1]


def _network():
    cols = [[(14, 25), (14, 50), (14, 75)], [(50, 12), (50, 37), (50, 63), (50, 88)], [(86, 36), (86, 64)]]
    lines = [("w", [a, b]) for left, right in zip(cols, cols[1:]) for a in left for b in right]
    return lines + [("b", _arc(x, y, 6)) for col in cols for x, y in col]


# Strokes on a 100 x 100 grid: w white, y yellow, b blue.
ICONS = {
    "mind": [("w", [(34, 95), (33, 78), (20, 66), (14, 46), (20, 24), (38, 10), (60, 9), (77, 22), (82, 40),
                    (90, 56), (82, 60), (82, 74), (68, 78), (66, 95)]),
             ("y", _gear(42, 44, 12)), ("y", _arc(42, 44, 4)), ("b", _gear(63, 32, 7))],
    "network": _network(),
    "picture": [("w", _box(10, 20, 88, 88)), ("y", _arc(30, 38, 7)), ("w", [(16, 80), (38, 54), (50, 68), (68, 44), (84, 80)])],
    "idea": [("w", _arc(50, 40, 26, 125, 415)), ("w", [(35, 61), (38, 74), (62, 74), (65, 61)]), ("w", [(41, 83), (59, 83)]),
             ("y", [(42, 60), (45, 42), (50, 50), (55, 42), (58, 60)]), ("y", [(50, 2), (50, 8)]),
             ("y", [(14, 40), (20, 40)]), ("y", [(80, 40), (86, 40)])],
    "money": [("w", _arc(50, 50, 38)), ("y", [(34, 30), (66, 30)]), ("y", [(34, 42), (66, 42)]),
              ("y", [(38, 30), (52, 31), (56, 40), (50, 51), (36, 54), (60, 76)])],
    "growth": [("w", [(12, 10), (12, 88), (92, 88)]), ("y", [(20, 74), (40, 54), (54, 64), (86, 22)]),
               ("y", [(68, 22), (86, 22), (85, 40)])],
    "fall": [("w", [(12, 10), (12, 88), (92, 88)]), ("y", [(20, 22), (42, 44), (54, 36), (84, 74)]),
             ("y", [(84, 56), (84, 74), (66, 74)])],
    "time": [("w", _arc(50, 50, 38)), ("y", [(50, 26), (50, 50), (66, 60)])],
    "person": [("w", _arc(50, 28, 16)), ("w", _arc(50, 92, 32, 180, 360, 38))],
    "people": [("w", _arc(34, 32, 13)), ("w", _arc(34, 88, 24, 180, 360, 34)), ("b", _arc(68, 36, 11)),
               ("b", _arc(70, 88, 20, 215, 360, 32))],
    "phone": [("w", _box(30, 8, 70, 92)), ("y", _arc(50, 82, 4)), ("w", [(30, 72), (70, 72)]), ("w", [(30, 20), (70, 20)])],
    "laptop": [("w", _box(20, 20, 80, 66)), ("w", [(20, 66), (8, 82), (92, 82), (80, 66)]), ("y", [(38, 36), (30, 44), (38, 52)]),
               ("y", [(62, 36), (70, 44), (62, 52)])],
    "launch": [("w", [(50, 6), (66, 28), (66, 62), (34, 62), (34, 28), (50, 6)]), ("b", _arc(50, 34, 7)),
               ("w", [(34, 46), (20, 66), (34, 62)]), ("w", [(66, 46), (80, 66), (66, 62)]),
               ("y", [(40, 66), (44, 84), (50, 74), (56, 90), (60, 66)])],
    "heart": [("w", [(50, 86), (16, 52), (12, 34), (22, 19), (38, 19), (50, 33), (62, 19), (78, 19), (88, 34), (84, 52), (50, 86)])],
    "star": [("y", [(50, 8), (62, 38), (94, 40), (69, 60), (78, 92), (50, 74), (22, 92), (31, 60), (6, 40), (38, 38), (50, 8)])],
    "goal": [("w", _arc(48, 54, 36)), ("b", _arc(48, 54, 20)), ("y", _arc(48, 54, 5)), ("y", [(48, 54), (88, 14)]),
             ("y", [(76, 12), (78, 24), (90, 26)])],
    "book": [("w", [(50, 24), (32, 16), (10, 18), (10, 78), (32, 76), (50, 86), (68, 76), (90, 78), (90, 18), (68, 16), (50, 24), (50, 86)]),
             ("b", [(20, 34), (40, 38)]), ("b", [(20, 48), (40, 52)]), ("b", [(60, 38), (80, 34)]), ("b", [(60, 52), (80, 48)])],
    "home": [("w", [(8, 50), (50, 12), (92, 50)]), ("w", [(20, 42), (20, 90), (80, 90), (80, 42)]), ("y", [(42, 90), (42, 62), (58, 62), (58, 90)])],
    "company": [("w", _box(24, 10, 76, 90)), *[("b", _box(x, y, x + 9, y + 9)) for y in (22, 40, 58) for x in (35, 56)],
                ("y", [(43, 90), (43, 76), (57, 76), (57, 90)])],
    "world": [("w", _arc(50, 50, 38)), ("b", _arc(50, 50, 16, ry=38)), ("b", [(12, 50), (88, 50)]),
              ("b", [(18, 30), (82, 30)]), ("b", [(18, 70), (82, 70)])],
    "lock": [("w", _box(20, 44, 80, 90)), ("w", _arc(50, 44, 20, 180, 360, 32)), ("y", _arc(50, 62, 6)), ("y", [(50, 68), (50, 78)])],
    "warning": [("y", [(50, 10), (92, 86), (8, 86), (50, 10)]), ("w", [(50, 36), (50, 62)]), ("w", _arc(50, 74, 2))],
    "yes": [("w", _arc(50, 50, 38)), ("y", [(30, 52), (45, 67), (72, 34)])],
    "no": [("w", _arc(50, 50, 38)), ("y", [(35, 35), (65, 65)]), ("y", [(65, 35), (35, 65)])],
    "question": [("y", [(32, 32), (36, 18), (52, 12), (68, 22), (68, 38), (52, 50), (50, 66)]), ("y", _arc(50, 82, 3))],
    "win": [("y", [(28, 12), (72, 12), (68, 48), (50, 60), (32, 48), (28, 12)]), ("w", [(28, 20), (10, 22), (16, 42), (32, 44)]),
            ("w", [(72, 20), (90, 22), (84, 42), (68, 44)]), ("w", [(50, 60), (50, 78)]), ("w", _box(32, 78, 68, 90))],
    "talk": [("w", [(10, 16), (90, 16), (90, 66), (48, 66), (28, 86), (30, 66), (10, 66), (10, 16)]),
             ("y", [(26, 34), (74, 34)]), ("y", [(26, 48), (58, 48)])],
    "settings": [("w", _gear(50, 50, 28)), ("y", _arc(50, 50, 11))],
}


def _dense(points, scale, ox, oy, rng):
    """Even 4 px steps with a slow wobble, so a line looks drawn by hand."""
    points = np.array(points, float) * scale + (ox, oy)
    legs = np.hypot(*np.diff(points, axis=0).T)
    along = np.concatenate([[0], np.cumsum(legs)])
    n = max(2, int(along[-1] / 4))
    at = np.linspace(0, along[-1], n)
    line = np.stack([np.interp(at, along, points[:, k]) for k in (0, 1)], axis=1)
    knots = max(2, n // 9)
    wobble = rng.normal(0, 1.1, (knots, 2))
    return line + np.stack([np.interp(np.arange(n), np.linspace(0, n, knots), wobble[:, k]) for k in (0, 1)], axis=1)


def _font(text, size, width):
    while size > 34:
        font = ImageFont.truetype(str(FONT), size)
        if font.getlength(text) <= width:
            return font
        size -= 3
    return ImageFont.truetype(str(FONT), size)


def _writing(text, x, y, size, width):
    """(mask, x, y) of a line of handwriting."""
    font = _font(text, size, width)
    w = int(min(font.getlength(text) + 12, W - x))
    mask = Image.new("L", (w, int(size * 1.35)), 0)
    ImageDraw.Draw(mask).text((4, 0), text, font=font, fill=255)
    return np.asarray(mask), x, y


def _chalk(rng):
    """Grain: chalk skips over the board, it does not fill it."""
    grain = cv2.GaussianBlur(rng.random((H, W), np.float32), (0, 0), 1.1)
    grain = (grain - grain.min()) / (grain.max() - grain.min())
    return np.clip(0.80 + (grain - 0.42) * 2.0, 0.58, 1.0)


def _background(rng):
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    glow = np.exp(-(((x - 540) / 700) ** 2 + ((y - 820) / 900) ** 2))[..., None]
    board = np.array([14, 18, 38], np.float32) + glow * np.array([12, 16, 30], np.float32)
    dust = cv2.GaussianBlur(rng.standard_normal((H // 4, W // 4)).astype(np.float32), (0, 0), 5)
    board += cv2.resize(dust, (W, H))[..., None] * 16
    return np.clip(board + rng.normal(0, 1.6, (H, W, 1)), 0, 255).astype(np.float32)


def render_board(items, seconds, fps, dest, faces=1):
    """Write the board as a video. Each item has `t` (seconds in), head, text, icon."""
    rng = np.random.default_rng(3)
    grain, frame = _chalk(rng), _background(rng)
    space = min(280, (BOTTOM - TOP) // len(items))
    top = TOP + ((BOTTOM - TOP) - space * len(items)) // 2
    size = min(190, space - 40)
    jobs = []  # (start, length, kind, payload, colour)
    palette = {"w": WHITE, "y": YELLOW, "b": BLUE}
    dots = []
    for n, item in enumerate(items):
        y, t = top + n * space, item["t"]
        room = items[n + 1]["t"] - t if n + 1 < len(items) else seconds - t - 0.7
        pace = min(1.0, max(0.45, room / 1.7))
        dots.append((LEFT + 14, y + space // 2 - 10))
        if n:
            jobs.append((t - 0.12, 0.3, "line", _dense([dots[-2], dots[-1]], 1, 0, 0, rng), WHITE))
        jobs.append((t, 0.12, "dot", dots[-1], YELLOW))
        x = LEFT + 62
        strokes = [(c, _dense(p, size / 100, x, y + (space - 20 - size) // 2, rng)) for c, p in ICONS.get(item["icon"], [])]
        if strokes:
            total, clock = sum(len(p) for _, p in strokes), t + 0.05
            for colour, points in strokes:
                share = 0.75 * pace * len(points) / total
                jobs.append((clock, share, "thin" if item["icon"] == "network" else "line", points, palette[colour]))
                clock += share
            x += size + 34
        head, text = item["head"], item["text"]
        big, small = (94, 66) if text else (96, 0)
        block = (big + small) * 1.12
        hy = int(y + (space - 20 - block) / 2)
        if head:
            jobs.append((t + 0.1, 0.42 * pace, "text", _writing(head, x, hy, big, RIGHT - x), YELLOW))
        if text:
            jobs.append((t + 0.1 + 0.42 * pace, max(0.35, 0.035 * len(text)) * pace, "text",
                         _writing(text, x, int(hy + big * 1.08), small, RIGHT - x), WHITE if n % 2 == 0 else BLUE))
    for cx in face_centres(faces):
        jobs.append((0.1, 0.4, "line", _dense(_arc(cx, FACE["y"] + FACE["size"] / 2, FACE["size"] / 2 + 9, -90, 270), 1, 0, 0, rng), YELLOW))

    done = [0] * len(jobs)
    proc = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", f"{fps:.5f}", "-i", "pipe:0", "-c:v", "libx264", "-preset", "ultrafast",
         "-crf", "14", "-pix_fmt", "yuv420p", str(dest)],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    def paint(mask, x, y, colour):
        h, w = mask.shape
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(W, x + w), min(H, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        alpha = mask[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32) / 255 * grain[y0:y1, x0:x1]
        area = frame[y0:y1, x0:x1]
        # Lighten only: strokes that overlap must not dig holes in each other.
        np.maximum(area, area + (np.array(colour, np.float32) - area) * alpha[..., None], out=area)

    picture = frame.astype(np.uint8).tobytes()
    try:
        for f in range(int(math.ceil(seconds * fps)) + 2):
            now, changed = f / fps, False
            for k, (start, length, kind, data, colour) in enumerate(jobs):
                share = min(1.0, max(0.0, (now - start) / max(length, 0.01)))
                if share <= 0 or done[k] >= 1:
                    continue
                if kind in ("line", "thin"):
                    a, b = int(done[k] * (len(data) - 1)), int(share * (len(data) - 1))
                    if b > a:
                        part = data[a:b + 1]
                        lo = np.floor(part.min(axis=0)).astype(int) - 8
                        hi = np.ceil(part.max(axis=0)).astype(int) + 8
                        mask = np.zeros((hi[1] - lo[1], hi[0] - lo[0]), np.uint8)
                        cv2.polylines(mask, [np.round((part - lo) * 16).astype(np.int32)], False, 255, 7 if kind == "line" else 4, cv2.LINE_AA, 4)
                        paint(mask, lo[0], lo[1], colour)
                elif kind == "text":
                    mask, x, y = data
                    a, b = int(done[k] * mask.shape[1]), int(share * mask.shape[1])
                    if b > a:
                        paint(mask[:, a:b], x + a, y, colour)
                else:
                    mask = np.zeros((40, 40), np.uint8)
                    cv2.circle(mask, (20, 20), 14, 255, -1, cv2.LINE_AA)
                    paint(mask, data[0] - 20, data[1] - 20, colour)
                    share = 1.0
                done[k], changed = share, True
            if changed:
                picture = frame.astype(np.uint8).tobytes()
            proc.stdin.write(picture)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    problem = proc.stderr.read().decode("utf-8", "replace")
    if proc.wait() != 0:
        raise RuntimeError(problem.strip()[-600:] or "the sketch board could not be drawn")


def face_centres(faces):
    return {0: [], 1: [W // 2], 2: [W // 2 - 175, W // 2 + 175]}[faces]
