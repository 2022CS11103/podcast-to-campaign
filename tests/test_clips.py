"""Fast checks for clip picking and cutting. No API key, network or video needed.

    python -m pytest tests -q
"""

import json
import re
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


# --- retention effects -----------------------------------------------------

from scripts.video import broll, sfx  # noqa: E402
from scripts.video import romanize as romanize_module  # noqa: E402
from scripts.video.board import render_board  # noqa: E402
from scripts.video.captions import SAFE_WIDTH, card_box, phrase_cues, place_words, power_words  # noqa: E402
from scripts.video.effects import board_items, find_stats, plan_effects, summary, zooms_from  # noqa: E402
from scripts.video.recipe import clean_recipe, default_recipe  # noqa: E402
from scripts.video.reframe import probe  # noqa: E402
from scripts.video.romanize import romanize, spell_words  # noqa: E402


def spoken(text, start=0.0, step=0.4):
    return [{"word": w, "start": round(start + i * step, 2), "end": round(start + i * step + 0.3, 2),
             "estimated": False} for i, w in enumerate(text.split())]


def base_recipe(**extra):
    return {**default_recipe({"start": 0, "end": 60, "hook": "x"}), **extra}


def test_stats_need_a_unit_and_are_not_dates():
    def found(text):
        return [f"{s['value']} {s['label']}".strip() for s in find_stats(spoken(text))]

    assert found("we made 100 crore in 5 years") == ["100 CRORE", "5 YEARS"]
    assert found("about 90 percent fail and 40% quit") == ["90%", "40%"]
    assert found("it cost $40,000 total") == ["$40,000"]
    assert found("two people met in 2019 one day") == []


def test_effects_never_collide_and_never_leave_a_long_gap():
    text = " ".join(["we built a rocket startup and lost 90 percent of the money in 5 years."] * 11)
    words = spoken(text)
    end = words[-1]["end"] + 0.3
    plan = {"payoff_at": 40, "punch_ins": [{"at_src": 20}, {"at_src": 20.5}, {"at_src": 41}],
            "board": {"items": [{"at_src": 12, "head": "rocket", "text": "startup", "icon": "launch"},
                                {"at_src": 16, "head": "90 percent", "text": "money gone", "icon": "../../etc"}]},
            "broll": [{"at_src": 30, "query": "city street"}]}
    events = plan_effects(base_recipe(), plan, words, [(0, 25), (25.4, end)], broll_ready=True)
    assert {"punch", "stat", "board", "broll"} <= {e["type"] for e in events}
    for a, b in zip(events, events[1:]):
        assert b["at"] - a["at"] >= 2.5 and b["at"] >= a["at"] + a["seconds"]
        assert b["at"] - max(a["at"], a["at"] + a["seconds"] - 2) <= 6.5
    assert events[0]["at"] >= 3.5
    assert [p["icon"] for e in events if e["type"] == "board" for p in e["items"]] == ["launch", ""]
    assert plan_effects(base_recipe(effects="off"), plan, words, [(0, end)]) == []
    assert not any(e["type"] == "broll" for e in plan_effects(base_recipe(), plan, words, [(0, end)]))


def test_hiding_an_effect_leaves_the_others_where_they_were():
    words = spoken(" ".join(["we lost 90 percent of the money that night."] * 14))
    ranges = [(0, words[-1]["end"] + 0.3)]
    before = plan_effects(base_recipe(), {}, words, ranges)
    gone = before[1]["id"]
    after = plan_effects(base_recipe(hidden=[gone]), {}, words, ranges)
    assert [e["id"] for e in after] == [e["id"] for e in before]
    assert [e["id"] for e in after if e["hidden"]] == [gone]
    assert summary(after)[1]["hidden"] is True
    punches = [e for e in after if e["type"] == "punch" and not e["hidden"]]
    assert len(zooms_from(after, ranges, 1.1)) == len(punches)


def test_bad_director_values_do_not_break_the_plan():
    plan = {"payoff_at": "soon", "punch_ins": [{"at_src": None}, 4], "board": "x",
            "broll": [{"at_src": 9, "query": "http://a.b/?q=1"}], "dramatic_pauses": ["z", float("nan")]}
    words = spoken("nothing special is said here at all " * 8)
    assert isinstance(plan_effects(base_recipe(), plan, words, [(0, words[-1]["end"])], True), list)


def test_dramatic_pause_is_shortened_not_removed():
    words = spoken("and then I said") + spoken("you are fired", start=3.5)
    plain = keep_ranges(words, 0, 5)
    held = keep_ranges(words, 0, 5, hold=[2.4])
    length = lambda rs: sum(b - a for a, b in rs)  # noqa: E731
    assert 0.3 < length(held) - length(plain) < 0.7


def test_old_edit_loads_and_bad_effect_values_are_refused():
    base = base_recipe()
    old = {k: v for k, v in base.items() if k not in ("effects", "graphics", "broll", "sfx", "music", "hidden")}
    assert clean_recipe(old, base)["effects"] == "full"
    made = clean_recipe({**base, "hidden": ["punch:12.40", "x; rm", 4]}, base)
    assert made["hidden"] == ["punch:12.40"]
    with pytest.raises(ValueError):
        clean_recipe({**base, "effects": "max"}, base)


def test_sound_levels_and_ducking():
    rate = 48000
    for kind, db in (("whoosh", -20), ("pop", -18), ("bass", -16)):
        assert abs(20 * np.log10(sfx._loudest(sfx.make_sound(kind, rate), rate)) - db) < 0.1
    gain = 20 * np.log10(np.maximum(sfx.duck(rate * 10, rate, [(0, 3), (6, 10)], [(4.4, 5.0)]), 1e-6))
    assert abs(gain[rate * 1] + 28) < 0.5 and abs(gain[int(rate * 3.8)] + 18) < 0.5
    assert gain[int(rate * 4.7)] < -60


def as_rows(text, start=0.0, step=0.4):
    return [{"text": w["word"], "start": w["start"], "end": w["end"]} for w in spoken(text, start, step)]


def test_phrases_are_two_to_four_words_and_break_at_a_pause():
    style = STYLES["kinetic"]
    cues = phrase_cues(as_rows("we lost all of it that night") + as_rows("then I called my father", start=3.5), style)
    text = [" ".join(r["text"] for r in cue) for cue in cues]
    assert all(2 <= len(cue) <= 4 for cue in cues)
    assert not any("night then" in t for t in text)
    joined = [" ".join(r["text"] for r in c) for c in phrase_cues(as_rows("ek company ne 100 crore kamaye the"), style)]
    assert any("100 crore" in t for t in joined)


def test_numbers_and_strong_words_are_marked():
    cues = phrase_cues(as_rows("I lost forty thousand dollars and it was a very bad galti for me"), STYLES["kinetic"])
    named = {cues[n][i]["text"]: kind for (n, i), kind in power_words(cues, []).items()}
    assert named == {"forty": "number", "thousand": "number", "dollars": "number", "galti": "bad"}


def test_one_word_is_lit_at_every_moment_of_a_phrase(tmp_path):
    pieces = [{"src_start": 0, "src_end": 6, "shot": {"layout": "follow"}}]
    # The gap between the two phrases is 0.4 s: held on screen, never blank.
    rows = as_rows("this is the plan") + as_rows("nobody told you", start=1.9)
    write_captions(rows, pieces, tmp_path / "c.ass", style="kinetic", accent="#FACC15")
    front = [line for line in (tmp_path / "c.ass").read_text(encoding="utf-8").splitlines() if line.startswith("Dialogue: 5")]
    assert len(front) == 7
    lit = [tuple(map(int, re.search(r"\\t\((\d+),\d+,\\1c&H15CCFA&\)", line).groups())) for line in front[:4]]
    assert [t for t, in lit] == [0, 400, 800, 1200]
    off = [int(re.search(r"\\t\((\d+),\d+,\\1c&HFFFFFF&\)", line)[1]) for line in front[:3]]
    assert off == [400, 800, 1200]
    assert front[0].split(",")[2] == front[4].split(",")[1]
    assert all("fscx112" in line for line in front)


def test_words_stay_inside_the_safe_width_even_when_long():
    cue = as_rows("internationalisation responsibility")
    for word in place_words(cue, {(0, 0): "key"}, 0, STYLES["kinetic"], 2, 1378):
        half = word["width"] * 1.12 / 2
        assert word["x"] - half >= 540 - SAFE_WIDTH / 2 - 1 and word["x"] + half <= 1080 * 0.85 + 1
        assert 1920 * 0.55 < word["y"] < 1920 * 0.75


def test_hindi_is_written_in_english_letters_and_stutter_is_shown_once(monkeypatch):
    assert romanize("भाई ये गलत है", {}) == "bhai ye galat hai"
    assert romanize("90% करोड़, सपना", {"सपना": "sapna"}) == "90% crore, sapna"
    assert romanize("Already English", {}) == "Already English"
    pieces = [{"src_start": 0, "src_end": 9}]
    rows = output_words(spoken("umm मैं मैं dheere dheere चला"), pieces, {"1.60": "Dheere!"})
    assert [r["text"] for r in rows] == ["main", "dheere", "Dheere!", "chala"]
    # The repeated word's time is kept, so the next word still lands on the voice.
    assert rows[0]["end"] == pytest.approx(1.1) and rows[1]["start"] == pytest.approx(1.2)
    assert output_words(spoken("गलत"), pieces, roman=False)[0]["text"] == "गलत"


def test_ai_spelling_is_checked_and_survives_a_bad_reply(monkeypatch, tmp_path):
    monkeypatch.setattr(romanize_module, "MAP_FILE", tmp_path / "words.json")
    assert spell_words(["मार्केटिंग सपना"], lambda p: "not json") == {}
    got = spell_words(["मार्केटिंग सपना"], lambda p: json.dumps({"मार्केटिंग": "marketing", "सपना": "{\\fs900}"}))
    assert got == {"मार्केटिंग": "marketing"} == romanize_module.load_map()


def test_board_waits_for_the_words_and_refuses_unspoken_numbers():
    words = spoken("pehle humne ek chhoti team banayi phir office liya aur 5 saal baad profit aaya tha dosto", start=10)
    plan = {"board": {"items": [
        {"at_src": 11, "head": "Team", "text": "chhoti team", "icon": "people"},
        {"at_src": 13, "head": "1987", "text": "office", "icon": "home"},
        {"at_src": 12, "head": "5 saal", "text": "profit", "icon": "growth"},
    ]}}
    items = board_items(plan, words)
    assert [p["head"] for p in items] == ["Team", "5 saal"]
    assert items[0]["src"] == words[3]["start"] and items[1]["src"] == words[10]["start"]
    assert board_items({"board": {"items": plan["board"]["items"][:1]}}, words) == []


def test_board_renders_the_right_length(tmp_path):
    points = [{"t": 0.3, "head": "Team", "text": "chhoti si", "icon": "people"}, {"t": 0.9, "head": "Profit", "text": "", "icon": ""}]
    render_board(points, 1.5, 10, tmp_path / "b.mp4", faces=2)
    assert probe(tmp_path / "b.mp4")["duration"] >= 1.5


def test_stat_card_stays_in_the_safe_zone():
    for layout in ("follow", "split", "fit"):
        pieces = [{"src_start": 0, "src_end": 9, "shot": {"layout": layout}}]
        x, y, w, h = card_box({"at": 1, "value": "1,00,00,000", "label": "RUPEES"}, pieces)
        assert w <= SAFE_WIDTH and x + w <= 1080 * 0.85 + 1 and y >= 1920 * 0.11 and y + h <= 1920 * 0.45


def test_broll_without_a_key_or_network_is_skipped(monkeypatch, tmp_path):
    monkeypatch.setattr(broll, "CACHE", tmp_path)
    monkeypatch.setattr(broll, "api_key", lambda: "")
    assert broll.fetch("city street") is None
    monkeypatch.setattr(broll, "api_key", lambda: "secret-key")

    def down(*_a, **_k):
        raise broll.requests.ConnectionError("secret-key")
    monkeypatch.setattr(broll.requests, "get", down)
    assert broll.fetch("city street") is None

    class Reply:
        def __init__(self, data=None): self.data = data
        def raise_for_status(self): pass
        def json(self): return self.data
        def iter_content(self, _n): return [b"video"]
        def __enter__(self): return self
        def __exit__(self, *_a): return False

    calls = []
    portrait = {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "https://x/v.mp4"}
    found = {"videos": [{"duration": 9, "url": "https://p/1", "user": {"name": "Asha"}, "video_files": [portrait]}]}

    def up(url, **kwargs):
        calls.append((url, kwargs.get("headers")))
        return Reply(found)
    monkeypatch.setattr(broll.requests, "get", up)
    assert broll.fetch("city street")["by"] == "Asha"
    assert broll.fetch("city street")["path"].endswith("city-street.mp4")
    # Searched and downloaded once, and the key only ever went to the search.
    assert len(calls) == 2 and calls[1][1] is None


def test_ready_folder_holds_only_finished_posts(tmp_path):
    from utils.ready_folder import build

    video = tmp_path / "instagram_reels" / "r1.mp4"
    video.parent.mkdir()
    video.write_bytes(b"clip")
    variants = [{"id": "A", "hook": "Old", "caption": "old"}, {"id": "B", "hook": "I lost ₹40,000!", "caption": "Yeh raat #story"}]
    bank = {"items": [
        {"id": "clip_1", "assigned_platform": "instagram_reels", "platform_video_file": str(video),
         "variants": variants, "active_variant": "B", "scheduled_date": "2026-12-31"},
        {"id": "clip_2", "assigned_platform": "linkedin", "hook": "भाई", "summary": "Post text", "scheduled_date": "2026-12-30"},
        {"id": "clip_3", "assigned_platform": "youtube_shorts", "platform_video_file": str(tmp_path / "gone.mp4")},
        {"id": "clip_4", "assigned_platform": "twitter", "status": "skipped", "hook": "no"},
    ]}
    (tmp_path / "content_bank.json").write_text(json.dumps(bank), encoding="utf-8")
    (tmp_path / "ready_to_post").mkdir()
    (tmp_path / "ready_to_post" / "stale.mp4").write_bytes(b"old")
    assert build(tmp_path) == (1, 1)
    ready = tmp_path / "ready_to_post"
    found = sorted(p.relative_to(ready).as_posix() for p in ready.rglob("*") if p.is_file())
    assert found == ["POSTING_PLAN.txt", "instagram_reels/01_i-lost-40-000.mp4",
                     "instagram_reels/01_i-lost-40-000.txt", "linkedin/01_clip_2.txt"]
    assert "Yeh raat #story" in (ready / found[2]).read_text(encoding="utf-8")


def test_every_requested_reel_and_short_gets_a_clip():
    from config.platform_specs import clips_wanted
    from scripts.ai.platform_router import assign_distinct_video_slots

    plan = {"instagram_reels": {"count": 4}, "youtube_shorts": {"count": 5}, "linkedin": {"count": 4}}
    assert clips_wanted(plan, quick=True) == 5 and clips_wanted(plan, quick=False) == 9

    def fill(n):
        clips = [{"chunk_id": i, "start": i * 100, "end": i * 100 + 50, "overall_score": 90 - i} for i in range(n)]
        picks = assign_distinct_video_slots(clips, plan)
        ids = {p: [c["chunk_id"] for c, _ in rows] for p, rows in picks.items()}
        assert all(len(set(v)) == len(v) for v in ids.values())
        return ids

    five = fill(5)
    assert (len(five["instagram_reels"]), len(five["youtube_shorts"])) == (4, 5)
    nine = fill(9)
    assert not set(nine["instagram_reels"]) & set(nine["youtube_shorts"])
    assert [len(v) for v in fill(3).values()] == [3, 3]


def test_unread_parts_cover_what_the_map_skipped():
    from scripts.pipeline.scan_highlights import unread_windows

    rest = unread_windows([{"start": 700, "end": 800}, {"start": 0, "end": 100}, {"start": 90, "end": 150}], 830, 60)
    assert [(round(w["start"]), round(w["end"])) for w in rest] == [(150, 425), (425, 700)]
    assert unread_windows([{"start": 0, "end": 500}], 500, 60) == []


def test_caption_check_reads_real_pixels(tmp_path):
    from scripts.video.captions import caption_moment, captions_drawn

    pieces = [{"src_start": 0, "src_end": 6, "shot": {"layout": "follow"}}]
    write_captions(as_rows("this is what they said to me that day in the office"), pieces, tmp_path / "a.ass", style="kinetic")
    at = caption_moment((tmp_path / "a.srt").read_text(encoding="utf-8"))
    assert at > 3 and captions_drawn(tmp_path / "a.ass", at)
    write_captions(as_rows("nothing shown"), pieces, tmp_path / "b.ass", style="kinetic", show_words=False)
    assert not captions_drawn(tmp_path / "b.ass", 0.5)


def test_board_knows_which_videos_have_captions_and_shows_the_published_text(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    import api.clip_editor as api_editor
    import api.main as api_main

    monkeypatch.setattr(api_editor, "OUTPUT", tmp_path)
    monkeypatch.setattr(api_main, "_item_play_url", lambda item: "/media/x.mp4" if item.get("clip_index") else None)
    rows = [{"index": 1, "ok": True, "cues": 40, "recipe": {"captions": True}},
            {"index": 2, "ok": True, "cues": 0, "recipe": {"captions": False}}, {"index": 3, "ok": False}]
    (tmp_path / "edit_execution.json").write_text(json.dumps({"clips": rows}), encoding="utf-8")
    assert api_editor.captions_status()["missing"] == [2]
    text = [{"id": "A", "hook": "First", "caption": "a"}, {"id": "B", "hook": "Second", "caption": "b"}]
    items = api_main._decorate_board_items([
        {"id": "1", "chunk_id": 7, "clip_index": 1, "assigned_platform": "instagram_reels", "variants": text},
        {"id": "2", "chunk_id": 7, "clip_index": 2, "assigned_platform": "youtube_shorts", "variants": text},
        {"id": "3", "chunk_id": 7, "assigned_platform": "linkedin", "variants": text, "active_variant": "B"},
    ])
    assert [i["has_captions"] for i in items] == [True, False, None]
    assert [i["display_caption"] for i in items] == ["a", "a", "b"]


def test_any_page_can_ask_for_the_running_campaign(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    import api.main as api_main
    from api.job_manager import JobManager

    jobs = JobManager()
    monkeypatch.setattr(api_main, "job_manager", jobs)
    assert api_main.active_job() == {"job_id": None}
    job = jobs.create_job("video")
    jobs.update(job, status="running", step="editing")
    now = api_main.active_job()
    assert now["job_id"] == job and now["status"] == "running" and now["progress_percent"] > 0
    jobs.update(job, status="completed")
    assert api_main.active_job() == {"job_id": None}


# --- caption words and placement --------------------------------------------

from scripts.ai import caption_words as rehear  # noqa: E402
from scripts.video.caption_place import LINE, choose, cost  # noqa: E402


def test_misheard_words_are_corrected_and_keep_the_real_timing():
    heard = spoken("छक्का तो मैं ने सोचा") + spoken("ये नहीं चले गा", start=4.0)
    said = "Accha, toh maine socha. Ye nahi chalega!".split()
    out = rehear.merge(heard, said, 0, 6)
    assert [w["word"] for w in out] == said
    at = {w["word"]: w["start"] for w in out}
    assert at["Accha,"] == 0 and at["toh"] == pytest.approx(0.4) and at["socha."] == pytest.approx(1.6)
    # The pause stays a pause: the next sentence starts where it was heard.
    assert at["Ye"] == pytest.approx(4.0) and out[3]["end"] < 2.1
    assert all(a["end"] <= b["start"] + 0.001 and a["start"] < a["end"] for a, b in zip(out, out[1:]))


def test_words_the_first_model_missed_or_joined_get_a_place():
    heard = [{"word": "kyakar", "start": 1.0, "end": 1.5}, {"word": "rahe", "start": 1.5, "end": 1.8},
             {"word": "dost", "start": 4.0, "end": 4.4}]
    out = rehear.merge(heard, "kya kar rahe ho mere dost".split(), 0, 5)
    assert [w["word"] for w in out] == "kya kar rahe ho mere dost".split()
    assert all(1.0 <= w["start"] <= 4.0 for w in out) and out[-1]["start"] == 4.0
    starts = [w["start"] for w in out]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)


def test_a_wrong_second_hearing_is_refused():
    heard = spoken("we lost all of our money in one night and nobody came to help us")
    assert rehear.merge(heard, [], 0, 7) is None
    assert rehear.merge(heard, ["Sorry."], 0, 7) is None
    assert rehear.merge(heard, ("la " * 90).split(), 0, 7) is None
    assert rehear.merge(heard, "xylo brkt qqq vvv zzz jjj pqpq mnmn krkr dfdf gfgf bvbv wxwx rtrt".split(), 0, 7) is None


def test_check_clips_rewrites_only_the_clip_and_remembers_it(monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    lines = [{"start": 0, "end": 3.9, "text": "", "words": spoken("one two three four five six seven eight", step=0.45)},
             {"start": 10, "end": 14, "text": "chhakka toh sahi hai na yaar", "words": spoken("chhakka toh sahi hai na yaar", start=10)}]
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"segments": lines}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(rehear, "_listen", lambda *a: calls.append(a) or "Accha, toh sahi hai na yaar.".split())
    clip = [{"start": 10, "end": 13}]
    assert rehear.check_clips(video, clip, path, say=lambda *_: None) == 1
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["segments"][0] == lines[0]
    assert data["segments"][1]["text"] == "Accha, toh sahi hai na yaar."
    assert rehear.check_clips(video, clip, path, say=lambda *_: None) == 1 and len(calls) == 1

    def busy(*_a):
        raise RuntimeError("429")
    monkeypatch.setattr(rehear, "_listen", busy)
    assert rehear.check_clips(video, [{"start": 0, "end": 3}], path, say=lambda *_: None) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["segments"] == data["segments"]


def test_reply_wrapping_is_removed():
    assert rehear.tidy("```text\nHost: Accha [laughs] 100 crore!\n```") == ["Accha", "100", "crore!"]


def test_captions_avoid_faces_and_stay_put():
    calm = np.zeros((640, 360), np.uint8)
    normal, low = [([(400, 500, 280, 380)], calm)], [([(300, 1000, 460, 560)], calm)]
    assert choose(["follow"] * 3, [normal] * 3) == [(2, LINE)] * 3
    align, y = choose(["follow"], [low])[0]
    assert not (y > 1000 and y - 240 < 1560)
    # Both people of a split screen: the seam covers nobody.
    assert choose(["split"], [[([(400, 250, 280, 380), (400, 1210, 280, 380)], calm)]]) == [(5, 960)]
    busy = calm.copy()
    busy[(LINE - 240) // 3:LINE // 3:2] = 255
    assert cost((2, LINE, LINE - 240, LINE), [([], busy)]) > 1


def test_caption_size_choices_change_the_letters(tmp_path):
    pieces = [{"src_start": 0, "src_end": 6, "shot": {"layout": "follow"}}]
    sizes = []
    for size in ("small", "medium", "large"):
        write_captions(as_rows("this is the plan"), pieces, tmp_path / "c.ass", style="kinetic", size=size, places=[(2, 1240)])
        text = (tmp_path / "c.ass").read_text(encoding="utf-8")
        sizes.append(max(int(v) for v in re.findall(r"Dialogue: 5.*?\\fs(\d+)", text)))
        assert all(float(v) < 1240 for v in re.findall(r"\\pos\([\d.]+,([\d.]+)\)", text))
    assert sizes == sorted(set(sizes)) and sizes[1] < 128


def test_key_words_get_the_topics_font_and_ordinary_words_stay_plain():
    from config.caption_looks import FONTS, LOOKS

    cue = as_rows("yeh meri sabse badi galti")[:4] + as_rows("galti", start=1.6)
    for topic, look in LOOKS.items():
        words = place_words(cue, {(0, 4): "bad"}, 0, STYLES["kinetic"], 2, 1378, look)
        assert {w["family"] for w in words[:4]} == {"Poppins SemiBold"}
        big = words[4]
        assert big["family"] == FONTS[look["font"]][0] and big["text"] == ("GALTI" if look["upper"] else "galti")
        caps = [w["em"] * FONTS[w["font"]][4] for w in words]
        assert 1.75 < caps[4] / caps[0] < 2.3
        # Different fonts on one line still stand on the same line.
        assert len({round(w["baseline"]) for w in words}) <= 3
        assert all(w["x"] + w["width"] / 2 <= 1080 * 0.85 + 1 for w in words)


def test_a_font_without_the_rupee_sign_is_not_used_for_it():
    from config.caption_looks import LOOKS

    word = place_words(as_rows("₹40,000"), {(0, 0): "number"}, 0, STYLES["kinetic"], 2, 1378, LOOKS["smart"])[0]
    assert word["family"] == "Poppins ExtraBold"
    assert place_words(as_rows("₹40,000"), {(0, 0): "number"}, 0, STYLES["kinetic"], 2, 1378, LOOKS["money"])[0]["family"] == "Anton"


def test_not_every_phrase_is_loud_and_the_topic_is_found():
    from scripts.video.captions import topic_of

    cues = phrase_cues(as_rows("love love love love pain pain pain pain fear fear fear fear secret secret secret secret"), STYLES["kinetic"])
    loud = {n for n, _ in power_words(cues, [])}
    assert len(cues) >= 4 and 2 not in loud and {0, 1} <= loud
    assert topic_of({"topic": "fun"}, []) == "fun"
    assert topic_of({"goal": "story"}, as_rows("paisa business profit aur loan")) == "money"
    assert topic_of({"goal": "educational"}, as_rows("nothing here")) == "smart"


def test_director_topic_is_checked():
    base = base_recipe()
    assert base["caption_topic"] == "auto" and clean_recipe({**base, "caption_topic": "money"}, base)["caption_topic"] == "money"
    with pytest.raises(ValueError):
        clean_recipe({**base, "caption_topic": "neon"}, base)


def test_ffmpeg_without_captions_is_replaced(tmp_path, monkeypatch):
    from utils import ffmpeg_tools as tools

    lean, full = tmp_path / "lean", tmp_path / "full"
    gaps = {str(lean / "ffmpeg"): {"ass"}, str(full / "ffmpeg"): set()}
    monkeypatch.setattr(tools, "_chosen", None)
    monkeypatch.setattr(tools, "missing_parts", lambda b: gaps[str(b)])
    monkeypatch.setattr(tools.shutil, "which", lambda name, path=None: f"/x/{name}")
    monkeypatch.setattr(tools, "_candidates", lambda: iter([str(lean / "ffmpeg"), None, str(full / "ffmpeg")]))
    monkeypatch.setenv("PATH", "/x")
    assert tools.use_full_ffmpeg() == ""
    assert tools.os.environ["PATH"].startswith(str(full))

    monkeypatch.setattr(tools, "_chosen", None)
    monkeypatch.setattr(tools, "_candidates", lambda: iter([str(lean / "ffmpeg"), None]))
    assert "missing: ass" in tools.use_full_ffmpeg()
    monkeypatch.setattr(tools, "_candidates", lambda: iter([None]))
    assert "not found" in tools.use_full_ffmpeg()


def test_ffmpeg_reason_names_the_cause():
    from scripts.video.edit_executor import ffmpeg_reason

    chain = "[0:v]ass=c.ass[v];[1:a]" + "loudnorm=I=-14," * 40 + "alimiter=level=false[aout]"
    text = ffmpeg_reason(f"[AVFilterGraph @ 0x1] No such filter: 'ass'\n[AVFilterGraph @ 0x1] Error parsing filterchain '{chain}'\nError : Invalid argument\n")
    assert text.startswith("No such filter: 'ass' | ") and text.endswith("Invalid argument") and "alimiter" not in text


def test_failed_render_retries_with_untouched_sound(monkeypatch, tmp_path):
    from scripts.video import edit_executor as editor

    calls = []

    def render(source, recipe, segments, dest, subtitle, plan, info, plain_audio=False):
        calls.append((recipe["effects"], plain_audio))
        if not plain_audio:
            raise RuntimeError("Invalid argument")
        return {"cues": 3}

    monkeypatch.setattr(editor, "render_recipe", render)
    monkeypatch.setattr(editor, "evaluate", lambda *a, **k: {"critical_failures": []})
    done, _, used = editor.render_checked("a", {"captions": True, "effects": "full"}, [], tmp_path / "x.mp4", "s")
    assert calls == [("full", False), ("off", True)] and done["fallback"] and "plain_audio" not in used


def test_only_a_failed_download_blames_youtube():
    from api.pipeline_runner import _public_error

    trace = "Traceback (most recent call last):\n  x\nRuntimeError: No clip could be rendered. Last error: No such filter: 'ass' | Error : Invalid argument"
    shown = _public_error(RuntimeError("python scripts/video/edit_executor.py a.mp4\n" + trace))
    assert "No such filter: 'ass'" in shown and "YouTube" not in shown and "Windows" not in shown
    assert "YouTube" not in _public_error(RuntimeError("scripts/ai/x.py failed: 403 Forbidden"))
    assert "could not be saved" in _public_error(RuntimeError("python scripts/pipeline/download_video.py u\n[Errno 22] Invalid argument"))
    assert "blocked" in _public_error(RuntimeError("python scripts/pipeline/download_video.py u\nHTTP Error 403"))


def test_demo_limit_only_where_packs_are_sold(monkeypatch):
    from utils import billing

    for key in ("BILLING_FREE_DEMO", "BILLING_ENFORCE", "BILLING_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    status = billing.status_payload("new@person.com")
    assert status["entitled"] and not status["demo_remaining"] and not status["message"]
    monkeypatch.setenv("BILLING_FREE_DEMO", "true")
    assert billing.free_demo_gate_enabled()
    monkeypatch.delenv("BILLING_FREE_DEMO")
    monkeypatch.setattr(billing, "billing_enforced", lambda: True)
    assert billing.free_demo_gate_enabled()


def test_only_clips_that_reach_the_bar_are_kept(monkeypatch):
    from scripts.ai import clip_ranker as ranker

    def clip(i, score):
        return {"chunk_id": i, "start": i * 100, "end": i * 100 + 40, "overall_score": score, "text": f"topic{i} word{i} other{i}"}

    monkeypatch.setattr(ranker, "known_times", lambda: [])
    clips = [clip(1, 82), clip(2, 60), clip(3, 54), clip(4, 54)]
    assert [c["chunk_id"] for c in ranker.pick_clips(clips, 4)] == [1, 2]
    assert [c["chunk_id"] for c in ranker.pick_clips(clips[2:], 4)] == [3]
    monkeypatch.setattr(ranker, "known_times", lambda: [410.0])
    assert [c["chunk_id"] for c in ranker.pick_clips(clips, 4)] == [1, 2, 4]


def test_avoided_characters_are_removed_and_words_are_found():
    from utils.brand_style import avoid_list, clean, found_words

    brand = {"avoid_words": "—, synergy, –\ngame changer, !"}
    assert avoid_list(brand) == ["—", "synergy", "–", "game changer", "!"]
    assert avoid_list({"avoid_words": "em dash, Em dashes"}) == ["—"]
    assert clean("Craft — not hype—wins. — Virgil\n— Name\n1990–2000 now!", brand) == "Craft, not hype, wins. Virgil\nName\n1990-2000 now."
    assert found_words("Synergy is a GAME CHANGER", brand) == ["synergy", "game changer"]
    assert found_words("synergystic", brand) == []
    assert clean("Same — text", {}) == "Same — text"


def test_a_post_with_an_avoided_word_is_written_again(monkeypatch):
    from scripts.ai import content_generator as writer

    asked = []

    def answer(prompt, step):
        asked.append(prompt)
        word = "synergy" if len(asked) == 1 else "teamwork"
        return json.dumps({"variants": [{"id": i, "hook": f"Real {word}", "caption": "One — two"} for i in "ABC"]})

    monkeypatch.setattr(writer, "generate_text", answer)
    brand = {"avoid_words": "—, synergy", "website": "https://velo.ce", "brand_name": "Velocé", "video_owner": "other", "logo_path": "x/y.png"}
    rows = writer.generate_item_variants({"id": "1", "assigned_platform": "linkedin", "hook": "h", "summary": "s"}, {}, brand)
    assert len(asked) == 2 and rows[0]["hook"] == "Real teamwork" and rows[0]["caption"] == "One, two" and rows[0]["avoided_words"] == []
    assert "velo.ce" not in asked[0] and "logo_path" not in asked[0] and "endorses the brand" in asked[0]


def test_someone_elses_words_get_a_warning():
    from utils.brand_style import endorsement_warning, writing_brand

    brand = {"brand_name": "Velocé", "website": "velo.ce", "video_speakers": "Virgil Abloh"}
    assert endorsement_warning(brand) == "" and endorsement_warning(None) == "" and writing_brand(brand)["website"]
    text = endorsement_warning({**brand, "video_owner": "other", "end_screen_enabled": True})
    assert "Virgil Abloh" in text and "Velocé" in text and "end screen" in text


def test_end_card_writes_accents_and_leaves_no_hole_without_a_logo(tmp_path, monkeypatch):
    from PIL import Image

    from scripts.video import brand_end_screen as card

    monkeypatch.setattr(card, "SYSTEM_FONTS", ())
    drawn = []
    real = card.ImageFont.truetype
    monkeypatch.setattr(card.ImageFont, "truetype", lambda path, size: drawn.append((path, size)) or real(path, size))
    for i, name in enumerate(("Maison Velocé", "Maison Veloce\u0301")):
        card.render_end_card_image({"brand_name": name, "website": "https://maisonveloce.com"}, 1080, 1920, tmp_path / f"{i}.png")
    one, two = (Image.open(tmp_path / f"{i}.png") for i in (0, 1))
    assert one.tobytes() == two.tobytes()  # both ways to type é
    assert drawn and all("assets" in str(path) for path, _ in drawn)
    # Nothing glows where the missing logo would be.
    assert one.getpixel((540, 400)) == one.getpixel((540, 401)) or max(one.getpixel((540, 400))) < 40
    font = card._font("Anticonstitutionnellement", 112, 885, bold=True)
    assert font.getlength("Anticonstitutionnellement") <= 885


def test_calendar_lists_only_planned_platforms():
    from utils.campaign_calendar import build_month

    rows = [{"assigned_platform": "linkedin", "scheduled_date": "2027-01-02"}, {"assigned_platform": "youtube_shorts", "scheduled_date": "2027-02-02"}]
    month = build_month(rows, 2027, 1)
    assert month["platforms"] == ["youtube_shorts", "linkedin"] and month["blocked_days"] == 1
