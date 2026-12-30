"""One timeline of visual changes for a clip: zooms, stat cards, a sketch board, B-roll.

The director suggests, this file decides. Every event sits on a word that is
really spoken, two never start together, and no stretch stays still for long.
"""

from __future__ import annotations

import re

from config.effects import (
    BOARD_SECONDS, EFFECT_LEVELS, HOOK_SECONDS, J_CUT, LARGE_UNITS, NUMBER_UNITS, NUMBER_WORDS, PUNCH_ZOOM,
    SECONDS,
)
from scripts.video.board import ICONS
from scripts.video.cuts import remap_span
from scripts.video.romanize import romanize


def _bare(token):
    return re.sub(r"[^\w%'$₹\u0900-\u097f]", "", token or "").lower()


def _rows(value):
    return [r for r in value or [] if isinstance(r, dict)] if isinstance(value, list) else []


def _seconds(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value == value and abs(value) < 1e7 else None


def dramatic_pauses(plan):
    """Source times whose silence is intentional and must survive the cut."""
    raw = (plan or {}).get("dramatic_pauses")
    return [t for t in map(_seconds, raw if isinstance(raw, list) else []) if t is not None][:2]


def find_stats(words):
    """Spoken numbers worth a card: '90%', '100 crore', '5 years'. Not dates or 'two people'."""
    out = []
    for i, word in enumerate(words):
        token = _bare(word["word"])
        digits = re.fullmatch(r"([$₹]?)(\d+)(%|x|k|m|cr)?", token)
        single = token in {"1", "one", "ek"}
        if not digits and not single and token not in NUMBER_WORDS:
            continue
        if out and word["start"] < out[-1]["end"]:
            continue
        unit = []
        for follow in words[i + 1:i + 3]:
            name = _bare(follow["word"])
            if name not in NUMBER_UNITS or follow["start"] - word["end"] > 1.2:
                break
            unit.append(follow)
        if single and not (unit and _bare(unit[0]["word"]) in LARGE_UNITS):
            continue  # "one day" is not a statistic
        big = digits and int(digits[2]) >= 1000 and not 1900 <= int(digits[2]) <= 2099
        if not unit and not (digits and (digits[1] or digits[3])) and not big:
            continue
        value = word["word"].strip().strip(".,!?;:\"'()").upper()
        label = " ".join(re.sub(r"[.,!?;:]+$", "", u["word"].strip()) for u in unit).upper()
        if label in {"PERCENT", "%"}:
            value, label = f"{value}%" if digits else value, "" if digits else "PERCENT"
        out.append({
            "src": word["start"], "end": (unit or [word])[-1]["end"], "value": value, "label": label,
        })
    return out


def _on_word(words, t, reach=1.5):
    """The spoken word nearest a time the AI named, or None if nothing is said there."""
    best = min(words, key=lambda w: abs(w["start"] - t), default=None)
    return best if best and abs(best["start"] - t) <= reach else None


def _sentence_end(words, i, longest=3.2):
    start = words[i]["start"]
    for j in range(i, len(words)):
        gap = words[j + 1]["start"] - words[j]["end"] if j + 1 < len(words) else 1
        if re.search(r"[.!?\u0964]$", words[j]["word"]) or gap > 0.5 or words[j]["end"] - start > longest:
            return words[j]["end"]
    return start + 1.0


def _starts_sentence(words, i):
    return i == 0 or bool(re.search(r"[.!?\u0964]$", words[i - 1]["word"])) \
        or words[i]["start"] - words[i - 1]["end"] > 0.35


def _candidates(recipe, plan, words, broll_ready):
    """(priority, event) pairs. Lower is stronger."""
    rows = []
    if recipe.get("zooms"):
        payoff = _seconds(plan.get("payoff_at"))
        word = _on_word(words, payoff) if payoff is not None else None
        if word:
            rows.append((0, {"type": "punch", "src": word["start"], "why": "payoff", "sound": "bass"}))
        for t in dramatic_pauses(plan):
            after = next((w for w in words if w["start"] >= t), None)
            if after and after["start"] - t < 2.0:
                rows.append((0, {"type": "punch", "src": after["start"], "why": "after the pause", "sound": "bass"}))
        for item in _rows(plan.get("punch_ins")):
            t = _seconds(item.get("at_src"))
            word = _on_word(words, t) if t is not None else None
            if word:
                rows.append((3, {"type": "punch", "src": word["start"], "why": "key line"}))
    if recipe.get("broll") and broll_ready:
        for item in _rows(plan.get("broll")):
            t, query = _seconds(item.get("at_src")), clean_query(item.get("query"))
            word = _on_word(words, t) if t is not None and query else None
            if word:
                rows.append((1, {"type": "broll", "src": word["start"], "query": query, "sound": "whoosh"}))
    if recipe.get("graphics"):
        for stat in find_stats(words):
            spell = (lambda t: romanize(t).upper()) if recipe.get("roman", True) else str
            rows.append((2, {"type": "stat", "src": stat["src"], "value": spell(stat["value"]),
                             "label": spell(stat["label"]), "sound": "pop"}))
        items = board_items(plan, words)
        if items:
            rows.append((1, {"type": "board", "src": items[0]["src"], "items": items, "sound": "whoosh"}))
    return rows


def board_items(plan, words):
    """Points for the sketch board, each tied to the word where it is spoken.

    The AI only knows roughly when a line starts, so look around that second
    for one of the item's own words. A number that is never said is dropped:
    a made-up year on screen is worse than no board.
    """
    board = plan.get("board")
    said = [_bare(romanize(w["word"])) for w in words]
    digits = {re.sub(r"\D", "", w) for w in said} - {""}
    out = []
    for raw in _rows(board.get("items") if isinstance(board, dict) else None)[:6]:
        t = _seconds(raw.get("at_src"))
        head, text = (re.sub(r"\s+", " ", romanize(str(raw.get(k) or ""))).strip()[:n] for k, n in (("head", 16), ("text", 28)))
        if t is None or not (head or text) or not {re.sub(r"\D", "", d) for d in re.findall(r"\d[\d,.]*", head + " " + text)} <= digits:
            continue
        own = {_bare(w) for w in f"{head} {text}".split()}
        own = {w for w in own if len(w) >= 4 or re.search(r"\d", w)}
        near = [w for w, spoken in zip(words, said) if abs(w["start"] - t) <= 4 and spoken in own]
        word = near[0] if near else _on_word(words, t)
        if word and (not out or word["start"] - out[-1]["src"] >= 0.8):
            icon = raw.get("icon")
            out.append({"src": word["start"], "head": head, "text": text, "icon": icon if icon in ICONS else ""})
    out = out[:4]
    return out if len(out) >= 2 else []


def clean_query(value):
    """Search words for stock footage: short, plain, nothing that could be an address."""
    return " ".join(re.findall(r"[A-Za-z]{2,}", str(value or ""))[:6])[:60]


def plan_effects(recipe, plan, words, ranges, broll_ready=False, skip=()):
    """Events in time order. `src` is source time, `at` is time in the finished clip."""
    rules = EFFECT_LEVELS.get(recipe.get("effects", "full"))
    if not rules or not words or not ranges:
        return []
    plan = plan or {}
    spans = [{"src_start": a, "src_end": b} for a, b in ranges]
    total = sum(b - a for a, b in ranges)
    # Only words that survive the cut can carry an effect.
    words = [w for w in words if remap_span(w["start"], w["end"], spans)[0] is not None]
    if not words:
        return []
    clock = {w["start"]: remap_span(w["start"], w["end"], spans)[0] for w in words}
    place = {w["start"]: i for i, w in enumerate(words)}
    chosen, count, given_up = [], {}, set()

    def add(event, gap):
        kind, at = event["type"], clock[event["src"]]
        i = place[event["src"]]
        if kind == "punch":
            stop = remap_span(event["src"], _sentence_end(words, i), spans)[1] or at + 1.2
            length = min(3.5, max(1.2, stop - at))
        elif kind == "board":
            # Say it, then draw it: each point waits for its own word.
            items = [{**p, "t": clock[p["src"]] - at + 0.35} for p in event["items"] if p["src"] in clock]
            items = [p for p in items if p["t"] <= BOARD_SECONDS - 2.4]
            if len(items) < 2:
                return False
            event = {**event, "items": items}
            at -= 0.35
            length = items[-1]["t"] + 2.4
        else:
            length = SECONDS[kind]
        if kind == "broll" or (kind == "punch" and event["why"] == "variety"):
            at += J_CUT
        key = f"{kind}:{event['src']:.2f}"
        if key in skip or at < HOOK_SECONDS or at + min(length, 1.2) > total - 0.4:
            return False
        length = min(length, total - 0.3 - at)
        if count.get(kind, 0) >= rules["caps"].get(kind, 99):
            return False
        for other in chosen:
            if abs(at - other["at"]) < gap or (at < other["at"] + other["seconds"] and other["at"] < at + length):
                return False
        chosen.append({**event, "id": key, "at": round(at, 3), "seconds": round(length, 3)})
        count[kind] = count.get(kind, 0) + 1
        return True

    for _, event in sorted(_candidates(recipe, plan, words, broll_ready), key=lambda r: (r[0], r[1]["src"])):
        add(event, rules["start_gap"])

    if recipe.get("zooms"):
        # Still stretches get a closer shot, on the start of a sentence if there is one.
        for _ in range(40):
            marks = sorted([HOOK_SECONDS - rules["start_gap"], *(e["at"] for e in chosen), total,
                            *(e["at"] + e["seconds"] - 2 for e in chosen if e["type"] == "board")])
            hole = next(((a, b) for a, b in zip(marks, marks[1:])
                         if b - a > rules["fill"] and (a, b) not in given_up), None)
            if not hole:
                break
            middle = hole[0] + min((hole[1] - hole[0]) / 2, rules["fill"] * 0.8)
            order = sorted(words, key=lambda w: abs(clock[w["start"]] - middle)
                           + (0 if _starts_sentence(words, place[w["start"]]) else 1.5))
            if not any(add({"type": "punch", "src": w["start"], "why": "variety"}, rules["start_gap"])
                       for w in order if hole[0] < clock[w["start"]] < hole[1]):
                given_up.add(hole)
    hidden = set(recipe.get("hidden") or [])
    for event in chosen:
        event["hidden"] = event["id"] in hidden
    return sorted(chosen, key=lambda e: e["at"])


def zooms_from(events, ranges, jump_zoom):
    """Camera changes in source time: punch-ins first, then a new angle on jump cuts."""
    spans = [{"src_start": a, "src_end": b} for a, b in ranges]

    def source_time(at):
        clock = 0.0
        for a, b in ranges:
            if at < clock + b - a:
                return a + at - clock
            clock += b - a
        return ranges[-1][1]

    live = [e for e in events if not e["hidden"]]
    zooms = [
        {"start": source_time(e["at"]), "end": source_time(e["at"] + e["seconds"]), "zoom": PUNCH_ZOOM}
        for e in live if e["type"] == "punch"
    ]
    for i, (a, b) in enumerate(ranges):
        at = remap_span(a, b, spans)[0]
        if i % 2 and not any(abs(at - e["at"]) < 0.6 for e in live):
            zooms.append({"start": a, "end": b, "zoom": jump_zoom})
    return zooms


def summary(events):
    """What the editor lists for each event."""
    names = {"broll": lambda e: e["query"], "stat": lambda e: f"{e['value']} {e['label']}".strip(),
             "board": lambda e: ", ".join(p["head"] or p["text"] for p in e["items"]), "punch": lambda e: {"variety": "keeps it moving"}.get(e["why"], e["why"])}
    return [{"id": e["id"], "type": e["type"], "at": e["at"], "src": e["src"],
             "label": names[e["type"]](e), "hidden": e["hidden"]} for e in events]
