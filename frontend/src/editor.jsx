import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import {
  AlignLeft,
  ArrowLeftToLine,
  ArrowRightToLine,
  Captions,
  LoaderCircle,
  Pause,
  Pencil,
  Play,
  RotateCcw,
  Scissors,
  Undo2,
  X,
} from "lucide-react";
import { apiUrl, creatorApi } from "./api";
import "./editor.css";

const FRAMING = [
  { id: "auto", label: "Auto", hint: "Picks the best framing for each camera shot" },
  { id: "follow", label: "Follow speaker", hint: "One face fills the frame and stays centred" },
  { id: "split", label: "Split screen", hint: "Stacks two speakers when both are visible" },
  { id: "fit", label: "Full frame", hint: "Shows the whole picture. Best for slides" },
];
const PACE = [
  { id: "off", label: "Leave pauses", hint: "Keeps every pause as recorded" },
  { id: "natural", label: "Natural", hint: "Trims long pauses, keeps the breathing room" },
  { id: "tight", label: "Fast", hint: "Cuts nearly every gap between words" },
];
const EFFECTS = [
  { id: "off", label: "Off", hint: "Just the cut. No zooms on key lines, cards, sketch board or sounds" },
  { id: "light", label: "Light", hint: "A few changes. Good for serious talks" },
  { id: "full", label: "Full", hint: "Something changes every 3 to 5 seconds" },
];
const EFFECT_NAMES = { punch: "Zoom", stat: "Number card", board: "Sketch board", broll: "Stock video" };
const CAPTION_LOOKS = [
  { id: "auto", label: "Auto", hint: "Picks the font and colour from what the clip is about" },
  { id: "money", label: "Money", color: "#FFC53D" },
  { id: "power", label: "Motivation", color: "#FF8A1F" },
  { id: "smart", label: "Tech", color: "#5CC8FF" },
  { id: "emotional", label: "Emotional", color: "#FFB3C7" },
  { id: "fun", label: "Fun", color: "#FF7BDD" },
  { id: "story", label: "Story", color: "#FFB86B" },
];
const CAPTION_SIZES = [
  { id: "small", label: "Small" },
  { id: "medium", label: "Medium" },
  { id: "large", label: "Large" },
];
const CAPTION_STYLES = [
  { id: "kinetic", label: "Word by word" },
  { id: "bold", label: "Bold" },
  { id: "clean", label: "Clean" },
  { id: "single", label: "One word" },
];
const ACCENTS = [
  ["#FACC15", "Yellow"],
  ["#FF9500", "Orange"],
  ["#34E07A", "Green"],
  ["#4CC9FF", "Blue"],
  ["#FF5C8A", "Pink"],
];
const SCORE_LABELS = {
  hook: "Opening line",
  completeness: "Complete idea",
  curiosity: "Curiosity",
  shareability: "Shareable",
  emotion: "Emotion",
  education: "Useful",
};

const middle = (word) => (word.start + word.end) / 2;
const clock = (seconds) => {
  const total = Math.max(0, Number(seconds) || 0);
  return `${Math.floor(total / 60)}:${String(Math.floor(total % 60)).padStart(2, "0")}`;
};
const clamp = (value, lo, hi) => Math.min(hi, Math.max(lo, value));

/** Take [a, b] out of a list of removed parts. */
function restoreRange(removed, a, b) {
  return removed.flatMap(([x, y]) => {
    if (y <= a || x >= b) return [[x, y]];
    return [[x, a], [b, y]].filter(([p, q]) => q - p > 0.02);
  });
}

function mergeRanges(removed) {
  const out = [];
  for (const [a, b] of [...removed].sort((x, y) => x[0] - y[0])) {
    const last = out[out.length - 1];
    if (last && a <= last[1] + 0.02) last[1] = Math.max(last[1], b);
    else out.push([a, b]);
  }
  return out;
}

function Choices({ label, options, value, onChange }) {
  const labelId = `ed-${label.replace(/\W+/g, "-")}`;
  return (
    <div className="ed-field">
      <span className="ed-label" id={labelId}>{label}</span>
      <div className="ed-choices" role="radiogroup" aria-labelledby={labelId}>
        {options.map((option) => (
          <button
            type="button"
            role="radio"
            aria-checked={option.id === value}
            title={option.hint}
            key={option.id}
            onClick={() => onChange(option.id)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  );
}

function Switch({ label, checked, onChange }) {
  return (
    <label className="ed-switch">
      <span>{label}</span>
      <input type="checkbox" role="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} />
    </label>
  );
}

function Waveform({ clip, recipe, ranges, words, playhead, onTrim, onSeek }) {
  const box = useRef(null);
  const { start, end } = clip.window;
  const span = Math.max(0.1, end - start);
  const at = (t) => `${clamp(((t - start) / span) * 100, 0, 100)}%`;

  const timeFrom = (event) => {
    const rect = box.current.getBoundingClientRect();
    return start + clamp((event.clientX - rect.left) / rect.width, 0, 1) * span;
  };
  const snap = (t, side) => {
    const edges = words.map((w) => (side === "start" ? w.start - 0.1 : w.end + 0.2));
    const near = edges.reduce((best, e) => (Math.abs(e - t) < Math.abs(best - t) ? e : best), Infinity);
    return Math.abs(near - t) < span * 0.012 ? near : t;
  };
  const move = (side, t, commit) => {
    const next = side === "start"
      ? clamp(t, start, recipe.end - 3)
      : clamp(t, recipe.start + 3, end);
    onTrim(side, Math.round(next * 100) / 100, commit);
  };

  const handle = (side) => (
    <div
      className={`ed-handle ${side}`}
      style={{ left: at(recipe[side]) }}
      role="slider"
      tabIndex={0}
      aria-label={side === "start" ? "Clip start" : "Clip end"}
      aria-valuemin={start}
      aria-valuemax={end}
      aria-valuenow={recipe[side]}
      aria-valuetext={clock(recipe[side])}
      onPointerDown={(e) => {
        e.stopPropagation();
        e.currentTarget.setPointerCapture(e.pointerId);
        move(side, recipe[side], true);
      }}
      onPointerMove={(e) => {
        if (e.currentTarget.hasPointerCapture(e.pointerId)) move(side, snap(timeFrom(e), side), false);
      }}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        const step = { ArrowLeft: -0.1, ArrowRight: 0.1 }[e.key];
        if (!step) return;
        e.preventDefault();
        move(side, recipe[side] + step * (e.shiftKey ? 10 : 1), true);
      }}
    />
  );

  return (
    <div className="ed-wave" ref={box} onClick={(e) => onSeek(timeFrom(e))}>
      <svg viewBox={`0 0 ${Math.max(1, clip.peaks.length)} 100`} preserveAspectRatio="none" aria-hidden="true">
        {clip.peaks.map((peak, i) => {
          const t = start + ((i + 0.5) / clip.peaks.length) * span;
          const kept = ranges.some(([a, b]) => t >= a && t < b);
          const height = Math.max(4, peak * 92);
          return <rect key={i} className={kept ? "kept" : ""} x={i + 0.15} width={0.7} y={50 - height / 2} height={height} />;
        })}
      </svg>
      <div className="ed-wave-window" style={{ left: at(recipe.start), right: `calc(100% - ${at(recipe.end)})` }} />
      {playhead != null ? <i className="ed-playhead" style={{ left: at(playhead) }} /> : null}
      {handle("start")}
      {handle("end")}
    </div>
  );
}

export function EditorPage({ AppShell, PageHeading, Notice }) {
  const { index: param } = useParams();
  const navigate = useNavigate();
  const [clips, setClips] = useState(null);
  const [clip, setClip] = useState(null);
  const [recipe, setRecipe] = useState(null);
  const [saved, setSaved] = useState("");
  const [past, setPast] = useState([]);
  const [preview, setPreview] = useState(null);
  const [mode, setMode] = useState("finished");
  const [playing, setPlaying] = useState(false);
  const [playhead, setPlayhead] = useState(null);
  const [selection, setSelection] = useState(null);
  const [fixing, setFixing] = useState(null);
  const [rendering, setRendering] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const video = useRef(null);
  const dragging = useRef(false);
  const transcript = useRef(null);
  const index = Number(param) || clips?.[0]?.index || null;
  const dirty = Boolean(recipe) && JSON.stringify(recipe) !== saved;

  const loadClips = useCallback(
    () => creatorApi.clips().then((data) => setClips(data.clips)).catch((err) => {
      setClips([]);
      if (err.status !== 404) setError(err.message);
    }),
    [],
  );
  useEffect(() => { loadClips(); }, [loadClips]);

  useEffect(() => {
    if (!index) return undefined;
    let live = true;
    setClip(null);
    setRecipe(null);
    setPreview(null);
    setSelection(null);
    setFixing(null);
    setPast([]);
    setMode("finished");
    setPlayhead(null);
    setError("");
    setNote("");
    creatorApi.clip(index).then((data) => {
      if (!live) return;
      setClip(data);
      setRecipe(data.recipe);
      setSaved(JSON.stringify(data.recipe));
      setRendering(data.render?.status === "rendering");
    }).catch((err) => live && setError(err.message));
    return () => { live = false; };
  }, [index]);

  // The server owns the cutting rules, so ask it what survives.
  useEffect(() => {
    if (!recipe || !index) return undefined;
    const request = new AbortController();
    const timer = setTimeout(() => {
      creatorApi.previewClip(index, recipe, request.signal)
        .then((data) => { setPreview(data); setError(""); })
        .catch((err) => { if (err.name !== "AbortError") setError(err.message); });
    }, 250);
    return () => { clearTimeout(timer); request.abort(); };
  }, [recipe, index]);

  useEffect(() => {
    if (!rendering || !index) return undefined;
    let live = true;
    let timer;
    const poll = async () => {
      try {
        const state = await creatorApi.renderStatus(index);
        if (!live) return;
        if (state.status === "rendering") {
          timer = setTimeout(poll, 1500);
          return;
        }
        if (state.status === "failed") {
          setError(`The clip could not be rendered: ${state.error}`);
          setRendering(false);
          return;
        }
        const fresh = await creatorApi.clip(index);
        if (!live) return;
        setClip(fresh);
        setSaved(JSON.stringify(fresh.recipe));
        setRecipe(fresh.recipe);
        setPast([]);
        setMode("finished");
        setNote(state.fallback
          ? "This edit could not be rendered as designed, so it was saved in full frame without jump cuts."
          : "Saved. The new version is now used everywhere this clip appears.");
        loadClips();
        // Last, because it ends this effect and everything after it is dropped.
        setRendering(false);
      } catch {
        if (live) timer = setTimeout(poll, 3000);
      }
    };
    poll();
    return () => { live = false; clearTimeout(timer); };
  }, [rendering, index, loadClips]);

  // Open the transcript at the clip, not 45 seconds before it.
  useEffect(() => {
    const box = transcript.current;
    const first = box?.querySelector("p:not(.outside)");
    if (first) box.scrollTop = Math.max(0, first.offsetTop - box.offsetTop - 90);
  }, [clip?.index]);

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (event) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const change = useCallback((patch, remember = true) => {
    if (rendering) return;
    setNote("");
    setRecipe((current) => {
      if (remember) setPast((rows) => (rows[rows.length - 1] === current ? rows : [...rows.slice(-60), current]));
      return { ...current, ...patch };
    });
  }, [rendering]);
  const undo = useCallback(() => {
    if (!past.length || rendering) return;
    setRecipe(past[past.length - 1]);
    setPast(past.slice(0, -1));
  }, [past, rendering]);

  const words = useMemo(() => (clip?.lines || []).flat(), [clip]);
  const ranges = preview?.ranges || [];
  const chosen = selection
    ? words.slice(Math.min(selection.from, selection.to), Math.max(selection.from, selection.to) + 1)
    : [];
  const isRemoved = (word) => (recipe?.removed || []).some(([a, b]) => middle(word) >= a && middle(word) < b);

  const cutChosen = () => {
    if (!chosen.length) return;
    change({ removed: mergeRanges([...recipe.removed, [chosen[0].start, chosen[chosen.length - 1].end]]) });
    setSelection(null);
  };
  const restoreChosen = () => {
    change({ removed: restoreRange(recipe.removed, chosen[0].start, chosen[chosen.length - 1].end) });
    setSelection(null);
  };
  const startHere = () => {
    const at = words.indexOf(chosen[0]);
    const floor = at > 0 ? words[at - 1].end : clip.window.start;
    const start = Math.max(floor, chosen[0].start - 0.1);
    if (recipe.end - start < 3) return setError("A clip needs at least 3 seconds.");
    change({ start: Math.round(start * 100) / 100 });
    return setSelection(null);
  };
  const endHere = () => {
    const last = chosen[chosen.length - 1];
    const next = words[words.indexOf(last) + 1];
    const end = Math.min(next ? next.start : clip.window.end, last.end + 0.28);
    if (end - recipe.start < 3) return setError("A clip needs at least 3 seconds.");
    change({ end: Math.round(end * 100) / 100 });
    return setSelection(null);
  };

  useEffect(() => {
    const onKey = (event) => {
      if (/^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName) && event.target.type !== "checkbox") return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
        event.preventDefault();
        undo();
      } else if ((event.key === "Delete" || event.key === "Backspace") && chosen.length) {
        event.preventDefault();
        cutChosen();
      } else if (event.key === "Escape") {
        setSelection(null);
      }
    };
    const release = () => { dragging.current = false; };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerup", release);
    window.addEventListener("pointercancel", release);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerup", release);
      window.removeEventListener("pointercancel", release);
    };
  });

  // Cut preview: play the original and hop over everything that was cut.
  useEffect(() => {
    if (mode !== "cut" || !playing) return undefined;
    let frame;
    const tick = () => {
      const player = video.current;
      if (player && ranges.length && !player.seeking) {
        const t = player.currentTime;
        const inside = ranges.some(([a, b]) => t >= a - 0.02 && t < b);
        if (!inside) {
          const next = ranges.find(([a]) => a > t);
          if (next) player.currentTime = next[0];
          else player.pause();
        }
        setPlayhead(t);
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [mode, playing, ranges]);

  const seek = (t) => {
    setMode("cut");
    setPlayhead(t);
    if (video.current && mode === "cut") video.current.currentTime = t;
  };
  const togglePreview = () => {
    const player = video.current;
    if (!player) return;
    if (!player.paused) {
      player.pause();
      return;
    }
    const t = player.currentTime;
    if (ranges.length && (t < ranges[0][0] || t >= ranges[ranges.length - 1][1] - 0.05)) {
      player.currentTime = ranges[0][0];
    }
    player.play().catch(() => setError("Your browser can't play the original file. The finished clip still works."));
  };

  const render = async () => {
    setError("");
    setNote("");
    try {
      await creatorApi.renderClip(index, recipe);
      setRendering(true);
    } catch (err) {
      setError(err.message);
    }
  };
  const openClip = (next) => {
    if (next === index) return;
    if (dirty && !window.confirm("Leave this clip? Your changes haven't been rendered.")) return;
    navigate(`/editor/${next}`);
  };

  const seconds = preview?.seconds;
  const tooLong = preview?.warning;
  const changedFromAi = clip && recipe && JSON.stringify({ ...clip.ai_recipe }) !== JSON.stringify({ ...clip.ai_recipe, ...recipe });

  if (clips && !clips.length) {
    return (
      <AppShell flow={false}>
        <PageHeading title="Clip editor" />
        {error ? <Notice>{error}</Notice> : null}
        <section className="panel empty-state">
          <h2>No clips to edit yet</h2>
          <button className="primary-button" onClick={() => navigate("/campaign")}>Start a campaign</button>
        </section>
      </AppShell>
    );
  }

  return (
    <AppShell flow={false}>
      <PageHeading
        title="Clip editor"
        aside={(
          <div className="heading-actions">
            <button className="secondary-button" onClick={undo} disabled={!past.length || rendering}>
              <Undo2 size={16} /> Undo
            </button>
            <button className="primary-button" onClick={render} disabled={(!dirty && clip?.play_url) || !recipe || rendering || Boolean(tooLong) || !preview}>
              {rendering ? <LoaderCircle className="spin" size={16} /> : <Scissors size={16} />}
              {rendering ? "Rendering clip…" : clip && !clip.play_url ? "Render clip" : dirty ? "Render changes" : "Up to date"}
            </button>
          </div>
        )}
      />

      <div className="ed-strip" role="tablist" aria-label="Clips">
        {(clips || []).map((row) => (
          <button
            key={row.index}
            role="tab"
            aria-selected={row.index === index}
            disabled={rendering}
            onClick={() => openClip(row.index)}
          >
            <b>{row.score != null ? Math.round(row.score) : "–"}</b>
            <span>
              <strong>{row.hook}</strong>
              <small>{row.seconds ? `${Math.round(row.seconds)}s` : "not rendered yet"} · from {clock(row.start)}{row.edited ? " · edited" : ""}</small>
            </span>
          </button>
        ))}
      </div>

      {error ? <Notice onClose={() => setError("")}>{error}</Notice> : null}
      {tooLong ? <Notice>{tooLong}</Notice> : null}
      {clip && !clip.word_timings ? (
        <Notice>
          This video was transcribed without exact word times, so “um” can’t be cut automatically and word cuts may be slightly off.
        </Notice>
      ) : null}
      {note ? <Notice type="success" onClose={() => setNote("")}>{note}</Notice> : null}

      {!clip || !recipe ? (
        error ? null : <div className="loading-state"><LoaderCircle className="spin" /><span>Opening clip…</span></div>
      ) : (
        <div className="ed-grid">
          <section className="ed-stage">
            <div className="ed-tabs" role="tablist" aria-label="Preview">
              <button role="tab" aria-selected={mode === "finished"} onClick={() => setMode("finished")}>Finished clip</button>
              <button role="tab" aria-selected={mode === "cut"} onClick={() => setMode("cut")}>Cut preview</button>
            </div>
            <div className={`ed-phone ${mode}`}>
              {mode === "finished" ? (
                clip.play_url
                  ? <video key={clip.play_url} src={apiUrl(clip.play_url)} controls playsInline preload="metadata" />
                  : <p>This clip has no finished video. Render it to create one.</p>
              ) : (
                <>
                  <video
                    ref={video}
                    src={apiUrl("/editor/source")}
                    playsInline
                    preload="auto"
                    onLoadedMetadata={(e) => { e.currentTarget.currentTime = playhead ?? recipe.start; }}
                    onPlay={() => setPlaying(true)}
                    onPause={() => setPlaying(false)}
                    onError={() => setError("Your browser can't play the original file. The finished clip still works.")}
                  />
                  <button className="ed-play" onClick={togglePreview} aria-label={playing ? "Pause preview" : "Play preview"}>
                    {playing ? <Pause size={20} /> : <Play size={20} />}
                  </button>
                </>
              )}
              {rendering ? <div className="ed-busy"><LoaderCircle className="spin" /><span>Rendering your changes</span></div> : null}
            </div>
            {mode === "cut" || dirty ? <p className="ed-caption">{mode === "cut" ? "Quick preview" : "Last rendered version"}</p> : null}
            {clip.footage.length ? (
              <p className="ed-caption">
                Stock video from <a href="https://www.pexels.com" target="_blank" rel="noreferrer">Pexels</a>:{" "}
                {clip.footage.map((shot, i) => (
                  <span key={shot.url}>{i ? ", " : ""}<a href={shot.url} target="_blank" rel="noreferrer">{shot.by}</a></span>
                ))}. Credit them in your post when you can.
              </p>
            ) : null}
            <details className="ed-why" open>
              <summary>Why this moment</summary>
              {clip.reason ? <p>{clip.reason}</p> : null}
              {Object.entries(SCORE_LABELS).filter(([key]) => clip.scores[key] != null).map(([key, label]) => (
                <div className="ed-score" key={key}>
                  <span>{label}</span>
                  <i><b style={{ width: `${clamp(Number(clip.scores[key]) * 10, 0, 100)}%` }} /></i>
                  <em>{clip.scores[key]}</em>
                </div>
              ))}
            </details>
          </section>

          <section className="panel ed-words">
            <header>
              <h2>Transcript</h2>
              <span className={tooLong ? "ed-length over" : "ed-length"}>{seconds != null ? `${seconds.toFixed(1)}s` : "…"}</span>
            </header>
            <Waveform
              clip={clip}
              recipe={recipe}
              ranges={ranges}
              words={words}
              playhead={mode === "cut" ? playhead : null}
              onTrim={(side, value, remember) => change({ [side]: value }, remember)}
              onSeek={seek}
            />
            <div className="ed-toolbar">
              {fixing ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    const fixes = { ...recipe.fixes };
                    if (fixing.text.trim() && fixing.text.trim() !== fixing.word.text) fixes[fixing.word.id] = fixing.text.trim();
                    else delete fixes[fixing.word.id];
                    change({ fixes });
                    setFixing(null);
                    setSelection(null);
                  }}
                >
                  <label htmlFor="ed-fix">Caption shows</label>
                  <input id="ed-fix" autoFocus maxLength={60} value={fixing.text} onChange={(e) => setFixing({ ...fixing, text: e.target.value })} />
                  <button className="primary-button compact">Save word</button>
                  <button type="button" className="icon-button" aria-label="Cancel" onClick={() => setFixing(null)}><X size={16} /></button>
                </form>
              ) : chosen.length ? (
                <>
                  {chosen.every(isRemoved)
                    ? <button onClick={restoreChosen}><RotateCcw size={15} /> Restore</button>
                    : <button onClick={cutChosen}><Scissors size={15} /> Cut</button>}
                  <button onClick={startHere}><ArrowLeftToLine size={15} /> Start here</button>
                  <button onClick={endHere}><ArrowRightToLine size={15} /> End here</button>
                  {chosen.length === 1 ? (
                    <button onClick={() => setFixing({ word: chosen[0], text: recipe.fixes[chosen[0].id] || chosen[0].text })}>
                      <Pencil size={15} /> Fix caption
                    </button>
                  ) : null}
                  <button onClick={() => { setSelection(null); seek(chosen[0].start); }}><Play size={15} /> Go to</button>
                </>
              ) : (
                <p>Select words to edit</p>
              )}
            </div>
            <div
              className="ed-text"
              ref={transcript}
              onPointerMove={(e) => {
                if (!dragging.current) return;
                const id = document.elementFromPoint(e.clientX, e.clientY)?.dataset?.word;
                if (id != null) setSelection((s) => (s && s.to !== Number(id) ? { ...s, to: Number(id) } : s));
              }}
            >
              {(() => {
                let n = -1;
                const lo = selection ? Math.min(selection.from, selection.to) : -1;
                const hi = selection ? Math.max(selection.from, selection.to) : -2;
                return clip.lines.map((line) => {
                  const outside = line.every((w) => middle(w) < recipe.start || middle(w) >= recipe.end);
                  return (
                    <p key={line[0].id} className={outside ? "outside" : ""}>
                      <time>{clock(line[0].start)}</time>
                      <span>
                        {line.map((word) => {
                          n += 1;
                          const i = n;
                          const mid = middle(word);
                          const inWindow = mid >= recipe.start && mid < recipe.end;
                          const removed = inWindow && isRemoved(word);
                          const auto = inWindow && !removed && ranges.length > 0 && !ranges.some(([a, b]) => mid >= a && mid < b);
                          const fixed = recipe.fixes[word.id];
                          const state = [
                            !inWindow && "off", removed && "cut", auto && "auto", fixed && "fixed",
                            i >= lo && i <= hi && "picked",
                            mode === "cut" && playhead >= word.start && playhead < word.end && "now",
                          ].filter(Boolean).join(" ");
                          return (
                            <button
                              type="button"
                              key={word.id}
                              data-word={i}
                              className={state}
                              aria-pressed={i >= lo && i <= hi}
                              title={auto ? "Filler word, cut automatically" : undefined}
                              onPointerDown={(e) => {
                                e.currentTarget.releasePointerCapture?.(e.pointerId);
                                dragging.current = e.pointerType === "mouse";
                                setFixing(null);
                                // Shift-click, or a second tap on a touch screen, extends the selection.
                                const extend = selection && (e.shiftKey || e.pointerType !== "mouse");
                                setSelection(extend ? { from: selection.from, to: i } : { from: i, to: i });
                              }}
                              onClick={(e) => { if (e.detail === 0) setSelection({ from: i, to: i }); }}
                            >
                              {fixed || word.text}
                            </button>
                          );
                        })}
                      </span>
                    </p>
                  );
                });
              })()}
            </div>
          </section>

          <section className="panel ed-style" aria-label="Look">
            <fieldset disabled={rendering}>
              <div className="ed-field">
                <label className="ed-label" htmlFor="ed-title"><AlignLeft size={15} /> Opening title</label>
                <input
                  id="ed-title"
                  maxLength={80}
                  value={recipe.title}
                  placeholder="No title"
                  onFocus={() => change({}, true)}
                  onChange={(e) => change({ title: e.target.value }, false)}
                />
              </div>
              <Choices label="Framing" options={FRAMING} value={recipe.layout} onChange={(layout) => change({ layout })} />
              <Choices label="Pauses" options={PACE} value={recipe.cut_level} onChange={(cut_level) => change({ cut_level })} />
              <Switch label="Cut “um” and “uh”" checked={recipe.drop_fillers} onChange={(drop_fillers) => change({ drop_fillers })} />
              <Switch label="Punch-in zooms" checked={recipe.zooms} onChange={(zooms) => change({ zooms })} />
              <hr />
              <Choices label="Effects" options={EFFECTS} value={recipe.effects} onChange={(effects) => change({ effects })} />
              {recipe.effects !== "off" ? (
                <>
                  <Switch label="Number cards and sketch board" checked={recipe.graphics} onChange={(graphics) => change({ graphics })} />
                  <Switch label="Sound effects" checked={recipe.sfx} onChange={(sfx) => change({ sfx })} />
                  {clip.has_music
                    ? <Switch label="Background music" checked={recipe.music} onChange={(music) => change({ music })} />
                    : <p className="ed-setup">For background music, put your own tracks in the <code>assets/music</code> folder.</p>}
                  {clip.has_broll
                    ? <Switch label="Stock video" checked={recipe.broll} onChange={(broll) => change({ broll })} />
                    : <p className="ed-setup">For stock video, add a free <code>PEXELS_API_KEY</code> to your <code>.env</code> file.</p>}
                  {preview?.effects?.length ? (
                    <details className="ed-events">
                      <summary>{preview.effects.filter((e) => !e.hidden).length} effects in this clip</summary>
                      <ul>
                        {preview.effects.map((event) => (
                          <li key={event.id}>
                            <button type="button" className="ed-event-time" onClick={() => seek(event.src)} aria-label={`Go to ${clock(event.at)}`}>{clock(event.at)}</button>
                            <label>
                              <span>{EFFECT_NAMES[event.type]}<small>{event.label}</small></span>
                              <input
                                type="checkbox"
                                checked={!event.hidden}
                                onChange={(e) => change({
                                  hidden: e.target.checked
                                    ? recipe.hidden.filter((id) => id !== event.id)
                                    : [...recipe.hidden, event.id],
                                })}
                              />
                            </label>
                          </li>
                        ))}
                      </ul>
                    </details>
                  ) : null}
                </>
              ) : null}
              <hr />
              <Switch label="Captions" checked={recipe.captions} onChange={(captions) => change({ captions })} />
              {recipe.captions ? (
                <>
                  {clip.has_hindi ? <Switch label="Hindi in English letters" checked={recipe.roman} onChange={(roman) => change({ roman })} /> : null}
                  <Choices label="Caption style" options={CAPTION_STYLES} value={recipe.caption_style} onChange={(caption_style) => change({ caption_style })} />
                  <Choices label="Caption size" options={CAPTION_SIZES} value={recipe.caption_size} onChange={(caption_size) => change({ caption_size })} />
                  {recipe.caption_style === "kinetic" ? (
                    <>
                      <Choices label="Key word look" options={CAPTION_LOOKS} value={recipe.caption_topic} onChange={(caption_topic) => change({ caption_topic })} />
                    </>
                  ) : null}
                  <div className={`ed-sample ${recipe.caption_style}`} aria-hidden="true">
                    <Captions size={15} />
                    {recipe.caption_style === "single"
                      ? <b style={{ color: recipe.accent }}>word</b>
                      : recipe.caption_style === "kinetic"
                        ? <span>every <span style={{ color: recipe.accent }}>word</span> <b className="big" style={{ color: CAPTION_LOOKS.find((l) => l.id === recipe.caption_topic)?.color || "#FFC53D" }}>LANDS</b></span>
                        : <span>every <b style={{ color: recipe.accent }}>word</b> lands</span>}
                  </div>
                  <div className="ed-field">
                    <span className="ed-label">Highlight colour</span>
                    <div className="ed-swatches">
                      {ACCENTS.map(([color, name]) => (
                        <button
                          type="button"
                          key={color}
                          style={{ background: color }}
                          aria-label={name}
                          aria-pressed={recipe.accent.toUpperCase() === color}
                          onClick={() => change({ accent: color })}
                        />
                      ))}
                    </div>
                  </div>
                </>
              ) : null}
              <button type="button" className="text-button" disabled={!changedFromAi} onClick={() => change({ ...clip.ai_recipe })}>
                <RotateCcw size={15} /> Back to the AI edit
              </button>
            </fieldset>
          </section>
        </div>
      )}
    </AppShell>
  );
}
