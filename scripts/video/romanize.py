"""Hindi captions in English letters: भाई ये गलत है -> bhai ye galat hai.

Gemini spells the words once per campaign, because people write Hinglish by
habit and not by rule. The rules here cover anything it missed or a day when
it is unavailable.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MAP_FILE = PROJECT_ROOT / "output" / "roman_words.json"

# Devanagari, the other Indian scripts, and the Arabic script Whisper sometimes picks for Hindi.
FOREIGN = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u0900-\u0dff]")

COMMON = dict(pair.split(":") for pair in """
है:hai हैं:hain हूँ:hoon हूं:hoon में:mein मैं:main नहीं:nahi नही:nahi ये:ye यह:yeh वो:woh वह:woh
क्या:kya क्यों:kyun क्यूं:kyun और:aur तो:toh को:ko के:ke की:ki का:ka से:se पे:pe पर:par ने:ne भी:bhi ही:hi
हाँ:haan हां:haan ना:na था:tha थी:thi थे:the हो:ho हम:hum तुम:tum आप:aap मुझे:mujhe मेरा:mera मेरी:meri मेरे:mere
भाई:bhai यार:yaar पैसा:paisa पैसे:paise रुपये:rupaye रुपए:rupaye करोड़:crore करोड:crore लाख:lakh हजार:hazaar
हज़ार:hazaar साल:saal दिन:din काम:kaam बात:baat बहुत:bahut अच्छा:accha अच्छी:acchi लोग:log लोगों:logon
सब:sab कुछ:kuch कोई:koi जो:jo जब:jab तब:tab अब:ab यहाँ:yahan यहां:yahan वहाँ:wahan वहां:wahan कहाँ:kahan कहां:kahan
कैसे:kaise ऐसे:aise ऐसा:aisa लेकिन:lekin मगर:magar अगर:agar फिर:phir सिर्फ:sirf सिर्फ़:sirf ज़्यादा:zyada ज्यादा:zyada
ज़िंदगी:zindagi जिंदगी:zindagi दुनिया:duniya खुद:khud ख़ुद:khud गलती:galti ग़लती:galti गलत:galat ग़लत:galat
मतलब:matlab वाला:wala वाले:wale वाली:wali एक:ek दो:do तीन:teen चार:chaar पांच:paanch पाँच:paanch दस:das सौ:sau
बिज़नेस:business बिजनेस:business वीडियो:video स्टार्टअप:startup कंपनी:company प्रॉब्लम:problem लाइफ:life टाइम:time फोन:phone मनी:money
प्रतिशत:percent मैंने:maine मैने:maine तुम्हारा:tumhara हमारा:hamara इसलिए:isliye क्योंकि:kyunki
""".split())

CONSONANTS = dict(pair.split(":") for pair in """
क:k ख:kh ग:g घ:gh ङ:n च:ch छ:chh ज:j झ:jh ञ:n ट:t ठ:th ड:d ढ:dh ण:n त:t थ:th द:d ध:dh न:n प:p फ:ph ब:b भ:bh
म:m य:y र:r ल:l ळ:l व:v श:sh ष:sh स:s ह:h क़:q ख़:kh ग़:g ज़:z ड़:d ढ़:dh फ़:f य़:y
""".split())
NUKTA = {"क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f", "य": "y"}
VOWELS = dict(zip("अआइईउऊऋएऐओऔऑऍ", "a aa i ee u oo ri e ai o au o e".split()))
SIGNS = dict(zip("ािीुूृेैोौॉॅ", "aa i ee u oo ri e ai o au o e".split()))


def _devanagari(word):
    """One word by rule: read syllables, then drop the 'a' that nobody says."""
    units = []  # [consonants, vowel, vowel is the unwritten one, nasal]
    i = 0
    while i < len(word):
        c = word[i]
        if c in CONSONANTS:
            sound = CONSONANTS[c]
            if i + 1 < len(word) and word[i + 1] == "\u093c":
                sound = NUKTA.get(c, sound)
                i += 1
            if units and units[-1][1] is None:
                units[-1][0] += sound
                units[-1][1], units[-1][2] = "a", True
            else:
                units.append([sound, "a", True, ""])
        elif c in VOWELS:
            units.append(["", VOWELS[c], False, ""])
        elif c in SIGNS and units:
            units[-1][1], units[-1][2] = SIGNS[c], False
        elif c == "\u094d" and units:
            units[-1][1] = None
        elif c in "\u0902\u0901" and units:
            units[-1][3] = "n"
        elif c == "\u0903" and units:
            units[-1][3] = "h"
        elif "\u0966" <= c <= "\u096f":
            units.append([str(ord(c) - 0x0966), "", False, ""])
        elif c not in "\u200c\u200d\u093c":
            units.append([c, "", False, ""])
        i += 1
    n = len(units)
    if n > 1 and units[-1][2] and not units[-1][3]:
        units[-1][1] = ""
    for k in range(n - 2, 0, -1):
        # "galati" is said "galti": an unwritten a between two voiced syllables goes.
        if units[k][2] and not units[k][3] and units[k + 1][1] and units[k - 1][1] and units[k][0]:
            units[k][1] = ""
    spoken = sum(1 for u in units if u[1])
    out = ""
    for k, (sound, vowel, _, nasal) in enumerate(units):
        vowel = vowel or ""
        last = k == n - 1
        if vowel in ("aa", "ee", "oo") and (last or spoken > 1):
            # kaam and theek, but mera and zindagi.
            vowel = {"aa": "a", "ee": "i", "oo": "u"}[vowel]
        out += sound + vowel + nasal
    return out


def load_map():
    try:
        data = json.loads(MAP_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def romanize(text, spelled=None):
    """Text with every non-English word spelled in English letters where possible."""
    text = str(text or "")
    if not FOREIGN.search(text):
        return text
    spelled = load_map() if spelled is None else spelled

    def one(match):
        word = match[0]
        if word in COMMON:
            return COMMON[word]
        if spelled.get(word):
            return spelled[word]
        return _devanagari(word) if re.fullmatch(r"[\u0900-\u0963\u0966-\u097f\u200c\u200d]+", word) else word

    return re.sub(r"[\u0600-\u06ff\u0750-\u077f\u0900-\u0963\u0966-\u0dff\u200c\u200d]+", one, text).replace("\u0964", ".")


def spell_words(lines, ask):
    """Ask the AI once how people type these words, and remember it for every render."""
    known = load_map()
    words = []
    for line in lines:
        for word in re.findall(r"[\u0600-\u06ff\u0750-\u077f\u0900-\u0963\u0966-\u0dff\u200c\u200d]+", line or ""):
            if word not in COMMON and word not in known and word not in words:
                words.append(word)
    words = words[:700]
    if not words:
        return known
    prompt = (
        "Spell each word in English letters the way young Indians type Hinglish on Instagram "
        "(भाई = bhai, गलत = galat). English words written in another script go back to normal English "
        "spelling (बिज़नेस = business). Do not translate. Return ONLY a JSON object that maps every "
        "given word to its spelling.\n\n" + json.dumps(words, ensure_ascii=False)
    )
    try:
        raw = re.sub(r"^```(?:json)?|```$", "", (ask(prompt) or "").strip(), flags=re.M).strip()
        data = json.loads(raw)
        for word in words:
            value = data.get(word)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9' .%-]{1,40}", value.strip()):
                known[word] = value.strip()
        MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
        MAP_FILE.write_text(json.dumps(known, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:  # spelling by rule still works
        print(f"   Hinglish spelling by rule ({type(exc).__name__})", flush=True)
    return known
