"""Choose where captions sit by looking at the finished picture.

Every shot is checked for faces and for text or clutter already in the video.
Captions stay on their usual line unless that would cover a face, and move as
rarely as possible: text that jumps around is harder to read than text that is
slightly off.
"""

from __future__ import annotations

import cv2

from scripts.video.reframe import FACE_CONFIDENCE, MODEL

W, H = 1080, 1920
LINE = 1378                 # the usual line: 28% up from the bottom
MOVE = 1.1                  # cost of changing place between two shots
# (align, y, top, bottom): two caption lines tall, one of them large. Nothing below 76%, where the apps put their own text.
LOW = [(2, y, y - 240, y) for y in (LINE, 1450, 1310, 1240, 1170)]
HIGH = [(2, 670, 430, 670)]  # above a face that fills the lower half
SEAM = [(5, 960, 850, 1070)]


def _places(layout):
    return SEAM + LOW[:2] if layout == "split" else LOW + HIGH


def look(path):
    """[(faces, edges)] for a few frames of one shot. Faces are x, y, w, h at full size."""
    video = cv2.VideoCapture(str(path))
    try:
        count = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
        detector = cv2.FaceDetectorYN.create(str(MODEL), "", (W // 3, H // 3), FACE_CONFIDENCE, 0.3, 20)
        out = []
        for at in sorted({count // 2} if count < 45 else {count // 6, count // 2, count * 5 // 6}):
            video.set(cv2.CAP_PROP_POS_FRAMES, at)
            ok, frame = video.read()
            if not ok:
                continue
            small = cv2.resize(frame, (W // 3, H // 3), interpolation=cv2.INTER_AREA)
            _, found = detector.detect(small)
            faces = [tuple(float(v) * 3 for v in row[:4]) for row in (found if found is not None else [])]
            out.append((faces, cv2.Canny(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 90, 200)))
        return out
    finally:
        video.release()


def cost(place, frames):
    """How bad it is to put captions here. 0 is a clear, usual spot."""
    align, y, top, bottom = place
    total = 0.0
    for faces, edges in frames:
        for fx, fy, fw, fh in faces:
            across = min(fx + fw, 918) - max(fx, 162)
            down = min(fy + fh, bottom) - max(fy, top)
            if across > fw * 0.2 and down > 0:
                total += 1.5 + 9 * min(1.0, down / (fh * 0.5))
        if edges is not None:
            band = edges[top // 3:bottom // 3, 162 // 3:918 // 3]
            # Subtitles or a name strip in the source are dense lines of edges.
            total += min(2.0, max(0.0, float(band.mean()) / 255 - 0.13) * 20)
    total /= max(1, len(frames))
    return total + (0 if align == 5 else abs(y - LINE) / 500)


def choose(layouts, seen):
    """One (align, y) per shot: the cheapest path when moving has a price too."""
    paths = []
    for layout, frames in zip(layouts, seen):
        row = []
        for place in _places(layout):
            here = cost(place, frames)
            if not paths:
                row.append((here, place, None))
                continue
            back = min(range(len(paths[-1])), key=lambda k: paths[-1][k][0] + MOVE * (paths[-1][k][1][:2] != place[:2]))
            before = paths[-1][back]
            row.append((before[0] + MOVE * (before[1][:2] != place[:2]) + here, place, back))
        paths.append(row)
    if not paths:
        return []
    k = min(range(len(paths[-1])), key=lambda i: paths[-1][i][0])
    out = []
    for row in reversed(paths):
        out.append(row[k][1][:2])
        k = row[k][2]
    return out[::-1]


def place_captions(pieces, paths):
    """(align, y) per piece, or None to use the usual places."""
    try:
        return choose([p["shot"]["layout"] for p in pieces], [look(path) for path in paths])
    except (cv2.error, OSError, ValueError) as exc:
        print(f"    caption placement skipped ({type(exc).__name__})", flush=True)
        return None
