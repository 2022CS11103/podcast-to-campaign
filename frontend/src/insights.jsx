import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ChevronRight, LoaderCircle, Plus, Scissors } from "lucide-react";
import { creatorApi } from "./api";
import "./insights.css";

const clock = (seconds) => {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const rest = `${String(Math.floor((total % 3600) / 60)).padStart(h ? 2 : 1, "0")}:${String(total % 60).padStart(2, "0")}`;
  return h ? `${h}:${rest}` : rest;
};

/** "1:02:03", "2:03" or "45" to seconds. NaN when it isn't a time. */
function toSeconds(text) {
  const parts = String(text).trim().split(":");
  if (parts.length > 3 || parts.some((p) => !/^\d+(\.\d+)?$/.test(p))) return NaN;
  return parts.reduce((sum, p) => sum * 60 + Number(p), 0);
}

/** The episode as one thin line. Hover or tab to a pill to see what it is. */
function Timeline({ chapters, moments, seconds, onOpen }) {
  const box = useRef(null);
  const [head, setHead] = useState(null);
  const [active, setActive] = useState(null);
  const at = (t) => Math.min(100, Math.max(0, (t / seconds) * 100));
  const chapter = head == null ? null : chapters.findLast((c) => c.start <= head) || chapters[0];
  const shown = active != null ? moments[active] : null;
  const where = shown ? (shown.start + shown.end) / 2 : head;

  const move = (event) => {
    const rect = box.current.getBoundingClientRect();
    setHead(Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)) * seconds);
  };
  // Keep the label inside the page at both ends.
  const place = (t) => {
    const x = at(t);
    return { left: `${x}%`, transform: `translateX(-${x < 15 ? 0 : x > 85 ? 100 : 50}%)` };
  };

  return (
    <div className="in-line" ref={box} onPointerMove={move} onPointerLeave={() => { setHead(null); setActive(null); }}>
      <div className="in-track" aria-hidden="true">
        {chapters.map((c, i) => (
          <i key={c.start} className={c === chapter ? "near" : ""} style={{ flexGrow: Math.max(1, (chapters[i + 1]?.start ?? seconds) - (i ? c.start : 0)), flexBasis: 0 }} />
        ))}
      </div>
      {moments.map((m, i) => (
        <button
          type="button"
          key={i}
          className={m.clip ? "in-mark used" : "in-mark"}
          style={{ left: `${at(m.start)}%`, width: `${at(m.end) - at(m.start)}%` }}
          aria-label={`${m.hook}, ${clock(m.start)} to ${clock(m.end)}${m.score != null ? `, score ${Math.round(m.score)}` : ""}${m.clip ? ", made into a clip" : ""}`}
          onPointerEnter={() => setActive(i)}
          onPointerLeave={() => setActive(null)}
          onFocus={() => setActive(i)}
          onBlur={() => setActive(null)}
          onClick={() => onOpen(i)}
        />
      ))}
      {head != null ? <span className="in-head" style={{ left: `${at(head)}%` }} /> : null}
      {where != null ? (
        <div className="in-tip" style={place(where)} aria-hidden="true">
          <strong>{shown ? shown.hook : chapter?.title}</strong>
          <span>
            {shown
              ? `${clock(shown.start)}–${clock(shown.end)}${shown.score != null ? ` · score ${Math.round(shown.score)}` : ""}`
              : clock(head)}
          </span>
        </div>
      ) : null}
    </div>
  );
}

export function InsightsPage({ AppShell, PageHeading, Notice }) {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [picked, setPicked] = useState(null);
  const [form, setForm] = useState({ start: "", end: "", title: "" });

  const load = useCallback(() => {
    creatorApi.insights().then(setData).catch((err) => (err.status === 404 ? setMissing(true) : setError(err.message)));
  }, []);
  useEffect(load, [load]);

  const make = async (start, end, title) => {
    setBusy(true);
    setError("");
    try {
      const { index } = await creatorApi.createClip({ start, end, title });
      navigate(`/editor/${index}`);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };
  const submit = (event) => {
    event.preventDefault();
    const start = toSeconds(form.start);
    const end = toSeconds(form.end);
    if (Number.isNaN(start) || Number.isNaN(end)) return setError("Write times like 4:30 or 1:04:30.");
    if (end <= start) return setError("The end has to be after the start.");
    if (end - start > 177) return setError("A clip can be up to 3 minutes. Pick a shorter part.");
    return make(start, end, form.title);
  };

  if (!data) {
    return (
      <AppShell flow={false}>
        <PageHeading title="Insights" description="What the AI understood about your video." />
        {error ? <Notice>{error}</Notice> : null}
        {missing ? (
          <section className="panel empty-state">
            <h2>No video analysed yet</h2>
            <p>Generate a campaign and its summary, chapters and best moments appear here.</p>
            <button className="primary-button" onClick={() => navigate("/campaign")}>Start a campaign</button>
          </section>
        ) : error ? null : <div className="loading-state"><LoaderCircle className="spin" /><span>Loading insights…</span></div>}
      </AppShell>
    );
  }

  const { map, moments, seconds } = data;
  const chapters = map?.chapters?.length
    ? map.chapters
    : [{ start: 0, end: seconds, title: "Full video", summary: "", potential: 0 }];
  const openMoment = (i) => {
    setPicked(i);
    document.getElementById(`moment-${i}`)?.scrollIntoView({
      block: "center",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    });
  };
  const momentsIn = (chapter, i) => moments.map((m, n) => ({ ...m, n })).filter((m) =>
    m.start >= (i ? chapter.start : 0) && m.start < (chapters[i + 1]?.start ?? Infinity));

  return (
    <AppShell flow={false}>
      <PageHeading title={map?.title || "Insights"} description={map?.summary} />
      {error ? <Notice onClose={() => setError("")}>{error}</Notice> : null}
      {!map ? <Notice>There is no summary because only the best parts of this video were checked. Choose Thorough speed on the Content page to get one.</Notice> : null}

      <Timeline chapters={chapters} moments={moments} seconds={seconds} onOpen={openMoment} />
      <p className="in-key"><i className="used" /> Made into a clip <i /> Found, not used</p>

      <div className="in-grid">
        <section>
          {chapters.map((chapter, i) => {
            const found = momentsIn(chapter, i);
            return (
              <article className="in-chapter" key={chapter.start}>
                <time>{clock(chapter.start)}</time>
                <div>
                  <header>
                    <h2>{chapter.title}</h2>
                    {map ? <span className={chapter.potential >= 8 ? "badge high" : "badge"} title="How likely this chapter holds a clip people share">Clip potential {chapter.potential}/10</span> : null}
                  </header>
                  {chapter.summary ? <p>{chapter.summary}</p> : null}
                  {found.map((m) => (
                    <div className={picked === m.n ? "in-moment picked" : "in-moment"} id={`moment-${m.n}`} key={m.n}>
                      <span className={m.score >= 80 ? "badge high" : "badge"} title="Score out of 100">{m.score != null ? Math.round(m.score) : "–"}</span>
                      <div>
                        <strong>{m.hook}</strong>
                        <small><time>{clock(m.start)}–{clock(m.end)}</time>{m.reason}</small>
                      </div>
                      {m.clip ? (
                        <button className="secondary-button" onClick={() => navigate(`/editor/${m.clip}`)}><Scissors size={15} /> Edit clip</button>
                      ) : (
                        <button className="secondary-button" disabled={busy} onClick={() => make(m.start, m.end, m.hook)}><Plus size={15} /> Make clip</button>
                      )}
                    </div>
                  ))}
                  <button
                    className="in-pick"
                    onClick={() => {
                      setForm({ start: clock(chapter.start), end: clock(Math.min(chapter.end, chapter.start + 60)), title: chapter.title });
                      document.getElementById("in-start")?.focus();
                    }}
                  >
                    Choose a part of this chapter <ChevronRight size={15} />
                  </button>
                </div>
              </article>
            );
          })}
        </section>

        <aside>
          <form className="panel in-side" onSubmit={submit}>
            <h2>Make your own clip</h2>
            <p>Pick any part of the video, up to 3 minutes.</p>
            <div className="in-times">
              <label className="field"><span>Start</span><input id="in-start" required value={form.start} placeholder="4:30" onChange={(e) => setForm({ ...form, start: e.target.value })} /></label>
              <label className="field"><span>End</span><input required value={form.end} placeholder="5:10" onChange={(e) => setForm({ ...form, end: e.target.value })} /></label>
            </div>
            <label className="field"><span>Title</span><input maxLength={80} value={form.title} placeholder="Shown at the start" onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
            <button className="primary-button full" disabled={busy}>
              {busy ? <LoaderCircle className="spin" size={16} /> : <Scissors size={16} />} Open in editor
            </button>
          </form>
          {map?.ideas?.length ? (
            <div className="panel in-side"><h2>Main ideas</h2><ul>{map.ideas.map((idea) => <li key={idea}>{idea}</li>)}</ul></div>
          ) : null}
          {map?.speakers?.length ? (
            <div className="panel in-side"><h2>Speakers</h2>{map.speakers.map((s) => <p key={s.name}><strong>{s.name}</strong>{s.role ? ` · ${s.role}` : ""}</p>)}</div>
          ) : null}
        </aside>
      </div>
    </AppShell>
  );
}
