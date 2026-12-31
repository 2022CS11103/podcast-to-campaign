"""The brand's own writing rules, and care with other people's words."""

from __future__ import annotations

import re

DASHES = "—–―"


def avoid_list(brand) -> list[str]:
    """What the person typed under "Words and characters to avoid"."""
    seen = {}
    for part in re.split(r"[,\n]+", str((brand or {}).get("avoid_words") or "")):
        part = part.strip().strip("\"'“”") or part.strip()
        name = part.lower().replace("-", " ")
        if name in {"em dash", "em dashes"}:
            part = "—"
        elif name in {"en dash", "en dashes"}:
            part = "–"
        if part:
            seen.setdefault(part.lower(), part[:60])
    return list(seen.values())[:60]


def _is_word(item):
    return any(c.isalnum() for c in item)


def found_words(text, brand) -> list[str]:
    """Avoided words still in the text. Whole words only: "art" is not in "start"."""
    return [w for w in avoid_list(brand) if _is_word(w)
            and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text or "", re.IGNORECASE)]


def _drop_dash(text, dash):
    d = re.escape(dash)
    text = re.sub(rf"(?<=\d)[ \t]*{d}[ \t]*(?=\d)", "-", text)
    text = re.sub(rf"(?m)^([ \t]*){d}[ \t]*", r"\1", text)
    text = re.sub(rf"(?m)[ \t]*{d}[ \t]*$", "", text)
    text = re.sub(rf"(?<=[.,:;!?…])[ \t]*{d}[ \t]*", " ", text)
    return re.sub(rf"[ \t]*{d}[ \t]*", ", ", text)


def clean(text, brand):
    """Take out the avoided characters. Words are left to the writer: cutting one breaks the sentence."""
    if not isinstance(text, str) or not text:
        return text
    for item in avoid_list(brand):
        if _is_word(item) or item not in text:
            continue
        if item in DASHES:
            text = _drop_dash(text, item)
        elif item == "!":
            text = re.sub(r"!+", ".", text)
        elif item == "…":
            text = text.replace(item, "...")
        elif item == ";":
            text = text.replace(item, ",")
        else:
            text = re.sub(r"[ \t]{2,}", " ", text.replace(item, ""))
    return text


def others_words(brand) -> bool:
    """The person said the video features someone outside their team."""
    return (brand or {}).get("video_owner") == "other"


def writing_brand(brand) -> dict:
    """The brand details a writer needs. Nothing to promote next to someone else's words."""
    keys = ["brand_name", "goal", "audience", "tone", "video_about", "video_speakers"]
    if not others_words(brand):
        keys += ["website", "tagline"]
    return {k: brand[k] for k in keys if str((brand or {}).get(k) or "").strip()}


def rules(brand) -> str:
    lines = []
    avoid = avoid_list(brand)
    if avoid:
        lines.append("Never use these words or characters: " + "  ".join(f'"{a}"' for a in avoid))
    else:
        lines.append("Use dashes rarely. A comma or a full stop reads more like a person.")
    if others_words(brand):
        lines += [
            "The speaker is not part of the brand. Say whose words these are, by name if the name is given.",
            "Never suggest that the speaker works with, uses, recommends or endorses the brand.",
            "Do not add the brand's website, products, offers or hashtags.",
        ]
    return "Writing rules:\n" + "\n".join(f"- {line}" for line in lines)


def endorsement_warning(brand) -> str:
    """Shown wherever the posts are approved or downloaded."""
    if not others_words(brand):
        return ""
    who = str(brand.get("video_speakers") or "").strip()
    name = str(brand.get("brand_name") or "").strip() or "your brand"
    text = f"This video features {'someone outside your team' if not who else who}. Posting it as {name} can look like an endorsement, so get permission before you publish."
    if brand.get("end_screen_enabled"):
        text += " The end screen also puts your brand right after their words."
    return text
