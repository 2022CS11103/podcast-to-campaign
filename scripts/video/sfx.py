"""Sound effects and background music, mixed in numpy under the voice.

The effects are synthesised here, so there is nothing to license. Music is
only ever a file the creator put in assets/music.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from config.effects import MOODS, MUSIC_PAUSE_DB, MUSIC_TALK_DB, SFX_DB

MUSIC_DIR = Path(__file__).resolve().parent.parent.parent / "assets" / "music"
MUSIC_TYPES = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def _gain(db):
    return 10 ** (db / 20)


def _loudest(samples, rate):
    hop = max(1, int(rate * 0.05))
    power = np.square(samples.reshape(len(samples), -1)).mean(axis=1)
    return max(np.sqrt(power[i:i + hop].mean()) for i in range(0, len(power), hop))


def make_sound(kind, rate):
    """Mono samples at the loudness set for this kind of sound."""
    noise = np.random.default_rng(7)
    if kind == "whoosh":
        t = np.arange(int(rate * 0.42)) / rate
        raw = noise.standard_normal(len(t))
        # A one-pole low-pass whose cutoff rises then falls: air moving past.
        cutoff = 500 + 5200 * np.sin(np.pi * t / t[-1]) ** 2
        k, out, y = 1 - np.exp(-2 * np.pi * cutoff / rate), np.empty(len(t)), 0.0
        for i in range(len(t)):
            y += k[i] * (raw[i] - y)
            out[i] = y
        sound = out * np.sin(np.pi * t / t[-1]) ** 2
    elif kind == "pop":
        t = np.arange(int(rate * 0.11)) / rate
        sweep = 2 * np.pi * np.cumsum(420 + 700 * np.exp(-t * 45)) / rate
        sound = np.sin(sweep) * np.exp(-t * 38) * np.minimum(1, t * 900)
    elif kind == "bass":
        t = np.arange(int(rate * 0.9)) / rate
        sweep = 2 * np.pi * np.cumsum(42 + 70 * np.exp(-t * 9)) / rate
        # The soft clip adds overtones, or a phone speaker plays nothing at all.
        sound = np.tanh(2.2 * np.sin(sweep)) * np.exp(-t * 4.2) * np.minimum(1, t * 400)
    elif kind == "chalk":
        t = np.arange(int(rate * 0.8)) / rate
        raw = noise.standard_normal(len(t))
        # Thin hiss in short strokes, the way a hand writes.
        hiss = np.convolve(raw, [0.25, -0.5, 0.25], mode="same")
        strokes = np.interp(t, np.linspace(0, t[-1], 12), noise.uniform(0.1, 1, 12))
        sound = hiss * strokes * np.minimum(1, t * 30) * np.minimum(1, (t[-1] - t) * 12)
    else:
        raise ValueError(kind)
    sound[-64:] *= np.linspace(1, 0, 64)
    return (sound * _gain(SFX_DB[kind]) / _loudest(sound, rate)).astype(np.float32)


def find_track(goal, seed=0):
    """A track from the mood's folder, else any loose file in assets/music."""
    for folder in (MUSIC_DIR / MOODS.get(goal, "focus"), MUSIC_DIR):
        if folder.is_dir():
            files = sorted(f for f in folder.iterdir() if f.suffix.lower() in MUSIC_TYPES)
            if files:
                return files[int(seed) % len(files)]
    return None


def has_music():
    return MUSIC_DIR.is_dir() and any(f.suffix.lower() in MUSIC_TYPES for f in MUSIC_DIR.rglob("*"))


def duck(size, rate, talking, silences=()):
    """Gain per sample: low under speech, up in the gaps, out in a dramatic pause."""
    step = rate // 100
    gain = np.full(size // step + 2, _gain(MUSIC_PAUSE_DB))
    for a, b in talking:
        # Gaps under 0.4 s are part of the sentence; pumping there is distracting.
        gain[max(0, int((a - 0.2) * 100)):int((b + 0.2) * 100) + 1] = _gain(MUSIC_TALK_DB)
    for a, b in silences:
        gain[max(0, int(a * 100)):int(b * 100) + 1] = 0.0
    kernel = np.hanning(27)
    gain = np.convolve(np.pad(gain, 13, mode="edge"), kernel / kernel.sum(), mode="valid")
    return np.interp(np.arange(size) / step, np.arange(len(gain)), gain).astype(np.float32)


def build_bed(size, rate, sounds, music=None, talking=(), silences=()):
    """Stereo track of everything except the voice. `sounds` is [(kind, seconds)]."""
    bed = np.zeros((size, 2), dtype=np.float32)
    if music is not None and len(music) > rate:
        level = np.sqrt(np.mean(np.square(music))) or 1.0
        looped = np.resize(music, (size, 2)) / level
        fade = np.minimum(1, np.minimum(np.arange(size), np.arange(size)[::-1]) / (rate * 0.6))
        bed += looped * (duck(size, rate, talking, silences) * fade)[:, None].astype(np.float32)
    made = {}
    for kind, at in sounds:
        if kind not in made:
            made[kind] = make_sound(kind, rate)
        # A whoosh peaks in its middle, so start it early to land on the change.
        begin = max(0, int((at - (0.2 if kind == "whoosh" else 0.0)) * rate))
        chunk = made[kind][: max(0, size - begin)]
        bed[begin:begin + len(chunk)] += chunk[:, None]
    return bed
