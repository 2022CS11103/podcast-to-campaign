"""Get the caption words right for the clips that will be posted.

The local speech model is quick enough to read a whole episode but often
mishears Hindi and Hinglish. It is good at *when* something was said. Gemini
hears the words far better but only knows roughly when. So for the finished
clips Gemini writes the words, the local timings say when each one is spoken,
and the two are matched by how they sound.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from scripts.video.romanize import romanize

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
TRANSCRIPT = PROJECT_ROOT / "output" / "transcript.json"
PAD = 1.0            # hear a little around the clip, so its first word is whole
PARALLEL = 3
SAME = 0.55          # how alike two words must sound to share a timing

PROMPT = """Write down exactly what is said in this audio. It becomes the captions of a short video, so every word must be the word that was really spoken.

- Verbatim and in order: no translation, no summary, no correcting the grammar, nothing left out.
- Hindi, Urdu and other Indian languages: English letters, spelled the way people type on WhatsApp (accha, nahi, kyunki, zindagi). English words inside them keep their normal English spelling.
- Any other language: its own normal writing.
- Write numbers as digits (100 crore, 90%, 2019).
- Use the meaning of the sentence to choose between words that sound alike. A word that makes no sense there was probably misheard: listen again.
- Do not describe sounds, do not name the speakers, and never add words during silence or music.
- Put . ? or ! at the end of sentences.
{context}
Return ONLY the spoken words as plain text."""


def _context(brand):
    rows = [("Topic", brand.get("video_about")), ("People (use these spellings)", brand.get("video_speakers"))]
    known = [f"- {name}: {str(value).strip()[:200]}" for name, value in rows if str(value or "").strip()]
    return "\n".join(["", "About the video, only to help with names:", *known, ""]) if known else ""


@lru_cache(maxsize=20000)
def sound(word):
    """A word reduced to how it sounds, so achha = accha = acha."""
    word = re.sub(r"[^\w%]|_", "", romanize(word).lower())
    for a, b in (("chh", "c"), ("ch", "c"), ("ph", "f"), ("sh", "s"), ("w", "v"), ("z", "j"), ("q", "k"), ("ck", "k"),
                 ("aa", "a"), ("ee", "i"), ("oo", "u"), ("ai", "e"), ("ay", "e"), ("y", "i")):
        word = word.replace(a, b)
    word = re.sub(r"(?<=[kgtdbj])h", "", word)
    return re.sub(r"(.)\1+", r"\1", word)


@lru_cache(maxsize=200000)
def alike(a, b):
    if not a or not b:
        return 0.0
    return 1.0 if a == b else SequenceMatcher(None, a, b, autojunk=False).ratio()


def match_words(heard, said):
    """[(i, j)] pairs of words that sound the same, in order. `heard` has timings, `said` has the right words."""
    left, right = [sound(w) for w in heard], [sound(w) for w in said]
    n, m = len(left), len(right)
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row, below = best[i], best[i + 1]
        for j in range(m - 1, -1, -1):
            score = alike(left[i], right[j])
            # Short words match anything by luck, so a long match counts for more.
            gain = score * (0.5 + min(len(right[j]), 6) / 6) if score >= SAME else -1.0
            row[j] = max(below[j], row[j + 1], gain + below[j + 1])
    pairs, i, j = [], 0, 0
    while i < n and j < m:
        if best[i][j] == best[i + 1][j]:
            i += 1
        elif best[i][j] == best[i][j + 1]:
            j += 1
        else:
            pairs.append((i, j))
            i, j = i + 1, j + 1
    return pairs


def _spread(words, spans):
    """Lay words over the seconds where someone is speaking, longer words for longer."""
    total = sum(b - a for a, b in spans)
    weight = [max(2, len(sound(w)) + 1) for w in words]
    unit = total / sum(weight)

    def at(amount):
        for a, b in spans:
            if amount <= b - a + 1e-9:
                return a + amount
            amount -= b - a
        return spans[-1][1]

    out, clock = [], 0.0
    for word, w in zip(words, weight):
        # A hair past the boundary, so a word starts after a pause and not before it.
        out.append({"word": word, "start": at(clock + 1e-6), "end": at(clock + w * unit)})
        clock += w * unit
    return out


def merge(heard, said, start, end):
    """The right words with real timings. None when the two clearly are not the same speech."""
    if not said:
        return None
    spoken = sum(w["end"] - w["start"] for w in heard)
    if not heard or len(said) > max(12.0, end - start) * 6.5:
        return None
    if len(said) < len(heard) * 0.45 or len(said) > len(heard) * 2.2 + 6:
        return None
    pairs = match_words([w["word"] for w in heard], said)
    if spoken <= 0 or (len(heard) >= 12 and len(pairs) < 0.12 * min(len(heard), len(said))):
        return None
    # "kyakar" heard for "kya kar": let both right words share the time of the one heard.
    taken, groups = {j for _, j in pairs}, []
    for i, j in pairs:
        target, a, b = sound(heard[i]["word"]), j, j + 1
        now = alike(target, sound(said[j]))
        if a - 1 >= 0 and a - 1 not in taken and alike(target, sound(said[a - 1] + said[j])) > now + 0.08:
            a -= 1
        elif b < len(said) and b not in taken and alike(target, sound(said[j] + said[b])) > now + 0.08:
            b += 1
        taken.update(range(a, b))
        groups.append((i, a, b))
    out, prev_i, prev_j = [], -1, -1
    for i, j, stop in [*groups, (len(heard), len(said), len(said))]:
        missing = said[prev_j + 1:j]
        if missing:
            lo = heard[prev_i]["end"] if prev_i >= 0 else start
            hi = heard[i]["start"] if i < len(heard) else end
            spans = [(w["start"], w["end"]) for w in heard[prev_i + 1:i] if w["end"] > w["start"]]
            need = 0.12 * len(missing)
            if sum(b - a for a, b in spans) < need and hi - lo >= need:
                # Speech the local model skipped: right after the last known word.
                spans = [(lo, min(hi, lo + 0.32 * len(missing)))] if prev_i >= 0 else [(max(lo, hi - 0.32 * len(missing)), hi)]
            if sum(b - a for a, b in spans) < need:
                # Two words heard as one: share that word's time.
                if out:
                    last = out.pop()
                    missing, lo = [last["word"], *missing], last["start"]
                spans = [(lo, max(hi, lo + 0.06 * len(missing)))]
            out += _spread(missing, spans)
        if i < len(heard):
            out += _spread(said[j:stop], [(heard[i]["start"], heard[i]["end"])])
        prev_i, prev_j = i, stop - 1
    clock = start
    for word in out:
        word["start"] = round(max(clock, word["start"]), 2)
        word["end"] = round(max(word["start"] + 0.04, word["end"]), 2)
        clock = word["start"] + 0.02
    for a, b in zip(out, out[1:]):
        a["end"] = max(a["start"] + 0.02, min(a["end"], b["start"]))
    return out


def tidy(text):
    """Plain spoken words from the reply, whatever wrapping it came in."""
    text = re.sub(r"```\w*", " ", text or "")
    text = re.sub(r"\[[^\]]{0,40}\]|\([^)]{0,30}\)|\*+", " ", text)
    text = re.sub(r"(?m)^\s*(?:speaker\s*\w{0,2}|host|guest)\s*:\s*", " ", text, flags=re.I)
    return [w for w in text.split() if re.search(r"\w", w)]


def _listen(source, start, end, context):
    from google.genai import types

    from utils.cost_tracker import log_gemini_call
    from utils.gemini_clients import CAPTION_MODEL, generate_multimodal

    with tempfile.TemporaryDirectory(prefix="creatoros_") as tmp:
        wav = Path(tmp) / "clip.wav"
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
             "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", str(wav)],
            check=True, capture_output=True,
        )
        audio = wav.read_bytes()
    reply = generate_multimodal(
        [types.Part.from_bytes(data=audio, mime_type="audio/wav"), PROMPT.format(context=context)], model=CAPTION_MODEL,
    )
    log_gemini_call("caption_words", reply)
    return tidy(reply.text)


def replace_words(segments, words, start, end):
    """Put corrected words into the transcript lines they belong to. Changes `segments`."""
    rows = [s for s in segments if float(s["end"]) > start and float(s["start"]) < end]
    if not rows:
        return False
    rows.sort(key=lambda s: float(s["start"]))
    buckets = [[] for _ in rows]
    for word in words:
        middle = (word["start"] + word["end"]) / 2
        home = max((k for k, s in enumerate(rows) if float(s["start"]) <= middle), default=0)
        buckets[home].append(word)
    for row, new in zip(rows, buckets):
        old = row.get("words") or []
        before = [w for w in old if (w["start"] + w["end"]) / 2 < start]
        after = [w for w in old if (w["start"] + w["end"]) / 2 >= end]
        if not old and (float(row["start"]) < start or float(row["end"]) > end):
            continue  # an untimed line that is only partly inside: leave it readable
        row["words"] = before + new + after
        row["text"] = " ".join(w["word"] for w in row["words"])
    segments[:] = [s for s in segments if s.get("words") or (s.get("text") or "").strip()]
    return True


def is_checked(clip, data):
    return any(c["start"] <= float(clip["start"]) + 0.05 and c["end"] >= float(clip["end"]) - 0.05
               for c in data.get("caption_check") or [])


def _timed(segments, start, end):
    from scripts.video.cuts import words_in

    return [w for w in words_in(segments, start, end) if str(w.get("word") or "").strip()]


def check_clips(source, clips, transcript=None, say=print):
    """Correct the words of every clip that was not corrected before. Returns how many are now right."""
    from utils.brand_settings import load_brand

    transcript = Path(transcript or TRANSCRIPT)
    try:
        data = json.loads(transcript.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    segments = data.get("segments") or []
    todo = [c for c in clips if not is_checked(c, data)]
    if not todo or not source or not Path(source).exists():
        return len(clips) - len(todo)
    context = _context(load_brand())
    say(f"Checking the caption words of {len(todo)} clip(s) by listening again...")

    def work(clip):
        start, end = max(0.0, float(clip["start"]) - PAD), float(clip["end"]) + PAD
        try:
            return start, end, _listen(source, start, end, context), ""
        except Exception as exc:  # the first transcript still works
            return start, end, None, type(exc).__name__

    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        results = list(pool.map(work, todo))
    good = len(clips) - len(todo)
    for clip, (start, end, said, problem) in zip(todo, results):
        name = f"  {float(clip['start']):.0f}s-{float(clip['end']):.0f}s"
        heard = _timed(segments, start, end)
        words = merge(heard, said, start, end) if said else None
        if not words:
            say(f"{name}: kept the first transcript ({problem or 'the second hearing did not line up'})")
            continue
        changed = len(words) - sum(alike(sound(heard[i]["word"]), sound(words[j]["word"])) == 1.0
                                   for i, j in match_words([w["word"] for w in heard], [w["word"] for w in words]))
        replace_words(segments, words, start, end)
        data.setdefault("caption_check", []).append({"start": float(clip["start"]), "end": float(clip["end"])})
        good += 1
        say(f"{name}: {len(words)} words, {changed} corrected")
    data["segments"] = segments
    temp = transcript.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(transcript)
    return good
