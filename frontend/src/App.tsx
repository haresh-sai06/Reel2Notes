import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { marked } from "marked";
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Clock,
  Eye,
  EyeOff,
  FileUp,
  FileVideo,
  HelpCircle,
  Link2,
  Network,
  Play,
  RotateCcw,
  Search,
  Upload,
  XCircle,
} from "lucide-react";

const STAGES = [
  "transcribe",
  "frames",
  "ocr",
  "understand",
  "resolve",
  "write",
  "verify",
  "publish",
] as const;

type Level = "beginner" | "intermediate" | "deep";
type ViewerMode = Level | "quiz";
type WorkspaceTab = "notes" | "graph";

interface CookiesInfo {
  configured: boolean;
  age_days: number | null;
  stale: boolean;
}

function formatCookieAge(days: number | null | undefined): string {
  if (days === null || days === undefined) return "saved";
  if (days < 1) return "saved today";
  const whole = Math.floor(days);
  return `saved ${whole} day${whole === 1 ? "" : "s"} ago`;
}

interface QuizItem {
  question: string;
  answer: string;
}

interface StageRun {
  stage: string;
  status: "pending" | "running" | "succeeded" | "failed";
  attempts: number;
  error?: string | null;
}

interface Job {
  sha256: string;
  path: string;
  status: string;
  stages: StageRun[];
}

interface NoteSummary {
  slug: string;
  title: string;
  status?: string;
  grounding_score?: number;
  tags?: string[];
  prerequisites?: string[];
  related?: string[];
}

interface NoteDetail extends NoteSummary {
  markdown?: string;
  body?: string;
}

interface SearchMatch {
  concept: string;
  note: string;
  similarity: number;
}

function splitLevel(body: string, level: Level): string {
  const headings: Record<Level, string> = {
    beginner: "## Beginner",
    intermediate: "## Intermediate",
    deep: "## Deep",
  };
  const target = headings[level];
  const idx = body.indexOf(target);
  if (idx === -1) return body;
  const rest = body.slice(idx);
  const next = rest.slice(target.length).search(/\n## (Beginner|Intermediate|Deep)\b/);
  return next === -1 ? rest : rest.slice(0, target.length + next);
}

function renderNoteHtml(markdown: string): string {
  const html = marked.parse(markdown, { async: false }) as string;
  return html
    .replace(/\[reel\]/g, '<span class="tag-reel">reel</span>')
    .replace(/\[background\]/g, '<span class="tag-bg">background</span>')
    .replace(/\[needs-check\]/g, '<span class="tag-check">needs-check</span>');
}

function extractQuizItems(markdown: string): QuizItem[] {
  if (!markdown) return [];
  const items: QuizItem[] = [];
  const seen = new Set<string>();
  const pushItem = (q: string, a: string) => {
    const question = q.replace(/^\s*[-*\d.)]+\s*/, "").replace(/^\*\*Q:\*\*\s*/i, "").trim();
    const answer = a.replace(/^\s*[-*]+\s*/, "").replace(/^\*\*A:\*\*\s*/i, "").trim();
    if (!question || seen.has(question)) return;
    seen.add(question);
    items.push({ question, answer: answer || "Review the note section above for details." });
  };

  // 1. <details><summary>Question</summary>Answer</details>
  const detailsRe = /<details>\s*<summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/gi;
  let m: RegExpExecArray | null;
  while ((m = detailsRe.exec(markdown)) !== null) {
    pushItem(m[1], m[2]);
  }

  // 2. Sections like ## Self-Check, ## Interview Questions, ## Quiz
  const lines = markdown.split(/\r?\n/);
  let inQuizSection = false;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^#{1,4}\s+/.test(line)) {
      inQuizSection = /self[- ]?check|interview|quiz|check yourself/i.test(line);
      continue;
    }
    const qaMatch = line.match(/^\s*(?:[-*]\s*)?\*\*Q:\*\*\s*(.+)$/i);
    if (qaMatch) {
      const nextLine = lines[i + 1] ?? "";
      const aMatch = nextLine.match(/^\s*(?:[-*]\s*)?\*\*A:\*\*\s*(.+)$/i);
      if (aMatch) {
        pushItem(qaMatch[1], aMatch[1]);
        i++;
        continue;
      }
      pushItem(qaMatch[1], nextLine);
      continue;
    }
    if (inQuizSection && /\?\s*$/.test(line.trim())) {
      const answerLines: string[] = [];
      let j = i + 1;
      while (j < lines.length && lines[j].trim() && !/^#{1,4}\s+/.test(lines[j]) && !/\?\s*$/.test(lines[j].trim())) {
        answerLines.push(lines[j].trim());
        j++;
      }
      pushItem(line, answerLines.join(" "));
      i = j - 1;
    }
  }
  return items;
}

function basename(p: string): string {
  return p.split(/[\\/]/).pop() || p;
}

export default function App() {
  const [authState, setAuthState] = useState<"checking" | "signedOut" | "signedIn">("checking");
  const [authEnabled, setAuthEnabled] = useState(false);
  const [authError, setAuthError] = useState("");
  const [authPending, setAuthPending] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [notes, setNotes] = useState<NoteSummary[]>([]);
  const [selectedNote, setSelectedNote] = useState<NoteDetail | null>(null);
  const [level, setLevel] = useState<Level>("beginner");
  const [viewerMode, setViewerMode] = useState<ViewerMode>("beginner");
  const [workspaceTab, setWorkspaceTab] = useState<WorkspaceTab>("notes");
  const [revealedCards, setRevealedCards] = useState<Record<number, boolean>>({});
  const [graphFocusSlug, setGraphFocusSlug] = useState<string | null>(null);
  const [caption, setCaption] = useState("");
  const [reelUrl, setReelUrl] = useState("");
  const [browserCookies, setBrowserCookies] = useState("");
  const [cookiesInfo, setCookiesInfo] = useState<CookiesInfo | null>(null);
  const [autoRun, setAutoRun] = useState(true);
  const [copiedBookmarklet, setCopiedBookmarklet] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const [dragOver, setDragOver] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchMatch[] | null>(null);
  const [runningBatch, setRunningBatch] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let active = true;
    fetch("/api/auth/status")
      .then(async (res) => {
        if (!res.ok) throw new Error(`Authentication check failed (${res.status})`);
        return res.json();
      })
      .then((status: { enabled: boolean; authenticated: boolean }) => {
        if (active) {
          setAuthEnabled(status.enabled);
          setAuthState(!status.enabled || status.authenticated ? "signedIn" : "signedOut");
        }
      })
      .catch(() => {
        if (active) {
          setAuthError("We couldn't reach the sign-in service. Check your connection and try again.");
          setAuthState("signedOut");
        }
      });
    return () => {
      active = false;
    };
  }, []);

  async function handleLogin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAuthError("");
    setAuthPending(true);
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!res.ok) {
        setAuthError(res.status === 401 ? "That username and password don't match." : "Sign-in failed. Please try again.");
        return;
      }
      setPassword("");
      setAuthEnabled(true);
      setAuthState("signedIn");
    } catch {
      setAuthError("We couldn't reach the sign-in service. Check your connection and try again.");
    } finally {
      setAuthPending(false);
    }
  }

  async function handleLogout() {
    try {
      const res = await fetch("/api/auth/logout", { method: "POST" });
      if (!res.ok) throw new Error(`Sign-out failed (${res.status})`);
      setPassword("");
      setAuthState("signedOut");
      setAuthError("");
    } catch {
      setAuthError("Sign out failed. Please check your connection and try again.");
    }
  }

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const reelParam = params.get("reel");
    if (!reelParam) return;
    window.history.replaceState({}, "", window.location.pathname);
    setReelUrl(reelParam);
    setStatusMsg("Downloading reel from bookmarklet…");
    fetch("/upload-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: reelParam, caption: "", cookies_from_browser: "", auto_run: true }),
    })
      .then(async (res) => {
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        setReelUrl("");
        setStatusMsg(`Added ${data.added?.length ?? 0}, duplicates ${data.duplicates?.length ?? 0} · pipeline started`);
        refreshJobs();
      })
      .catch((err) => setStatusMsg(`Error: ${err.message}`));
  }, []);

  async function refreshJobs() {
    try {
      const res = await fetch("/jobs");
      if (res.status === 401) {
        setAuthState("signedOut");
        return;
      }
      if (res.ok) setJobs(await res.json());
    } catch {
      /* ignore transient poll errors */
    }
  }

  async function refreshNotes() {
    try {
      const res = await fetch("/notes");
      if (res.status === 401) {
        setAuthState("signedOut");
        return;
      }
      if (res.ok) setNotes(await res.json());
    } catch {
      /* ignore */
    }
  }

  async function openNote(slug: string) {
    const res = await fetch(`/notes/${encodeURIComponent(slug)}`);
    if (res.ok) {
      setSelectedNote(await res.json());
    }
  }

  useEffect(() => {
    if (authState !== "signedIn") return;
    refreshJobs();
    refreshNotes();
    refreshCookies();
    const id = setInterval(() => {
      refreshJobs();
      refreshNotes();
    }, 4000);
    return () => clearInterval(id);
  }, [authState]);

  async function handleUploadFiles(files: FileList | null) {
    if (!files || files.length === 0) return;
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append("files", f, f.name));
    fd.append("caption", caption);
    fd.append("auto_run", String(autoRun));
    setStatusMsg(`Uploading ${files.length} file(s)…`);
    const res = await fetch("/upload", { method: "POST", body: fd });
    const data = await res.json();
    setStatusMsg(
      `Added ${data.added?.length ?? 0}, duplicates ${data.duplicates?.length ?? 0}${
        data.auto_started ? " · pipeline started" : ""
      }`
    );
    refreshJobs();
  }

  async function handleFetchUrl() {
    const url = reelUrl.trim();
    if (!url) return;
    setStatusMsg("Downloading reel…");
    const res = await fetch("/upload-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        caption,
        cookies_from_browser: browserCookies,
        auto_run: autoRun,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      setStatusMsg(`Error: ${data.detail || res.status}`);
      return;
    }
    setReelUrl("");
    setStatusMsg(
      `Added ${data.added?.length ?? 0}, duplicates ${data.duplicates?.length ?? 0}${
        data.auto_started ? " · pipeline started" : ""
      }`
    );
    refreshJobs();
  }

  async function refreshCookies() {
    try {
      const res = await fetch("/api/cookies");
      if (res.ok) setCookiesInfo(await res.json());
    } catch {
      /* ignore */
    }
  }

  async function handleCookiesUpload(files: FileList | null) {
    const file = files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file, file.name);
    const res = await fetch("/api/cookies", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) {
      setStatusMsg(`Error: ${data.detail || res.status}`);
      return;
    }
    setCookiesInfo({ configured: true, age_days: data.age_days ?? 0, stale: Boolean(data.stale) });
    setStatusMsg(`cookies.txt saved on server (${data.bytes} bytes)`);
  }

  async function handleRunAll() {
    setRunningBatch(true);
    setStatusMsg("Batch started in background…");
    await fetch("/run", { method: "POST" });
    setTimeout(() => {
      setRunningBatch(false);
      refreshJobs();
    }, 1500);
  }

  async function handleRetry(sha: string) {
    await fetch(`/jobs/${sha}/retry`, { method: "POST" });
    setStatusMsg(`Reset failed stages for ${sha.slice(0, 8)}`);
    refreshJobs();
  }

  async function handleSearch(q: string) {
    setSearchQuery(q);
    if (!q.trim()) {
      setSearchResults(null);
      return;
    }
    const res = await fetch(`/search?q=${encodeURIComponent(q.trim())}&k=5`);
    if (res.ok) {
      const data = await res.json();
      setSearchResults(data.matches || []);
    }
  }

  const bookmarkletHref = useMemo(() => {
    const origin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8000";
    return `javascript:void(window.open(${JSON.stringify(origin + "/?reel=")}+encodeURIComponent(location.href),'_blank'))`;
  }, []);

  const reviewQueue = useMemo(
    () => notes.filter((n) => n.status === "needs_review"),
    [notes]
  );

  const renderedNoteHtml = useMemo(() => {
    if (!selectedNote) return "";
    const raw = selectedNote.body || selectedNote.markdown || "";
    return renderNoteHtml(splitLevel(raw, level));
  }, [selectedNote, level]);

  const quizItems = useMemo(() => {
    if (!selectedNote) return [];
    const raw = selectedNote.body || selectedNote.markdown || "";
    return extractQuizItems(raw);
  }, [selectedNote]);

  const graphData = useMemo(() => {
    const published = notes.filter((n) => n.status !== "draft");
    const slugSet = new Set(published.map((n) => n.slug));
    const count = published.length || 1;
    const radius = Math.min(180, Math.max(110, count * 22));
    const cx = 320;
    const cy = 220;

    const nodes = published.map((n, idx) => {
      const angle = (2 * Math.PI * idx) / count - Math.PI / 2;
      return {
        ...n,
        x: count === 1 ? cx : cx + radius * Math.cos(angle),
        y: count === 1 ? cy : cy + radius * Math.sin(angle),
      };
    });

    const bySlug = new Map(nodes.map((n) => [n.slug, n]));
    const edges: { from: string; to: string; kind: "prereq" | "related" }[] = [];

    for (const n of published) {
      for (const p of n.prerequisites || []) {
        if (slugSet.has(p) && p !== n.slug) {
          edges.push({ from: p, to: n.slug, kind: "prereq" });
        }
      }
      for (const r of n.related || []) {
        if (slugSet.has(r) && r !== n.slug) {
          edges.push({ from: n.slug, to: r, kind: "related" });
        }
      }
    }

    return { nodes, edges, bySlug };
  }, [notes]);

  if (authState !== "signedIn") {
    return (
      <main className="signin-screen">
        <div className="signin-grain" aria-hidden="true" />
        <section className="signin-card" aria-labelledby="signin-heading">
          <a className="signin-wordmark" href="/" aria-label="reel2notes home">
            reel<span>2</span>notes<span className="wordmark-period">.</span>
          </a>
          <div className="signin-visual" aria-hidden="true">
            <div className="film-frame">
              <span className="film-frame-index">FRAME 001 / 008</span>
              <span className="film-frame-mark">R<span>2</span>N</span>
              <span className="film-frame-caption">A library for what<br />caught your eye.</span>
              <div className="film-orbit film-orbit-one" />
              <div className="film-orbit film-orbit-two" />
              <div className="film-spark" />
            </div>
            <div className="film-caption-row">
              <span>CAPTURE</span><i /><span>UNDERSTAND</span><i /><span>REMEMBER</span>
            </div>
          </div>
          <div className="signin-copy">
            <p className="eyebrow"><span className="status-dot" /> PRIVATE STUDY SPACE</p>
            <h1 id="signin-heading">
              Keep the ideas<br />that <em>stay with you.</em>
            </h1>
            <p className="signin-intro">Sign in to pick up where your curiosity left off.</p>
          </div>
          {authState === "checking" ? (
            <div className="signin-loading" role="status">Checking your session<span className="loading-dots">...</span></div>
          ) : (
            <form className="signin-form" onSubmit={handleLogin}>
              <label htmlFor="signin-username">Username</label>
              <input
                autoComplete="username"
                autoFocus
                id="signin-username"
                maxLength={256}
                onChange={(event) => setUsername(event.target.value)}
                required
                value={username}
              />
              <label htmlFor="signin-password">Password</label>
              <input
                autoComplete="current-password"
                id="signin-password"
                maxLength={256}
                onChange={(event) => setPassword(event.target.value)}
                required
                type="password"
                value={password}
              />
              {authError && <p className="signin-error" role="alert">{authError}</p>}
              <button className="signin-submit" disabled={authPending} type="submit">
                <span>{authPending ? "Opening your library" : "Enter your library"}</span>
                <span aria-hidden="true">{authPending ? "…" : "↗"}</span>
              </button>
            </form>
          )}
          <footer className="signin-footer">
            <span>NO FEED. JUST WHAT YOU CHOOSE TO KEEP.</span>
            <span>REEL2NOTES <i>©</i> 2026</span>
          </footer>
        </section>
      </main>
    );
  }

  return (
    <div className="portal-shell min-h-screen bg-[#111214] text-[#ECEEF2] flex flex-col">
      {/* Top Bar */}
      <header className="portal-topbar h-12 border-b border-white/[0.08] px-6 flex items-center justify-between bg-[#141619]">
        <div className="portal-brand-row flex items-center gap-3">
          <span className="portal-monogram">r<span>2</span>n</span>
          <span className="portal-wordmark">reel<span>2</span>notes<span className="wordmark-period">.</span></span>
          <span className="portal-edition">PRIVATE STUDY SPACE</span>
          <div className="portal-tabs ml-4 flex items-center gap-1 bg-[#111214] p-0.5 rounded-md border border-white/[0.07]">
            <button
              onClick={() => setWorkspaceTab("notes")}
              className={`px-2.5 py-1 rounded text-xs transition cursor-pointer ${
                workspaceTab === "notes"
                  ? "bg-[#23262E] text-white font-medium"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Notes
            </button>
            <button
              onClick={() => setWorkspaceTab("graph")}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs transition cursor-pointer ${
                workspaceTab === "graph"
                  ? "bg-[#23262E] text-white font-medium"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              <Network className="w-3 h-3" strokeWidth={1.5} />
              Concept Graph
            </button>
          </div>
        </div>
        <div className="portal-top-actions flex items-center gap-4 text-xs text-zinc-400">
          <span className="portal-count">{String(jobs.length).padStart(2, "0")} REELS</span>
          <span className="portal-count">{String(notes.length).padStart(2, "0")} NOTES</span>
          <button
            onClick={handleRunAll}
            disabled={runningBatch}
            className="portal-run-button inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[#ECEEF2] text-[#111214] font-medium hover:bg-white transition disabled:opacity-50 cursor-pointer"
          >
            <Play className="w-3.5 h-3.5" strokeWidth={1.75} />
            Run pipeline
          </button>
          {authEnabled && (
            <button className="portal-signout" onClick={handleLogout} type="button">Sign out <span aria-hidden="true">↗</span></button>
          )}
        </div>
      </header>

      <div className="flex-1 grid grid-cols-1 lg:grid-cols-[300px_1fr] min-h-0">
        {/* Left Sidebar */}
        <aside className="portal-sidebar border-r border-white/[0.08] bg-[#141619]/60 p-4 flex flex-col gap-6 overflow-y-auto">
          {/* Ingest */}
          <section className="flex flex-col gap-3">
            <h2 className="text-xs font-medium text-zinc-400">Ingest reel</h2>

            <div
              onClick={() => fileInputRef.current?.click()}
              onDragOver={(e) => {
                e.preventDefault();
                setDragOver(true);
              }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOver(false);
                handleUploadFiles(e.dataTransfer.files);
              }}
              className={`border border-dashed rounded-lg p-4 text-center cursor-pointer transition ${
                dragOver
                  ? "border-amber-400/70 bg-amber-400/5"
                  : "border-white/[0.12] hover:border-white/25 bg-[#111214]/60"
              }`}
            >
              <Upload className="w-4 h-4 mx-auto mb-1.5 text-zinc-400" strokeWidth={1.5} />
              <p className="text-xs text-zinc-300">Drop video files or click to browse</p>
              <p className="text-[11px] text-zinc-500 mt-0.5">.mp4 .mov .mkv .webm</p>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept="video/*"
                className="hidden"
                onChange={(e) => handleUploadFiles(e.target.files)}
              />
            </div>

            <div className="flex flex-col gap-2">
              <div className="flex items-center gap-1.5">
                <Link2 className="w-3.5 h-3.5 text-zinc-500 shrink-0" strokeWidth={1.5} />
                <input
                  type="url"
                  value={reelUrl}
                  onChange={(e) => setReelUrl(e.target.value)}
                  placeholder="Paste reel URL"
                  className="w-full bg-[#111214] border border-white/[0.1] rounded-md px-2.5 py-1.5 text-xs text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-amber-400/60"
                />
              </div>
              <div className="flex gap-1.5">
                <select
                  value={browserCookies}
                  onChange={(e) => setBrowserCookies(e.target.value)}
                  className="flex-1 bg-[#111214] border border-white/[0.1] rounded-md px-2 py-1.5 text-xs text-zinc-300 focus:outline-none"
                >
                  <option value="">No cookies</option>
                  <option value="chrome">Chrome</option>
                  <option value="edge">Edge</option>
                  <option value="firefox">Firefox</option>
                  <option value="brave">Brave</option>
                </select>
                <button
                  onClick={handleFetchUrl}
                  className="px-3 py-1.5 rounded-md bg-white/[0.08] hover:bg-white/[0.14] text-xs font-medium text-zinc-200 transition cursor-pointer"
                >
                  Fetch URL
                </button>
              </div>
              <div className="flex items-center justify-between gap-2 text-[11px] text-zinc-500">
                <span className={cookiesInfo?.stale ? "text-amber-400" : ""}>
                  {cookiesInfo?.configured
                    ? `Server cookies.txt: ${formatCookieAge(cookiesInfo.age_days)}${
                        cookiesInfo.stale ? " · may be stale, re-upload" : ""
                      }`
                    : "Server cookies.txt: none"}
                </span>
                <label
                  className="flex items-center gap-1 cursor-pointer text-zinc-400 hover:text-zinc-200"
                  title="Upload a Netscape cookies.txt for login-walled posts"
                >
                  <FileUp className="w-3.5 h-3.5" strokeWidth={1.5} />
                  Upload
                  <input
                    type="file"
                    accept=".txt,text/plain"
                    className="hidden"
                    onChange={(e) => handleCookiesUpload(e.target.files)}
                  />
                </label>
              </div>
              <input
                type="text"
                value={caption}
                onChange={(e) => setCaption(e.target.value)}
                placeholder="Optional caption"
                className="w-full bg-[#111214] border border-white/[0.1] rounded-md px-2.5 py-1.5 text-xs text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-amber-400/60"
              />
              <label className="flex items-center gap-2 text-[11px] text-zinc-400 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={autoRun}
                  onChange={(e) => setAutoRun(e.target.checked)}
                  className="accent-amber-400 rounded"
                />
                Auto-run pipeline after fetch
              </label>
              <div className="pt-1 border-t border-white/[0.06] flex items-center justify-between gap-2">
                <a
                  ref={(el) => {
                    if (el) el.setAttribute("href", bookmarkletHref);
                  }}
                  onClick={(e) => e.preventDefault()}
                  title="Drag this link to your bookmarks bar"
                  className="text-[11px] px-2 py-1 rounded bg-amber-400/10 text-amber-300 border border-amber-400/25 hover:bg-amber-400/20 truncate"
                >
                  Send to reel2notes
                </a>
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard?.writeText(bookmarkletHref);
                    setCopiedBookmarklet(true);
                    setTimeout(() => setCopiedBookmarklet(false), 1800);
                  }}
                  className="text-[11px] text-zinc-400 hover:text-zinc-200 shrink-0 cursor-pointer"
                >
                  {copiedBookmarklet ? "Copied" : "Copy bookmarklet"}
                </button>
              </div>
            </div>

            {statusMsg && (
              <p className="text-[11px] text-amber-300/90 leading-snug">{statusMsg}</p>
            )}
          </section>

          {/* Semantic Search */}
          <section className="flex flex-col gap-2">
            <h2 className="text-xs font-medium text-zinc-400">Search concepts</h2>
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-zinc-500 absolute left-2.5 top-2" strokeWidth={1.5} />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => handleSearch(e.target.value)}
                placeholder="Search"
                className="w-full bg-[#111214] border border-white/[0.1] rounded-md pl-8 pr-2.5 py-1.5 text-xs text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-amber-400/60"
              />
            </div>
            {searchResults && (
              <ul className="flex flex-col gap-1 mt-1">
                {searchResults.length === 0 ? (
                  <li className="text-xs text-zinc-500">No matches</li>
                ) : (
                  searchResults.map((m) => (
                    <li key={m.note}>
                      <button
                        onClick={() => openNote(m.note)}
                        className="w-full text-left px-2 py-1.5 rounded hover:bg-white/[0.05] text-xs flex items-center justify-between cursor-pointer"
                      >
                        <span className="text-zinc-200 truncate">{m.concept}</span>
                        <span className="text-zinc-500 font-mono text-[11px]">
                          {m.similarity.toFixed(2)}
                        </span>
                      </button>
                    </li>
                  ))
                )}
              </ul>
            )}
          </section>

          {/* Notes & Review Queue */}
          <section className="flex flex-col gap-2">
            <h2 className="text-xs font-medium text-zinc-400">
              Notes {reviewQueue.length > 0 && `(${reviewQueue.length} need review)`}
            </h2>
            <ul className="flex flex-col gap-0.5">
              {notes.length === 0 ? (
                <li className="text-xs text-zinc-500">No published notes yet</li>
              ) : (
                notes.map((n) => (
                  <li key={n.slug}>
                    <button
                      onClick={() => openNote(n.slug)}
                      className={`w-full text-left px-2.5 py-1.5 rounded-md text-xs flex items-center justify-between transition cursor-pointer ${
                        selectedNote?.slug === n.slug
                          ? "bg-white/[0.09] text-white font-medium"
                          : "text-zinc-300 hover:bg-white/[0.04]"
                      }`}
                    >
                      <span className="truncate">{n.title || n.slug}</span>
                      {n.status === "needs_review" && (
                        <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" strokeWidth={1.5} />
                      )}
                    </button>
                  </li>
                ))
              )}
            </ul>
          </section>
        </aside>

        {/* Main Workspace */}
        <main className="portal-main p-6 flex flex-col gap-6 overflow-y-auto">
          <section className="portal-hero">
            <div className="portal-hero-copy">
              <p className="eyebrow"><span className="status-dot" /> YOUR PERSONAL KNOWLEDGE EDIT</p>
              <h1>Save the scroll.<br /><em>Keep the signal.</em></h1>
              <p>Turn passing reels into ideas worth coming back to.</p>
            </div>
            <div className="portal-hero-index" aria-hidden="true">
              <span>THE LIBRARY</span>
              <strong>R<span>2</span>N</strong>
              <i>VOL. 01&nbsp; / &nbsp;2026</i>
            </div>
            <div className="portal-hero-stats">
              <div><strong>{String(jobs.length).padStart(2, "0")}</strong><span>REELS SAVED</span></div>
              <div><strong>{String(notes.length).padStart(2, "0")}</strong><span>FIELD NOTES</span></div>
              <div><strong>{String(reviewQueue.length).padStart(2, "0")}</strong><span>TO REVIEW</span></div>
            </div>
          </section>
          {workspaceTab === "graph" ? (
            <section className="border border-white/[0.08] rounded-lg bg-[#16181D] flex-1 flex flex-col min-h-[520px] overflow-hidden">
              <div className="px-5 py-3 border-b border-white/[0.08] flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <Network className="w-4 h-4 text-amber-400" strokeWidth={1.5} />
                  <h2 className="text-xs font-medium text-zinc-200">Concept Graph</h2>
                  <span className="text-[11px] text-zinc-500">
                    {graphData.nodes.length} notes · {graphData.edges.length} links
                  </span>
                </div>
                <div className="flex items-center gap-4 text-[11px] text-zinc-400">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="w-3 h-0.5 bg-amber-400 inline-block" />
                    prerequisite
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="w-3 h-0.5 border-t border-dashed border-sky-400 inline-block" />
                    related
                  </span>
                </div>
              </div>

              {graphData.nodes.length === 0 ? (
                <div className="flex-1 flex items-center justify-center text-sm text-zinc-500">
                  No published notes to graph yet
                </div>
              ) : (
                <div className="flex-1 grid grid-cols-1 xl:grid-cols-[1fr_280px] min-h-0">
                  <div className="relative flex items-center justify-center p-4 overflow-auto">
                    <svg viewBox="0 0 640 440" className="w-full max-w-[680px] h-auto">
                      <defs>
                        <marker
                          id="arrow-prereq"
                          viewBox="0 0 10 10"
                          refX="18"
                          refY="5"
                          markerWidth="6"
                          markerHeight="6"
                          orient="auto-start-reverse"
                        >
                          <path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24" />
                        </marker>
                      </defs>
                      {graphData.edges.map((edge, idx) => {
                        const from = graphData.bySlug.get(edge.from);
                        const to = graphData.bySlug.get(edge.to);
                        if (!from || !to) return null;
                        const active =
                          !graphFocusSlug ||
                          edge.from === graphFocusSlug ||
                          edge.to === graphFocusSlug;
                        return (
                          <line
                            key={`${edge.from}-${edge.to}-${edge.kind}-${idx}`}
                            x1={from.x}
                            y1={from.y}
                            x2={to.x}
                            y2={to.y}
                            stroke={edge.kind === "prereq" ? "#fbbf24" : "#38bdf8"}
                            strokeWidth={active ? 1.75 : 1}
                            strokeOpacity={active ? 0.8 : 0.18}
                            strokeDasharray={edge.kind === "related" ? "4 4" : undefined}
                            markerEnd={edge.kind === "prereq" ? "url(#arrow-prereq)" : undefined}
                          />
                        );
                      })}
                      {graphData.nodes.map((node) => {
                        const isFocused =
                          graphFocusSlug === node.slug || selectedNote?.slug === node.slug;
                        const label = (node.title || node.slug).slice(0, 22);
                        return (
                          <g
                            key={node.slug}
                            onMouseEnter={() => setGraphFocusSlug(node.slug)}
                            onMouseLeave={() => setGraphFocusSlug(null)}
                            onClick={() => {
                              openNote(node.slug);
                              setWorkspaceTab("notes");
                            }}
                            className="cursor-pointer"
                          >
                            <circle
                              cx={node.x}
                              cy={node.y}
                              r={isFocused ? 11 : 8}
                              fill={isFocused ? "#fbbf24" : "#23262E"}
                              stroke={isFocused ? "#fef3c7" : "#71717a"}
                              strokeWidth={1.5}
                            />
                            <text
                              x={node.x}
                              y={node.y + 22}
                              textAnchor="middle"
                              className="fill-zinc-300 text-[10px] select-none"
                            >
                              {label}
                            </text>
                          </g>
                        );
                      })}
                    </svg>
                  </div>

                  <aside className="border-t xl:border-t-0 xl:border-l border-white/[0.08] p-4 flex flex-col gap-3 overflow-y-auto">
                    <h3 className="text-xs font-medium text-zinc-300">
                      {graphFocusSlug
                        ? graphData.bySlug.get(graphFocusSlug)?.title || graphFocusSlug
                        : "Hover a node to inspect"}
                    </h3>
                    {graphFocusSlug && (() => {
                      const focused = graphData.bySlug.get(graphFocusSlug);
                      if (!focused) return null;
                      return (
                        <div className="flex flex-col gap-3 text-xs">
                          <div>
                            <div className="text-[11px] text-zinc-500 mb-1">Prerequisites</div>
                            <div className="flex flex-wrap gap-1">
                              {(focused.prerequisites || []).length === 0 ? (
                                <span className="text-zinc-500">None</span>
                              ) : (
                                (focused.prerequisites || []).map((p) => (
                                  <span
                                    key={p}
                                    className="px-2 py-0.5 rounded bg-amber-500/10 border border-amber-500/25 text-amber-300 text-[11px]"
                                  >
                                    {p}
                                  </span>
                                ))
                              )}
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-zinc-500 mb-1">Related</div>
                            <div className="flex flex-wrap gap-1">
                              {(focused.related || []).length === 0 ? (
                                <span className="text-zinc-500">None</span>
                              ) : (
                                (focused.related || []).map((r) => (
                                  <span
                                    key={r}
                                    className="px-2 py-0.5 rounded bg-sky-500/10 border border-sky-500/25 text-sky-300 text-[11px]"
                                  >
                                    {r}
                                  </span>
                                ))
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })()}
                  </aside>
                </div>
              )}
            </section>
          ) : (
            <>
          {/* Pipeline Queue */}
          <section className="border border-white/[0.08] rounded-lg bg-[#16181D] overflow-hidden">
            <div className="px-4 py-3 border-b border-white/[0.08] flex items-center justify-between">
              <h2 className="text-xs font-medium text-zinc-300">Pipeline queue</h2>
              <span className="text-[11px] text-zinc-500">8-stage batch</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-white/[0.06] text-[11px] text-zinc-500">
                    <th className="py-2 px-4 font-medium">Reel</th>
                    <th className="py-2 px-4 font-medium">Stages</th>
                    <th className="py-2 px-4 font-medium text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.05] text-xs">
                  {jobs.length === 0 ? (
                    <tr>
                      <td colSpan={3} className="py-6 px-4 text-center text-zinc-500">
                        No reels in queue
                      </td>
                    </tr>
                  ) : (
                    jobs.map((job) => {
                      const byStage = Object.fromEntries(
                        (job.stages || []).map((s) => [s.stage, s])
                      );
                      const hasFailed = (job.stages || []).some((s) => s.status === "failed");
                      const matchingNote = notes.find((n) =>
                        selectedNote ? false : true
                      );
                      return (
                        <tr key={job.sha256} className="hover:bg-white/[0.02]">
                          <td className="py-2.5 px-4">
                            <div className="flex items-center gap-2">
                              <FileVideo className="w-3.5 h-3.5 text-zinc-500 shrink-0" strokeWidth={1.5} />
                              <div>
                                <div className="text-zinc-200 font-medium">{basename(job.path)}</div>
                                <div className="text-[11px] text-zinc-500 font-mono">
                                  {job.sha256.slice(0, 12)}
                                </div>
                              </div>
                            </div>
                          </td>
                          <td className="py-2.5 px-4">
                            <div className="flex items-center gap-1.5 flex-wrap">
                              {STAGES.map((st) => {
                                const run = byStage[st];
                                const status = run?.status ?? "pending";
                                return (
                                  <span
                                    key={st}
                                    title={`${st}: ${status}${run?.error ? ` (${run.error})` : ""}`}
                                    className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[11px] border ${
                                      status === "succeeded"
                                        ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-300"
                                        : status === "failed"
                                        ? "border-red-500/25 bg-red-500/10 text-red-300"
                                        : status === "running"
                                        ? "border-amber-500/30 bg-amber-500/10 text-amber-300"
                                        : "border-white/[0.07] bg-white/[0.02] text-zinc-500"
                                    }`}
                                  >
                                    {status === "succeeded" && <CheckCircle2 className="w-2.5 h-2.5" />}
                                    {status === "failed" && <XCircle className="w-2.5 h-2.5" />}
                                    {status === "running" && <Clock className="w-2.5 h-2.5" />}
                                    {st}
                                  </span>
                                );
                              })}
                            </div>
                          </td>
                          <td className="py-2.5 px-4 text-right">
                            {hasFailed ? (
                              <button
                                onClick={() => handleRetry(job.sha256)}
                                className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-white/[0.06] hover:bg-white/[0.12] text-zinc-200 text-[11px] cursor-pointer"
                              >
                                <RotateCcw className="w-3 h-3" />
                                Retry
                              </button>
                            ) : matchingNote ? (
                              <button
                                onClick={() => openNote(notes[0].slug)}
                                className="text-[11px] text-amber-300 hover:text-amber-200 cursor-pointer"
                              >
                                Open note
                              </button>
                            ) : null}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {/* Note Viewer */}
          <section className="border border-white/[0.08] rounded-lg bg-[#16181D] flex-1 flex flex-col min-h-[420px]">
            <div className="px-5 py-3 border-b border-white/[0.08] flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-1 bg-[#111214] p-0.5 rounded-md border border-white/[0.07]">
                {(["beginner", "intermediate", "deep"] as Level[]).map((lv) => (
                  <button
                    key={lv}
                    onClick={() => {
                      setLevel(lv);
                      setViewerMode(lv);
                    }}
                    className={`px-3 py-1 rounded text-xs capitalize transition cursor-pointer ${
                      viewerMode === lv
                        ? "bg-[#23262E] text-white font-medium"
                        : "text-zinc-400 hover:text-zinc-200"
                    }`}
                  >
                    {lv}
                  </button>
                ))}
                <button
                  onClick={() => setViewerMode("quiz")}
                  className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs transition cursor-pointer ${
                    viewerMode === "quiz"
                      ? "bg-[#23262E] text-amber-300 font-medium"
                      : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  <HelpCircle className="w-3 h-3" strokeWidth={1.5} />
                  Quiz
                  {selectedNote && (
                    <span className="text-[10px] px-1.5 py-0.2 rounded bg-white/[0.06] text-zinc-300">
                      {quizItems.length}
                    </span>
                  )}
                </button>
              </div>

              {selectedNote && (
                <div className="flex items-center gap-2 text-[11px] text-zinc-400">
                  {typeof selectedNote.grounding_score === "number" && (
                    <span className="px-2 py-0.5 rounded bg-white/[0.04] border border-white/[0.08] font-mono">
                      grounding {Math.round(selectedNote.grounding_score * 100)}%
                    </span>
                  )}
                  <span className="px-2 py-0.5 rounded bg-white/[0.04] border border-white/[0.08]">
                    {selectedNote.status || "published"}
                  </span>
                </div>
              )}
            </div>

            <div className="p-6 max-w-3xl">
              {!selectedNote ? (
                <div className="py-16 text-center text-sm text-zinc-500">
                  Select a note from the sidebar to read
                </div>
              ) : viewerMode === "quiz" ? (
                <div className="flex flex-col gap-4">
                  <div className="flex items-center justify-between">
                    <div className="text-xs text-zinc-400">
                      {quizItems.length === 0
                        ? "No self-check or interview questions found in this note."
                        : `${Object.values(revealedCards).filter(Boolean).length} / ${quizItems.length} revealed`}
                    </div>
                    {quizItems.length > 0 && (
                      <button
                        onClick={() => setRevealedCards({})}
                        className="text-xs text-zinc-400 hover:text-zinc-200 cursor-pointer"
                      >
                        Reset all
                      </button>
                    )}
                  </div>
                  {quizItems.map((item, idx) => {
                    const isRevealed = !!revealedCards[idx];
                    return (
                      <div
                        key={idx}
                        className="border border-white/[0.08] rounded-lg bg-[#111214] p-4 flex flex-col gap-3"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <p className="text-sm font-medium text-zinc-100">{item.question}</p>
                          <button
                            onClick={() =>
                              setRevealedCards((prev) => ({ ...prev, [idx]: !prev[idx] }))
                            }
                            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-white/[0.06] hover:bg-white/[0.12] text-xs text-zinc-200 shrink-0 cursor-pointer"
                          >
                            {isRevealed ? (
                              <>
                                <EyeOff className="w-3 h-3" />
                                Hide
                              </>
                            ) : (
                              <>
                                <Eye className="w-3 h-3" />
                                Reveal
                              </>
                            )}
                          </button>
                        </div>
                        {isRevealed && (
                          <div className="pt-2 border-t border-white/[0.06] text-xs text-zinc-300 leading-relaxed">
                            {item.answer}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <article
                  className="note-prose"
                  dangerouslySetInnerHTML={{ __html: renderedNoteHtml }}
                />
              )}
            </div>
          </section>
            </>
          )}
        </main>
      </div>
    </div>
  );
}
