# CreatorOS editing rules

The rule book the edit director follows when it turns a raw talk into a short.
It is injected into the director prompt and mirrored as numbers in
`config/editing_style.py`, so the renderer and the quality check enforce the
same limits the director planned against.

## 1. Editorial intent

Every cut answers one question: why should someone stop scrolling here?

- Choose one `goal` per clip: `funny`, `emotional`, `educational`, `hype`, or `story`.
- Choose the `pace` that serves the goal, never the other way round.
  - `funny` and `hype` are `fast`.
  - `educational` is `medium`.
  - `emotional` and `story` are `medium` or `hold`.
- `reason` states the intent in one sentence an editor would say out loud.

## 2. Cold open, no runway

- The clip opens on the strongest line, not on setup, not on a greeting.
- Trim any lead-in silence or half sentence before that line.
- The first spoken word lands within 0.6s of frame one.
- `hook_line` is the exact sentence that must open the cut.

## 3. Dead air and jump cuts

- Remove every silence longer than the pace threshold, keeping a short breath
  so speech never sounds clipped.
  - `fast`: cut silences over 0.22s
  - `medium`: cut silences over 0.36s
  - `hold`: cut silences over 0.85s
- A dramatic pause named in `dramatic_pauses` stays, shortened to about 0.7s.
- Never cut inside a word. Jump cuts only between sentences, never mid-clause.
- A pause inside a sentence is a breath. Shorten it only when it is long and silent.
- Keep the cut rhythm inside the pace band. Too few cuts feels like a raw
  export; too many feels like a glitch.
  - `fast`: 14–34 cuts per minute
  - `medium`: 7–20 cuts per minute
  - `hold`: 2–10 cuts per minute
- A shot shorter than 0.35s is a flicker. Merge it into its neighbour.

## 4. Punch-in zooms

Zooms mark meaning. They are not decoration and they are not constant motion.

- The clip opens at 1.15x and settles to normal over 2.5s. That is automatic.
- Name 1–3 punch-ins on the lines that matter. The renderer adds a few between
  them so nothing stays still longer than about 5s.
- The last punch-in lands on the payoff, the line the clip exists for.
- A punch-in is 1.22x and holds to the end of its sentence, 1.2–3.5s.

## 5. Captions

- Read-in-one-glance cues: 2-4 words, broken at pauses over 0.35s.
- Ordinary words are plain and white. One key word per phrase is large, with a font
  and colour that fit the topic. Not in every phrase.
- A cue holds 0.45–2.1s. Cues never overlap.
- Word-level timings drive cue timing when the transcript has them; otherwise
  spread words evenly across the sentence.
- `emphasize` carries 1–4 punchy words from the hook or payoff. Those words pop.
- Filler words alone never earn a cue: the, a, and, uh, um, like, so, just.
- Captions live in the lower safe area, clear of platform UI.
- The hook title holds for the first 3s, then fades.

## 6. Retention shape

- The payoff arrives before 70% of the clip has played.
- The clip ends on a complete thought. Never mid sentence, never on a filler word.
- The clip opens on a complete sentence, not a continuation like "and then" or "but".
- Cut trailing silence: no more than 0.35s of tail after the last word, unless
  this is a comedy/panel show — then hold 1.5–2s of audience laughter.
- `retention_risk` names the one reason a viewer would drop off, in a sentence.

## 6b. Show type

Comedy / panel (India's Got Latent, roast, live audience):
- Rank laughter and clapping after a punchline as the viral signal.
- Never jump-cut through a laugh. The reaction is the payoff.
- Open on the setup, land the joke, hold the room.

Insight interview (Raj Shamani, business podcast):
- Rank bold claims, numbers, mistakes, and secrets — not crowd noise.
- Open on the strongest sentence and play in order. Never replay a line.
- Fix Hinglish and Indian numbering in captions (lakhs, crores, dhanda).

## 7. Duration by platform

Duration comes from `config/platform_specs.py` and is not negotiable.

| Platform | min | ideal | max |
|---|---|---|---|
| YouTube Shorts | 15s | 55s | 180s |
| Instagram Reels | 12s | 50s | 180s |
| TikTok | 12s | 45s | 180s |

Podcasts and talks: at least 40 finished seconds, around 60 is ideal. A point
without its reason or example is not a clip.

Tighten a window by at most 20% to honour rules 2 and 6, and never below the minimum given for this clip.

## 8. Picture and sound

- Vertical 1080x1920. Crop follows the speaker; do not center-crop a walking subject.
- Dialogue is loud, level, and never clipped. Strip um / uh. Denoise, then compress.
- Grade is a light lift in contrast and saturation, not a filter.

## 8b. Narrative stitch (Producer)

A Short is a story, not a 30-second extract.

- Shape every cut as hook → context → statement → payoff.
- If the strongest line is later in the window, start there.
- Drop rambling middle sentences. Stitch the keepers even when they are not contiguous.
- Jump-cut filler words (`um`, `uh`) and dead air. Never cut inside a word.
- Micro-fade (about 70ms) between stitched beats so the join is a cut, not a glitch.

## 8c. Sketch board, cards and stock footage

- One change at a time. Two visual changes never start within 2.5s of each other.
- Nothing covers the first 3.5s: the face and the title are the hook.
- A spoken number with a unit (90%, 100 crore, 5 years) gets a card automatically.
- When 2-4 things are explained in a row, a chalkboard writes them as they are said.
  Only the speaker's own words and numbers go on it.
- Stock footage is for places, scenes and events. The voice keeps running under it.
- Captions keep one place, 28% up from the bottom. Cards appear above the head, so
  the two never meet. Everything stays off the right 15%.

## 9. Quality gate

A render ships only if it passes `config/editing_style.py QUALITY_RUBRIC`:
correct resolution, duration inside the platform range, an audio track present,
enough caption cues for the length, more than one shot when the plan asked for
jump cuts, and no long silent lead-in. A failed render is re-cut with a safer
plan rather than shipped.
