"""How long a clip should be, decided in one place.

A joke lands in twenty seconds. A podcast answer needs its setup, the point and
the reason, so talks never go below 40 finished seconds. `shortest` is a little
higher than that because trimming pauses takes a few seconds away.
"""

from __future__ import annotations

from dataclasses import dataclass

from config.show_style import load_resolved
from utils.brand_settings import load_brand


@dataclass(frozen=True)
class ClipLength:
    shortest: float  # when picking from the source
    ideal: float
    longest: float
    finished: float  # the final video never goes below this if speech allows


TALK = ClipLength(46, 60, 90, 40)
COMEDY = ClipLength(15, 35, 60, 12)
CHOSEN = {
    "short": ClipLength(15, 25, 32, 12),
    "medium": ClipLength(30, 40, 50, 26),
    "long": ClipLength(60, 80, 120, 55),
}


def clip_length() -> ClipLength:
    chosen = CHOSEN.get(str(load_brand().get("clip_length") or "any"))
    if chosen:
        return chosen
    return COMEDY if load_resolved().get("id") == "comedy" else TALK
