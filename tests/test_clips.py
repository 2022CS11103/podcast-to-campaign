"""Fast checks for clip picking and cutting. No API key, network or video needed.

    python -m pytest tests -q
"""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.ai import moment_finder as mf
from scripts.ai.clip_ranker import clip_is_complete, pick_clips
from scripts.pipeline.scan_highlights import join_segments
from scripts.pipeline.visual_energy import score_span
from scripts.video.captions import group_cues, output_words, STYLES, write_captions
from scripts.video.cuts import keep_ranges, remap_span, split_at, words_in
from scripts.video.recipe import clean_recipe, default_recipe
from scripts.video.reframe import shot_layout, video_filter
from utils.sentences import conversation_complete, is_question, sentence_units, timed_segments
from utils.show_detect import caption_words


def talk(*lines, start=0.0, step=0.3, gap=0.4):
    """Sentences with evenly timed words."""
    rows, t = [], start
    for line in lines:
        words = []
        for token in line.split():
            words.append({"word": token, "start": round(t, 2), "end": round(t + step - 0.05, 2)})
            t += step
        rows.append({"start": words[0]["start"], "end": words[-1]["end"], "text": line, "words": words})
        t += gap
    return rows


def use_length(monkeypatch, kind):
    from config import clip_length as cl
    monkeypatch.setattr(mf, "clip_length", lambda: {"talk": cl.TALK, "comedy": cl.COMEDY}[kind])


SHOT = [{"start": 0, "end": 999, "layout": "fit"}]
WIDE = {"width": 1920, "height": 1080}


# --- sentences ---------------------------------------------------------------

def test_sentences_are_rebuilt_from_whisper_chunks():
    source = talk("I lost it all.", "Then I laughed.", "Dr. Rao called me.")
    words = [w for s in source for w in s["words"]]
    chunks = [{"start": 0, "end": 1, "text": "x", "words": words[:6]}, {"start": 1, "end": 9, "text": "y", "words": words[6:]}]
    assert [u["text"] for u in sentence_units(chunks)] == [s["text"] for s in source]


def test_overlapping_windows_do_not_lose_or_repeat_words():
    words = [w for s in talk(*["one two three four five six."] * 40) for w in s["words"]]
    first = [{"start": w["start"], "end": w["end"], "text": w["word"], "words": [w]} for w in words if w["end"] < 60]
    second = [{"start": w["start"], "end": w["end"], "text": w["word"], "words": [w]} for w in words if w["start"] > 54]
    joined = [w for s in join_segments(first, second, 54.0) for w in s["words"]]
    assert joined == words


def test_statements_opening_with_when_are_not_questions():
    assert not is_question("When we started, nobody believed us.")
    assert is_question("When did you start")
    rows = timed_segments(talk("When we started, nobody believed us."))
    assert conversation_complete(rows, 0, rows[-1]["end"])


# --- picking moments ---------------------------------------------------------

def test_model_line_numbers_become_exact_sentence_edges(monkeypatch):
    use_length(monkeypatch, "talk")
    units = talk(*["This is a fairly normal sentence with ten words here."] * 40)
    good = {"start_line": 3, "end_line": 20, "scores": {"hook": 9, "completeness": 9}}
    clips = mf.find_moments(units, ask=lambda *_: "```json\n" + json.dumps({"moments": [good, {"start_line": 50, "end_line": 70}]}) + "\n```")
    assert len(clips) == 1  # the invented lines are dropped
    assert (clips[0]["start"], clips[0]["end"]) == (units[3]["start"], units[20]["end"])


def test_sponsor_reads_cannot_win_even_with_perfect_scores():
    perfect = dict.fromkeys(mf.RUBRIC, 10)
    assert mf.rubric_score(perfect, promo=True) < mf.rubric_score(dict.fromkeys(mf.RUBRIC, 7))
    assert mf.PROMO.search("This episode is sponsored by Acme")
    assert not mf.PROMO.search("I could not share the news with my family")


def test_a_dead_opening_is_not_averaged_away():
    flat = dict.fromkeys(mf.RUBRIC, 7)
    assert mf.rubric_score({**flat, "hook": 1}) < mf.rubric_score(flat) - 25


def test_unreadable_reply_raises_so_the_fallback_runs():
    with pytest.raises(ValueError):
        mf.find_moments(talk("Hello there."), ask=lambda *_: "sorry, no")


def test_unwatched_video_reports_no_visual_score():
    rms = [{"t": t / 2, "rms": 500.0, "motion": 0, "scene": 0, "face": 0} for t in range(60)]
    assert score_span(rms, 5, 20)["visual_score"] is None


def clip(i, start, score, text, **extra):
    return {"chunk_id": i, "start": start, "end": start + 30, "overall_score": score, "text": text, **extra}


def test_weak_and_repeated_clips_are_left_out():
    ranked = [
        clip(1, 0, 90, "money vanished overnight supplier warehouse empty"),
        clip(2, 500, 85, "supplier vanished overnight money warehouse empty again"),
        clip(3, 900, 80, "hiring friends birthday fired honest"),
        clip(4, 1300, 20, "weather traffic bridge office chairs"),
    ]
    assert [c["chunk_id"] for c in pick_clips(ranked, 4)] == [1, 3]
    assert len(pick_clips(ranked[3:], 4)) == 1  # never an empty campaign


def test_a_clip_whose_payoff_never_arrives_is_incomplete():
    assert not clip_is_complete({"conversation_complete": True, "payoff_arrives": False})


# --- cutting -----------------------------------------------------------------

def test_every_kept_word_survives_whole():
    segs = talk("I had put, um, every rupee we owned into one order.", "The supplier vanished.", gap=1.5)
    words = words_in(segs, 0, 60)
    ranges = keep_ranges(words, 0, segs[-1]["end"] + 1, "tight")
    for w in words:
        inside = any(a <= w["start"] and w["end"] <= b + 1e-6 for a, b in ranges)
        assert inside == (w["word"] != "um,"), w["word"]
    assert all(a2 >= b1 for (_, b1), (a2, _) in zip(ranges, ranges[1:]))


def test_laughter_in_a_pause_is_not_cut():
    segs = talk("That is the joke.", "Anyway, moving on.", gap=2.0)
    rate = 1000
    audio = np.zeros(int(rate * (segs[-1]["end"] + 1)), dtype=np.float32)
    for w in words_in(segs, 0, 60):
        audio[int(w["start"] * rate):int(w["end"] * rate)] = 0.2
    end = segs[-1]["end"]
    assert len(keep_ranges(words_in(segs, 0, 60), 0, end, "tight", audio=audio, rate=rate)) == 2
    audio[int(segs[0]["end"] * rate):int(segs[1]["start"] * rate)] = 0.25
    assert len(keep_ranges(words_in(segs, 0, 60), 0, end, "tight", audio=audio, rate=rate)) == 1


def test_hand_removed_words_go_and_pieces_land_on_frames():
    segs = talk("Keep this part drop that bit keep the end.")
    words = words_in(segs, 0, 60)
    ranges = keep_ranges(words, 0, 3, "off", removed=[[words[3]["start"], words[5]["end"]]])
    pieces = split_at(ranges, SHOT, fps=30)
    assert len(ranges) == 2
    assert remap_span(words[4]["start"], words[4]["end"], pieces) == (None, None)
    for p in pieces:
        assert (p["src_end"] - p["src_start"]) * 30 == pytest.approx(p["frames"], abs=0.01)


# --- captions and framing ----------------------------------------------------

def test_captions_follow_the_cut_and_keep_text_safe(tmp_path):
    segs = talk("Wait {what} happened.", "Then silence.", gap=2.0)
    words = words_in(segs, 0, 60)
    pieces = split_at(keep_ranges(words, 0, segs[-1]["end"], "tight"), SHOT)
    rows = output_words(words, pieces, {f"{words[2]['start']:.2f}": "changed."})
    assert rows[2]["text"] == "changed."
    assert rows[3]["start"] - rows[2]["end"] < 0.3  # the pause is gone from the captions too
    write_captions(rows, pieces, tmp_path / "c.ass", title="Bad {\\an1} title")
    body = (tmp_path / "c.ass").read_text(encoding="utf-8")
    assert "{WHAT}" not in body and "\\an1" not in body
    assert (tmp_path / "c.srt").read_text(encoding="utf-8").startswith("1\n00:00:00,")


def test_caption_groups_break_at_punctuation():
    rows = [{"text": t, "start": i * 0.3, "end": i * 0.3 + 0.25} for i, t in enumerate("No. I did it".split())]
    assert [len(c) for c in group_cues(rows, STYLES["bold"])] == [1, 3]


def test_lack_is_only_lakh_after_a_number():
    show = {"id": "interview"}
    assert caption_words(["a", "lack", "of", "sleep"], show) == ["a", "lack", "of", "sleep"]
    assert caption_words(["50", "lack"], show) == ["50", "lakh"]


def faces(*centres, n=9):
    return [{"t": i / 3, "boxes": [[x, 0.35, 0.1, 0.2] for x in centres]} for i in range(n)]


@pytest.mark.parametrize("centres,layout", [((0.5,), "follow"), ((0.2, 0.8), "split"), ((0.45, 0.6), "follow"), ((), "fit")])
def test_layout_matches_who_is_on_screen(centres, layout):
    assert shot_layout(faces(*centres), WIDE)["layout"] == layout


def test_crops_stay_inside_the_frame():
    import re
    for centres in ((0.02,), (0.98,), (0.05, 0.95)):
        for x_frac in (faces(*centres),):
            shot = shot_layout(x_frac, WIDE)
            graph = video_filter(shot, WIDE, 0, 3, 1.28)
            for w, h, x, y in re.findall(r"crop=(\d+):(\d+):(?:x=')?([\d.]+)'?:(?:y=)?([\d.]+)", graph):
                assert float(x) + int(w) <= 1921 and float(y) + int(h) <= 1081


# --- edits from the browser --------------------------------------------------

def test_bad_edits_are_refused_with_a_reason():
    base = default_recipe({"start": 10, "end": 40, "hook": "Hi"})
    assert clean_recipe({"end": 35, "layout": "split"}, base)["layout"] == "split"
    for bad in ({"end": 11}, {"start": "abc"}, {"layout": "../x"}, {"removed": [[1]]}, {"start": float("nan")}):
        with pytest.raises(ValueError):
            clean_recipe(bad, base)


# --- understanding the whole episode -----------------------------------------

def test_episode_map_turns_lines_into_times_and_drops_invented_ones():
    from scripts.ai import episode_map as em
    units = talk(*["A plain sentence sits here."] * 10)
    data = em.clean_map({
        "title": "T", "summary": "S", "show_type": "podcast", "speakers": "nobody", "ideas": ["x", 4],
        "chapters": [{"start_line": 5, "title": "Two", "potential": 99}, {"start_line": 1, "title": "One"}, {"start_line": 77, "title": "Fake"}],
        "peaks": [{"line": 6, "why": "w"}, {"line": -3}],
    }, units)
    assert [c["title"] for c in data["chapters"]] == ["One", "Two"]
    assert data["chapters"][0]["start"] == units[0]["start"]
    assert data["chapters"][0]["end"] == units[4]["end"] and data["chapters"][1]["potential"] == 10
    assert data["show_type"] is None and data["speakers"] == [] and data["ideas"] == ["x"]
    assert [p["at"] for p in data["peaks"]] == [units[6]["start"]]
    text = em.context_for(data, units[5]["start"], units[9]["end"])
    assert "Two" in text and "One:" not in text


def test_the_creators_brief_reorders_but_cannot_rescue():
    good, bad = dict.fromkeys(mf.RUBRIC, 7), dict.fromkeys(mf.RUBRIC, 3)
    assert mf.rubric_score({**good, "brief": 10}, focused=True) > mf.rubric_score({**good, "brief": 2}, focused=True)
    assert mf.rubric_score({**bad, "brief": 10}, focused=True) < 48
    assert mf.rubric_score({**good, "brief": 10}) == mf.rubric_score(good)


# --- creator answers and speed -----------------------------------------------

def test_marked_times_are_read_and_shifted_for_trimmed_videos(monkeypatch, tmp_path):
    from scripts.ai import episode_map as em
    monkeypatch.setattr(em, "load_brand", lambda: {"known_moments": "12:40 first job\n1:05:20 prediction, ratio 3:2, 0:30"})
    monkeypatch.setattr(em, "PROJECT_ROOT", tmp_path)
    assert em.known_times() == [30.0, 760.0, 3920.0]
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "state.json").write_text('{"source_timespan": {"start": 600, "end": null}}')
    assert em.known_times() == [160.0, 3320.0]


def test_backup_transcriber_splits_long_audio_and_keeps_times(monkeypatch, tmp_path):
    import wave
    from scripts.pipeline import transcribe_backend as tb
    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(1000)
        w.writeframes(b"\0\0" * 1000 * 200)
    monkeypatch.setattr(tb, "_gemini_piece", lambda p, d: [{"start": 1.0, "end": 999.0, "text": f"{d:.0f}"}])
    rows = tb._gemini_transcribe(path, 200)
    assert [(r["start"], r["end"], r["text"]) for r in rows] == [(1, 60, "60"), (61, 120, "60"), (121, 200, "80")]
    assert list(tmp_path.iterdir()) == [path]


def test_whisper_falls_back_when_batching_breaks(monkeypatch):
    import types
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(
        WhisperModel=object, BatchedInferencePipeline=lambda model: Broken()))
    from scripts.pipeline import whisper_worker as ww

    class Broken:
        def transcribe(self, *a, **k):
            raise RuntimeError("no batching")

    class Model:
        def transcribe(self, wav, **k):
            assert "batch_size" not in k
            word = types.SimpleNamespace(word=" hi", start=0.1, end=0.4)
            return iter([types.SimpleNamespace(text=" hi", start=0, end=1, words=[word])]), types.SimpleNamespace(language="en", language_probability=0.9)

    for _ in range(2):
        assert ww.transcribe_wav(Model(), "x.wav", True)[0]["words"][0]["word"] == "hi"


# --- the funnel --------------------------------------------------------------

def test_youtube_captions_become_lines_and_skip_translations():
    from scripts.pipeline import source_hints as sh
    track = [{"ext": "vtt", "url": "no"}, {"ext": "json3", "url": "yes"}]
    assert sh._caption_url({"language": "hi", "automatic_captions": {"en": track, "hi-orig": track}}) == "yes"
    assert sh._caption_url({"language": "hi", "automatic_captions": {"en": track}}) is None
    words = [{"utf8": f" w{i}", "tOffsetMs": i * 500} for i in range(60)]
    lines = sh.parse_captions({"events": [{"tStartMs": 1000, "dDurationMs": 30000, "segs": words}, {"tStartMs": 9000, "segs": [{"utf8": "\n"}]}, {"tStartMs": 5, "segs": [{"utf8": "[Music]"}]}]})
    assert lines[0]["start"] == 1.0 and len(lines) == 3
    assert " ".join(l["text"] for l in lines).split() == [f"w{i}" for i in range(60)]
    assert all(a["end"] <= b["start"] + 0.01 for a, b in zip(lines, lines[1:]))


def test_hints_shift_for_a_trimmed_download_and_ignore_other_videos(tmp_path):
    from scripts.pipeline import source_hints as sh
    video = tmp_path / "video.mp4"
    video.write_bytes(b"one")
    found = {"heatmap": [[0, 10, 1], [600, 610, 0.9]], "chapters": [], "title": "",
             "captions": [{"start": float(t), "end": t + 10.0, "text": "x"} for t in range(0, 900, 10)]}
    sh.save(video, found, 300, 900)
    data = sh.load(video, 600)
    assert data["captions"][0]["start"] == 0 and data["heatmap"] == [[300, 310, 0.9]]
    assert sh.load(video, 5000)["captions"] == []  # captions that end early are not trusted
    video.write_bytes(b"another video")
    assert sh.load(video, 600)["captions"] == []


def test_replayed_peaks_skip_the_opening():
    from scripts.pipeline.source_hints import replayed_peaks
    heat = [[i * 20, i * 20 + 20, 1.0 if i < 2 else 0.9 if i == 30 else 0.3] for i in range(50)]
    assert replayed_peaks(heat) == [(600, 620)]


def test_candidates_come_best_first_and_always_include_marked_times(monkeypatch):
    from scripts.pipeline import scan_highlights as scan
    monkeypatch.setattr(scan, "known_times", lambda: [1000.0])
    rows = [{"start": 50, "end": 90, "potential": 5}, {"start": 7000, "end": 7040, "potential": 9}, {"start": 7005, "end": 7050, "potential": 8}]
    out = scan.candidate_windows({"candidates": rows}, 10, 10800)
    assert [round(w["potential"]) for w in out] == [10, 9, 5]
    assert out[1]["start"] <= 6975 and out[1]["end"] >= 7065
    last, = scan.candidate_windows({"candidates": [{"start": 10770, "end": 10795, "potential": 9}]}, 1, 10800)[1:] or \
        [w for w in scan.candidate_windows({"candidates": [{"start": 10770, "end": 10795, "potential": 9}]}, 5, 10800) if w["end"] > 10700]
    assert last["end"] == 10800 and last["end"] - last["start"] >= 80


# --- smart router ------------------------------------------------------------

def loudness(seconds, spikes=()):
    rng = np.random.default_rng(1)
    rows = [{"t": round(i * 0.4, 2), "rms": 500 + float(rng.normal(0, 25))} for i in range(int(seconds / 0.4))]
    for at in spikes:
        for i in range(int(at / 0.4), int((at + 6) / 0.4)):
            rows[i]["rms"] = 2600.0
    return rows


def test_comedy_goes_to_the_loud_parts_of_three_hours():
    from scripts.pipeline.hotspots import find_slices
    spikes = [2000, 5400, 9800]
    out = find_slices(10800, loudness(10800, spikes), "comedy")
    first = out[:3]
    assert all(any(s["start"] + 60 < t < s["end"] - 60 for s in first) for t in spikes)
    assert len(out) <= 10


def test_podcast_skips_the_intro_and_starts_late():
    from scripts.pipeline.hotspots import find_slices
    out = find_slices(10800, loudness(10800), "interview")
    assert 8 <= len(out) <= 10
    assert all(s["start"] >= 360 for s in out)
    assert out[0]["start"] > 9000 and 4000 < out[1]["start"] < 9000
    assert len({int((s["start"] - 360) // 1730) for s in out[:6]}) >= 5  # spread over the whole talk


def test_marked_and_replayed_parts_are_checked_first():
    from scripts.pipeline.hotspots import find_slices
    out = find_slices(10800, loudness(10800), "auto", replayed=[(7000, 7020)], known=[100])
    assert out[0]["start"] <= 100 <= out[0]["end"] and out[1]["start"] < 7000 < out[1]["end"]
    assert find_slices(1600, [], "interview")  # silence or unreadable audio still gives slices


# --- things that used to hang or fail silently -------------------------------

def silent_wav(path, seconds=1):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\0\1" * 16000 * seconds)
    return path


def test_whisper_gets_samples_not_a_file_path(tmp_path):
    from scripts.pipeline import whisper_worker as ww
    audio = ww.read_audio(silent_wav(tmp_path / "a.wav", 2))
    assert audio.dtype == np.float32 and len(audio) == 32000
    assert ww.read_audio("missing.wav") == "missing.wav"


def test_a_stuck_whisper_is_stopped(tmp_path):
    import subprocess, time
    from scripts.pipeline import transcribe_backend as tb
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.PIPE, text=True)
    t0 = time.time()
    with pytest.raises(RuntimeError, match="no answer"):
        tb._read_reply(proc, 0.5)
    assert time.time() - t0 < 5 and proc.wait(5) is not None


def test_gemini_gives_up_on_repeated_timeouts(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    from utils import gemini_clients as gc
    calls = []

    class Models:
        def generate_content(self, **k):
            calls.append(1)
            raise TimeoutError("The read operation timed out")
    monkeypatch.setattr(gc, "get_client", lambda: type("C", (), {"models": Models()})())
    monkeypatch.setattr(gc.time, "sleep", lambda s: None)
    with pytest.raises(TimeoutError):
        gc.generate_content("hi")
    assert len(calls) == 2


# --- length ------------------------------------------------------------------

def test_a_short_podcast_pick_grows_to_a_full_thought(monkeypatch):
    use_length(monkeypatch, "talk")
    line = "This is a fairly normal sentence with ten words here."
    units = talk(*[line] * 14, "So what happened after that?", *[line] * 20)
    clip, = mf.moments_to_clips([{"start_line": 10, "end_line": 12, "scores": {"hook": 8, "completeness": 8}}], units)
    assert clip["duration_seconds"] >= 46
    assert clip["start"] == units[10]["start"]  # the hook stays the first line
    assert not clip["text"].endswith("?")
    use_length(monkeypatch, "comedy")
    clip, = mf.moments_to_clips([{"start_line": 6, "end_line": 11, "scores": {}}], units)
    assert clip["duration_seconds"] < 30


def test_trimming_pauses_never_takes_a_talk_below_forty(monkeypatch, tmp_path):
    from config.clip_length import TALK
    from scripts.video import edit_executor as ex
    monkeypatch.setattr(ex, "clip_length", lambda: TALK)
    segs = talk(*["Ten words are spoken here in this one plain sentence."] * 12, gap=1.0)
    end = segs[-1]["end"]
    recipe = {"start": 0.0, "end": end, "cut_level": "tight", "removed": [], "drop_fillers": True}
    kept = ex.keep_minimum("x", recipe, segs, {"has_audio": False})
    assert end > 46 and kept["cut_level"] != "tight"
    total = sum(b - a for a, b in keep_ranges(words_in(segs, 0, end), 0, end, kept["cut_level"]))
    assert total >= 40
