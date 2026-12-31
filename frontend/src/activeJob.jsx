import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ArrowRight, Check, LoaderCircle, TriangleAlert, X } from "lucide-react";
import { creatorApi } from "./api";
import { PROCESSING_STEPS } from "./campaign";

const ActiveJobContext = createContext({ job: null, ended: null, refresh: async () => null, begin: () => {}, dismiss: () => {}, seen: () => {} });
const RUNNING_MS = 5000;
const IDLE_MS = 30000;

/** One place that knows whether a campaign is being made. The server is asked, so a refresh or a new tab knows too. */
export function ActiveJobProvider({ children }) {
  const [job, setJob] = useState(null);
  const [ended, setEnded] = useState(null);
  const running = useRef("");
  const started = useRef(0);
  const pathname = useLocation().pathname;
  // The progress page asks for itself, so asking twice there is waste.
  const pace = job && !pathname.startsWith("/processing") ? RUNNING_MS : IDLE_MS;

  const refresh = useCallback(async () => {
    const asked = started.current;
    let next;
    try {
      next = await creatorApi.activeJob();
    } catch {
      return undefined; // Server not reachable: keep what is on screen.
    }
    // Asked before the campaign was started, answered after: out of date.
    if (asked !== started.current) return undefined;
    if (next?.job_id) {
      running.current = next.job_id;
      setEnded(null);
      setJob(next);
      return next;
    }
    const last = running.current;
    running.current = "";
    setJob(null);
    if (last) {
      creatorApi.status(last)
        .then((final) => setEnded({ job_id: last, status: final.status }))
        .catch(() => setEnded({ job_id: last, status: "lost" }));
    }
    return null;
  }, []);

  useEffect(() => {
    const back = () => document.visibilityState === "visible" && refresh();
    refresh();
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [refresh]);

  useEffect(() => {
    const timer = setInterval(() => document.visibilityState === "visible" && refresh(), pace);
    return () => clearInterval(timer);
  }, [refresh, pace]);

  const begin = useCallback((jobId) => {
    started.current += 1;
    running.current = jobId;
    setEnded(null);
    setJob({ job_id: jobId, status: "queued", progress_percent: 0, step_index: 0 });
  }, []);
  const dismiss = useCallback(() => setEnded(null), []);
  /** The person watched it finish, so no page needs to announce it again. */
  const seen = useCallback(() => {
    started.current += 1;
    running.current = "";
    setJob(null);
    setEnded(null);
  }, []);

  return <ActiveJobContext.Provider value={{ job, ended, refresh, begin, dismiss, seen }}>{children}</ActiveJobContext.Provider>;
}

export function useActiveJob() {
  return useContext(ActiveJobContext);
}

/** Shown on every page except Processing, so a running campaign is never out of sight. */
export function ActiveJobBar() {
  const { job, ended, dismiss } = useActiveJob();
  const navigate = useNavigate();
  const path = useLocation().pathname;
  if (path.startsWith("/processing")) return null;

  if (job) {
    const percent = job.progress_percent || 0;
    const step = PROCESSING_STEPS[Math.max((job.step_index || 1) - 1, 0)];
    return (
      <button type="button" className="job-bar" onClick={() => navigate(`/processing/${job.job_id}`)}>
        <LoaderCircle className="spin" size={18} />
        <span className="job-bar-text">
          <strong>{job.status === "stopping" ? "Stopping your campaign" : "Your campaign is being made"}</strong>
          <small>{percent}% · {step?.label}</small>
        </span>
        <span className="job-bar-go">View progress <ArrowRight size={15} /></span>
        <i style={{ width: `${percent}%` }} />
      </button>
    );
  }
  if (!ended || path.startsWith("/complete")) return null;
  const good = ended.status === "completed" || ended.status === "stopped";
  const text = good ? "Your campaign is ready"
    : ended.status === "lost" ? "The server was restarted, so the campaign stopped" : "The campaign stopped with an error";
  return (
    <div className="job-bar ended" role="status">
      {good ? <Check size={18} /> : <TriangleAlert size={18} />}
      <span className="job-bar-text"><strong>{text}</strong></span>
      <button
        type="button"
        className="secondary-button"
        onClick={() => {
          dismiss();
          navigate(good ? "/results/latest" : ended.status === "lost" ? "/campaign" : `/processing/${ended.job_id}`);
        }}
      >
        {good ? "Open library" : ended.status === "lost" ? "Start again" : "See what happened"}
      </button>
      <button type="button" className="icon-button" onClick={dismiss} aria-label="Dismiss"><X size={16} /></button>
    </div>
  );
}
