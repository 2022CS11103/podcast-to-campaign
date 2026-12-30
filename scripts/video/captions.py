"""Word-by-word captions: the spoken word lights up as it is said."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

from config.caption_looks import (
    BAD_WORDS, FONTS, GOAL_TOPIC, ITALIC, LOOKS, LOVE_WORDS, MEANING, TOPIC_WORDS,
)
from config.effects import NUMBER_UNITS, NUMBER_WORDS, STRONG_WORDS, STUTTER_WORDS
from scripts.video.cuts import is_filler, remap_span
from scripts.video.romanize import FOREIGN, load_map, romanize
from utils.show_detect import caption_words

FONT_DIR = Path(__file__).resolve().parent.parent.parent / "assets" / "fonts"
DEFAULT_ACCENT = "#FACC15"

# Sizes are for a 1080x1920 canvas.
STYLES = {
    "kinetic": {"font": "Poppins SemiBold", "size": 100, "words": 4, "chars": 20, "upper": False, "outline": 6},
    "bold": {"font": "Poppins ExtraBold", "size": 88, "words": 3, "chars": 16, "upper": True, "outline": 8},
    "clean": {"font": "Poppins SemiBold", "size": 60, "words": 6, "chars": 30, "upper": False, "outline": 4},
    "single": {"font": "Poppins ExtraBold", "size": 124, "words": 1, "chars": 40, "upper": True, "outline": 9},
}

SIZES = {"small": 0.85, "medium": 1.0, "large": 1.23}

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,{outline},2,5,162,162,0,1
Style: Title,Poppins ExtraBold,64,&H00111111,&H00111111,&H00FFFFFF,&H70000000,0,0,0,0,100,100,0,0,3,16,7,8,150,162,0,1
Style: Card,Poppins ExtraBold,120,&H00FFFFFF,&H00FFFFFF,&H00101010,&H60000000,0,0,0,0,100,100,0,0,1,0,4,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

# Everything written on screen stays inside 22-72% of the height and off the
# right 15%, where Shorts, Reels and TikTok put their own buttons and text.
# Captions sit on that lower line and grow upward. On a split screen the seam
# between the speakers is the only place that hides no face.
SAFE_WIDTH = 756
ANCHOR = {"follow": (2, 1378), "fill": (2, 1378), "split": (5, 960), "fit": (2, 1378)}
# Centre of a stat card: above the head, far from the captions, so they never meet.
CARD_Y = {"follow": 345, "fill": 345, "split": 730, "fit": 535}


def card_box(event, pieces):
    """x, y, w, h of a stat card, on even pixels."""
    size = _card_text_width(event)
    w = int(min(SAFE_WIDTH, max(300, size + 110))) // 2 * 2
    h = 236 if event["label"] else 186
    y = CARD_Y.get(_layout_at(event["at"], pieces), 345) - h // 2
    return (1080 - w) // 2 // 2 * 2, y // 2 * 2, w, h


def _card_text_width(event):
    return max(len(event["value"]) * 86, len(event["label"]) * 38)


def write_mask(dest, w, h, radius=44):
    """White rounded rectangle on black: the shape the frosted blur is cut to."""
    import cv2
    import numpy as np

    big = np.zeros((h * 4, w * 4), np.uint8)
    r = radius * 4
    cv2.rectangle(big, (r, 0), (w * 4 - r, h * 4), 255, -1)
    cv2.rectangle(big, (0, r), (w * 4, h * 4 - r), 255, -1)
    for cx in (r, w * 4 - r):
        for cy in (r, h * 4 - r):
            cv2.circle(big, (cx, cy), r, 255, -1)
    ok, data = cv2.imencode(".png", cv2.resize(big, (w, h), interpolation=cv2.INTER_AREA))
    if not ok:
        raise RuntimeError("could not draw the stat card")
    Path(dest).write_bytes(data.tobytes())  # imwrite fails on non-English Windows paths


def _rounded(w, h, r=44):
    c = r * 0.45  # Bezier handle left over from a quarter circle
    return (
        f"m {r} 0 l {w - r} 0 b {w - c:.0f} 0 {w} {c:.0f} {w} {r} l {w} {h - r} "
        f"b {w} {h - c:.0f} {w - c:.0f} {h} {w - r} {h} l {r} {h} b {c:.0f} {h} 0 {h - c:.0f} 0 {h - r} "
        f"l 0 {r} b 0 {c:.0f} {c:.0f} 0 {r} 0"
    )


BOUNCE = "\\fscx85\\fscy85\\t(0,70,\\fscx108\\fscy108)\\t(70,120,\\fscx100\\fscy100)"


def _card_lines(event, pieces):
    x, y, w, h = card_box(event, pieces)
    cx, cy = x + w // 2, y + h // 2
    span = f"{ass_time(event['at'])},{ass_time(event['at'] + event['seconds'])}"
    shape = (
        f"Dialogue: 2,{span},Card,,0,0,0,,{{\\an5\\pos({cx},{cy})\\shad0\\bord2\\1c&HFFFFFF&\\1a&HD4&"
        f"\\3c&HFFFFFF&\\3a&H78&\\fad(0,140){BOUNCE}\\p1}}{_rounded(w, h)}\n"
    )
    size = min(164, int(164 * (w - 80) / max(1, len(event["value"]) * 86)))
    rows = [(event["value"], size, cy - (34 if event["label"] else 0))]
    if event["label"]:
        rows.append((event["label"], min(66, int(66 * (w - 60) / (len(event["label"]) * 38))), cy + 66))
    return [shape] + [
        f"Dialogue: 3,{span},Card,,0,0,0,,{{\\pos({cx},{ty})\\fs{fs}\\fad(0,140){BOUNCE}}}{_escape(text)}\n"
        for text, fs, ty in rows
    ]


def _plain(text):
    return re.sub(r"[^\w%$₹'\u0900-\u097f]", "", text or "").lower()


def topic_of(plan, rows):
    """What the clip is about: the AI's answer, else the words said most, else its mood."""
    plan = plan or {}
    if plan.get("topic") in LOOKS:
        return plan["topic"]
    said = [_plain(row["text"]) for row in rows]
    count = {topic: sum(word in words for word in said) for topic, words in TOPIC_WORDS.items()}
    top = max(count, key=count.get)
    if count[top] >= 3:
        return top
    return GOAL_TOPIC.get(plan.get("goal"), "story")


def power_words(cues, power=None):
    """{(cue, word): "number" | "bad" | "love" | "key"}: the words worth a large font.

    One spot per phrase, and never three phrases in a row. When everything is
    loud, nothing is.
    """
    wanted = {_plain(romanize(p)) for phrase in power or [] for p in str(phrase).split()}
    wanted = {w for w in wanted if len(w) >= 4}
    place = [(n, i) for n, cue in enumerate(cues) for i in range(len(cue))]
    flat = [_plain(cues[n][i]["text"]) for n, i in place]
    numbers = set()
    for k, word in enumerate(flat):
        follows = k - 1 in numbers and word in NUMBER_UNITS
        counts = word in NUMBER_WORDS and k + 1 < len(flat) and flat[k + 1] in NUMBER_UNITS
        if re.search(r"\d", word) or counts or follows:
            numbers.add(k)
    marks, k, streak = {}, 0, 0
    for n, cue in enumerate(cues):
        here = range(k, k + len(cue))
        k += len(cue)
        found = [j for j in here if j in numbers]
        if found:
            marks.update({place[j]: "number" for j in found})
            streak += 1
            continue
        options = [(0 if flat[j] in wanted else 1, -len(flat[j]), j) for j in here
                   if flat[j] in wanted or flat[j] in BAD_WORDS or flat[j] in LOVE_WORDS or flat[j] in STRONG_WORDS]
        if not options or streak >= 2:
            streak = 0
            continue
        j = min(options)[2]
        marks[place[j]] = "bad" if flat[j] in BAD_WORDS else "love" if flat[j] in LOVE_WORDS else "key"
        streak += 1
    return marks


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


def output_words(words, pieces, fixes=None, roman=True):
    """Spoken words on the finished clip's clock, with manual spelling fixes."""
    fixes = fixes or {}
    spelled = load_map() if roman else {}
    rows = []
    for word in words:
        t0, t1 = remap_span(word["start"], word["end"], pieces)
        if t0 is None or t1 - t0 < min(0.03, (word["end"] - word["start"]) / 2):
            continue
        fixed = fixes.get(f"{word['start']:.2f}")
        if fixed is None and is_filler(word["word"]):
            continue  # "umm" can stay in the sound, never in the text
        text = str(fixed if fixed is not None else romanize(word["word"], spelled) if roman else word["word"]).strip()
        if rows and fixed is None and _plain(text) == _plain(rows[-1]["text"]) and _plain(text) in STUTTER_WORDS:
            # "I, I, I went": show it once. The times stay, so nothing after it shifts.
            rows[-1]["end"] = t1
        elif text:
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


def phrase_cues(rows, style):
    """Two to four words that belong together, broken where the speaker breathes."""
    phrases, bucket = [], []
    for row in rows:
        if bucket and (row["start"] - bucket[-1]["end"] > 0.35 or re.search(r"[.!?,;:\u0964]$", bucket[-1]["text"])):
            phrases.append(bucket)
            bucket = []
        bucket.append(row)
    if bucket:
        phrases.append(bucket)

    cues = []
    for phrase in phrases:
        # Share the words out evenly: 5 words read better as 3 + 2 than as 4 + 1.
        letters = sum(len(r["text"]) + 1 for r in phrase)
        parts = max(1, -(-len(phrase) // 4), -(-letters // (style["chars"] + 1)))
        parts = min(parts, max(1, (len(phrase) + 1) // 2))
        edges = [round(k * len(phrase) / parts) for k in range(parts + 1)]
        for k in range(1, parts):
            left, right = _plain(phrase[edges[k] - 1]["text"]), _plain(phrase[edges[k]]["text"])
            # Keep "100 crore" in one piece.
            if right in NUMBER_UNITS and (re.search(r"\d", left) or left in NUMBER_WORDS) \
                    and edges[k + 1] - edges[k] > 1:
                edges[k] += 1 if edges[k] - edges[k - 1] < 4 else -1
        cues += [phrase[a:b] for a, b in zip(edges, edges[1:]) if b > a]
    return cues


@lru_cache(maxsize=256)
def _font(name, em):
    return ImageFont.truetype(str(FONT_DIR / FONTS[name][1]), em)


@lru_cache(maxsize=2000)
def _has_letters(name, text):
    """False when a font would draw an empty box, as some do for the rupee sign."""
    blank = _font(name, 40).getmask("\uffff").getbbox(), _font(name, 40).getlength("\uffff")
    return all((_font(name, 40).getmask(c).getbbox(), _font(name, 40).getlength(c)) != blank for c in set(text) - {" "})


def _dress(row, mark, look, base):
    """One word's font, letters and size. `base` is the plain font's size in em."""
    text = row["text"].rstrip(".,;:\u0964")
    name, em = "plain", base
    if mark:
        name = look["font"]
        text = text.upper() if look["upper"] else text
        if not _has_letters(name, text):
            name, text = "safe", text.upper()
        # Same visible height in every font: capitals about twice the plain ones.
        em = int(base * 0.70 * (2.2 if name in ITALIC else 1.9) / FONTS[name][4])
        # A long key word shrinks by itself, the ordinary words keep their size.
        em = min(em, int(em * SAFE_WIDTH / 1.13 / max(1.0, _font(name, em).getlength(text))))
    family, _, line, ascent, _ = FONTS[name]
    return {"text": text, "mark": mark, "font": name, "family": family, "em": em, "size": round(em * line),
            "width": _font(name, em).getlength(text), "ascent": em * ascent, "line": em * line}


def place_words(cue, marks, n, spec, align, y, look=None):
    """Where each word sits, so one word can grow without pushing the others."""
    look = look or LOOKS["story"]
    base = int(spec["size"] / FONTS["plain"][2])
    while True:
        words = [_dress(row, marks.get((n, i)), look, base) for i, row in enumerate(cue)]
        # The widest word also has to fit while it is 112% of its size.
        if base <= 26 or max(w["width"] for w in words) * 1.12 <= SAFE_WIDTH:
            break
        base -= 3

    def space(left, right):
        # A word at 112% reaches 6% past each edge, so leave room for whichever is wider.
        return base * 0.30 + 0.06 * max(left["width"], right["width"])

    lines, line, used = [], [], 0.0
    for word in words:
        gap = space(line[-1], word) if line else 0
        if line and used + gap + word["width"] > SAFE_WIDTH:
            lines.append(line)
            line, used, gap = [], 0.0, 0
        used += gap + word["width"]
        line.append(word)
    lines.append(line)
    # A line with a large word is taller. All words of a line share one baseline.
    heights = [max(w["em"] * FONTS[w["font"]][4] for w in line) + base * 0.62 for line in lines]
    floor = y if align == 2 else y + sum(heights) / 2
    for k in range(len(lines) - 1, -1, -1):
        line = lines[k]
        baseline = floor - base * 0.31
        floor -= heights[k]
        gaps = [space(a, b) for a, b in zip(line, line[1:])] + [0]
        x = 540 - (sum(w["width"] for w in line) + sum(gaps)) / 2
        for word, gap in zip(line, gaps):
            word["x"] = x + word["width"] / 2
            word["y"] = baseline - word["ascent"] + word["line"] / 2
            word["baseline"] = baseline
            x += word["width"] + gap
    return words


def _synced_lines(cue, cue_end, marks, n, spec, align, y, hot, look):
    """One event per word for the whole group: white, lit and larger while spoken, white again."""
    begin = cue[0]["start"]
    span = f"{ass_time(begin)},{ass_time(cue_end)}"
    glow, front = [], []
    for i, (row, word) in enumerate(zip(cue, place_words(cue, marks, n, spec, align, y, look))):
        # Lit until the next word starts, so the light never blinks off between two words.
        on = max(0, round((row["start"] - begin) * 1000))
        off = round(((cue[i + 1]["start"] if i + 1 < len(cue) else cue_end) - begin) * 1000)
        rest = _ass_color(MEANING.get(word["mark"], look["color"]) if word["mark"] else "#FFFFFF")
        # The large word already has its colour. It only grows when it is said.
        lit = rest if word["mark"] else hot
        grow = f"\\t({on},{on + 100},\\fscx112\\fscy112)"
        settle = "" if i + 1 == len(cue) else f"\\t({off},{off + 80},\\fscx100\\fscy100)"
        color = f"\\1c{rest}\\t({on},{on + 1},\\1c{lit})"
        if i + 1 < len(cue):
            color += f"\\t({off},{off + 1},\\1c{rest})"
        at = f"\\an5\\pos({word['x']:.1f},{word['y']:.1f})\\fn{word['family']}\\i{int(word['font'] in ITALIC)}\\fs{word['size']}"
        if word["font"] in ITALIC:
            at += "\\bord4"  # thin strokes drown in a thick outline
        text = _escape(word["text"])
        glow.append(f"Dialogue: 4,{span},Cap,,0,0,0,,{{{at.replace(chr(92) + 'bord4', '')}\\1a&HFF&\\3a&H50&\\bord13\\blur11\\shad0}}{text}\n")
        front.append(f"Dialogue: {6 if word['mark'] else 5},{span},Cap,,0,0,0,,{{{at}{color}{grow}{settle}}}{text}\n")
    return glow + front


def _piece_at(t, pieces):
    clock = 0.0
    for i, piece in enumerate(pieces):
        clock += piece["src_end"] - piece["src_start"]
        if t < clock:
            return i
    return len(pieces) - 1


def _layout_at(t, pieces):
    clock = 0.0
    for piece in pieces:
        clock += piece["src_end"] - piece["src_start"]
        if t < clock:
            return piece["shot"]["layout"]
    return pieces[-1]["shot"]["layout"] if pieces else "follow"


def write_captions(rows, pieces, dest: Path, style="bold", accent=DEFAULT_ACCENT,
                   title="", show_words=True, power=None, cards=(), boards=(), size="medium", places=None, topic="story"):
    """Write the .ass that gets burned in and a plain .srt next to it."""
    synced = style == "kinetic"
    spec = STYLES.get(style) or STYLES["bold"]
    # Fewer letters per group when they are larger, so a group still fits on two lines.
    zoom = SIZES.get(size, 1.0)
    spec = {**spec, "size": int(spec["size"] * zoom), "chars": int(spec["chars"] / max(1.0, zoom))}
    hot = _ass_color(accent)
    total = sum(p["src_end"] - p["src_start"] for p in pieces)
    lines = [HEADER.format(font=spec["font"], size=spec["size"], outline=spec["outline"])]

    if (title or "").strip():
        lines.append(
            f"Dialogue: 1,{ass_time(0)},{ass_time(min(3.0, total * 0.4))},Title,,0,0,0,,"
            f"{{\\pos(534,{96 if _layout_at(0, pieces) == 'split' else 212})\\fad(0,220)}}{_escape(title.strip())}\n"
        )

    cues = (phrase_cues if synced else group_cues)(rows, spec) if rows else []
    srt = []
    marks = power_words(cues, power) if synced else {}
    for card in cards:
        lines += _card_lines(card, pieces)
    for n, cue in enumerate(cues):
        limit = cues[n + 1][0]["start"] if n + 1 < len(cues) else total
        # A gap too short to notice is held, not blanked: that reads as a flicker.
        cue_end = limit if limit - cue[-1]["end"] <= 0.45 else cue[-1]["end"] + 0.30
        srt.append(f"{n + 1}\n{srt_time(cue[0]['start'])} --> {srt_time(cue_end)}\n"
                   + " ".join(r["text"] for r in cue) + "\n")
        if not show_words:
            continue
        now = cue[0]["start"]
        on_board = any(b["at"] - 0.2 <= now < b["at"] + b["seconds"] for b in boards)
        align, y = ANCHOR["follow"] if on_board else (
            # Judged a little into the group, so a cut right after its first word decides.
            places[_piece_at(now + (cue_end - now) * 0.4, pieces)] if places
            else ANCHOR.get(_layout_at(now, pieces), ANCHOR["follow"]))
        # Poppins has the letters of English and Hindi. Other scripts use the plain style below.
        if synced and not any(FOREIGN.search(row["text"]) for row in cue):
            lines += _synced_lines(cue, cue_end, marks, n, spec, align, y, hot, LOOKS.get(topic, LOOKS["story"]))
            continue
        # A long word can't wrap, so shrink the group until it fits.
        longest = max(len(row["text"]) for row in cue)
        fitted = min(spec["size"], int(SAFE_WIDTH / (longest * (0.74 if spec["upper"] else 0.62))))
        place = f"\\an{align}\\pos(540,{y})\\fs{fitted}"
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
                f"{{{place}{pop}}}{' '.join(words)}\n"
            )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(lines), encoding="utf-8")
    dest.with_suffix(".srt").write_text("\n".join(srt), encoding="utf-8")
    return cues


def caption_moment(srt):
    """A second when a caption is up and the opening title is gone."""
    spans = [[int(h) * 3600 + int(m) * 60 + int(x) + int(ms) / 1000 for h, m, x, ms in re.findall(r"(\d+):(\d+):(\d+),(\d+)", line)]
             for line in srt.splitlines() if "-->" in line]
    a, b = next((s for s in spans if s[0] > 3.2), spans[-1])
    return (a + b) / 2


def captions_drawn(ass_file, at):
    """True when this computer's ffmpeg really paints text at that second.

    A render can succeed with a caption file that draws nothing, for example
    with a broken font setup, so look at the pixels instead of trusting it.
    """
    with tempfile.TemporaryDirectory(prefix="creatoros_") as tmp:
        work = Path(tmp)
        shutil.copy2(ass_file, work / "c.ass")
        shutil.copytree(FONT_DIR, work / "fonts")
        frame = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
             "-i", f"color=black:s=1080x1920:r=10:d={at + 0.3:.2f}",
             "-vf", f"ass=c.ass:fontsdir=fonts,select='gte(t,{at:.2f})',format=gray",
             "-frames:v", "1", "-f", "rawvideo", "pipe:1"],
            cwd=work, capture_output=True,
        ).stdout
    return sum(1 for value in frame[::7] if value > 120) > 200
