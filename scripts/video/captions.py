"""Word-by-word captions: the spoken word lights up as it is said."""

from __future__ import annotations

import re
from pathlib import Path

from scripts.video.cuts import remap_span
from utils.show_detect import caption_words

FONT_DIR = Path(__file__).resolve().parent.parent.parent / "assets" / "fonts"
DEFAULT_ACCENT = "#FFD60A"

# Sizes are for a 1080x1920 canvas.
STYLES = {
    "bold": {"font": "Poppins ExtraBold", "size": 104, "words": 3, "chars": 16, "upper": True, "outline": 8},
    "clean": {"font": "Poppins SemiBold", "size": 70, "words": 6, "chars": 30, "upper": False, "outline": 4},
    "single": {"font": "Poppins ExtraBold", "size": 150, "words": 1, "chars": 40, "upper": True, "outline": 9},
}

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,{outline},2,5,90,90,0,1
Style: Title,Poppins ExtraBold,58,&H00111111,&H00111111,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,3,16,0,8,110,110,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

# Above the caption/username area of Shorts, Reels and TikTok. On a split
# screen the seam between the speakers is the only place that hides no face.
ANCHOR_Y = {"follow": 1370, "fill": 1370, "split": 960, "fit": 1400}


def ass_time(seconds):
    cs = max(0, int(round(float(seconds) * 100)))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def srt_time(seconds):
    ms = max(0, int(round(float(seconds) * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _ass_color(value):
    raw = str(value or "").lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", raw):
        raw = DEFAULT_ACCENT.lstrip("#")
    return f"&H{raw[4:6]}{raw[2:4]}{raw[0:2]}&".upper()


def _escape(text):
    # Braces open ASS commands and a backslash starts one.
    return (text or "").replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def output_words(words, pieces, fixes=None):
    """Spoken words on the finished clip's clock, with manual spelling fixes."""
    fixes = fixes or {}
    rows = []
    for word in words:
        t0, t1 = remap_span(word["start"], word["end"], pieces)
        if t0 is None or t1 - t0 < min(0.03, (word["end"] - word["start"]) / 2):
            continue
        text = str(fixes.get(f"{word['start']:.2f}", word["word"])).strip()
        if text:
            rows.append({"text": text, "start": t0, "end": t1})
    for row, text in zip(rows, caption_words([r["text"] for r in rows])):
        row["text"] = text
    return rows


def group_cues(rows, style):
    """Short groups that break where the speaker does."""
    cues, bucket = [], []
    for i, row in enumerate(rows):
        if bucket:
            length = sum(len(r["text"]) + 1 for r in bucket) + len(row["text"])
            pause = row["start"] - bucket[-1]["end"]
            if len(bucket) >= style["words"] or length > style["chars"] or pause > 0.4 \
                    or re.search(r"[.!?,;:\u0964]$", bucket[-1]["text"]):
                cues.append(bucket)
                bucket = []
        bucket.append(row)
    if bucket:
        cues.append(bucket)
    return cues


def _layout_at(t, pieces):
    clock = 0.0
    for piece in pieces:
        clock += piece["src_end"] - piece["src_start"]
        if t < clock:
            return piece["shot"]["layout"]
    return pieces[-1]["shot"]["layout"] if pieces else "follow"


def write_captions(rows, pieces, dest: Path, style="bold", accent=DEFAULT_ACCENT,
                   title="", show_words=True):
    """Write the .ass that gets burned in and a plain .srt next to it."""
    spec = STYLES.get(style) or STYLES["bold"]
    hot = _ass_color(accent)
    total = sum(p["src_end"] - p["src_start"] for p in pieces)
    lines = [HEADER.format(font=spec["font"], size=spec["size"], outline=spec["outline"])]

    if (title or "").strip():
        lines.append(
            f"Dialogue: 1,{ass_time(0)},{ass_time(min(2.8, total * 0.4))},Title,,0,0,0,,"
            f"{{\\pos(540,210)\\fad(0,180)}}{_escape(title.strip())}\n"
        )

    cues = group_cues(rows, spec) if rows else []
    srt = []
    for n, cue in enumerate(cues):
        limit = cues[n + 1][0]["start"] if n + 1 < len(cues) else total
        cue_end = min(limit, cue[-1]["end"] + 0.30)
        srt.append(f"{n + 1}\n{srt_time(cue[0]['start'])} --> {srt_time(cue_end)}\n"
                   + " ".join(r["text"] for r in cue) + "\n")
        if not show_words:
            continue
        y = ANCHOR_Y.get(_layout_at(cue[0]["start"], pieces), 1370)
        for i, active in enumerate(cue):
            t0 = active["start"] if i else cue[0]["start"]
            t1 = cue[i + 1]["start"] if i + 1 < len(cue) else cue_end
            if t1 - t0 < 0.01:
                continue
            words = []
            for j, row in enumerate(cue):
                text = _escape(row["text"])
                if spec["upper"]:
                    # The group itself shows the phrasing, so trailing commas are noise.
                    text = text.upper().rstrip(".,;:")
                words.append(f"{{\\1c{hot}}}{text}{{\\1c&HFFFFFF&}}" if j == i else text)
            pop = "\\fscx88\\fscy88\\t(0,90,\\fscx100\\fscy100)" if i == 0 else ""
            lines.append(
                f"Dialogue: 0,{ass_time(t0)},{ass_time(t1)},Cap,,0,0,0,,"
                f"{{\\pos(540,{y}){pop}}}{' '.join(words)}\n"
            )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(lines), encoding="utf-8")
    dest.with_suffix(".srt").write_text("\n".join(srt), encoding="utf-8")
    return cues
