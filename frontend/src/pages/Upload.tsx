import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { FileUp, Link2, Upload as UploadIcon } from "lucide-react";
import { api, basename, formatCookieAge } from "../lib/api";
import { useAppData } from "../lib/store";

interface UploadResponse {
  added?: unknown[];
  duplicates?: unknown[];
  auto_started?: boolean;
  bytes?: number;
  age_days?: number;
  stale?: boolean;
  detail?: string;
}

export function Upload() {
  const { jobs, cookies, status, setStatus, refresh } = useAppData();
  const [caption, setCaption] = useState("");
  const [reelUrl, setReelUrl] = useState("");
  const [browserCookies, setBrowserCookies] = useState("");
  const [autoRun, setAutoRun] = useState(true);
  const [dragOver, setDragOver] = useState(false);
  const [copiedBookmarklet, setCopiedBookmarklet] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const reelParam = params.get("reel");

  const bookmarkletHref = useMemo(() => {
    const origin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8000";
    return `javascript:void(window.open(${JSON.stringify(origin + "/add?reel=")}+encodeURIComponent(location.href),'_blank'))`;
  }, []);

  useEffect(() => {
    if (!reelParam) return;
    const next = new URLSearchParams(params);
    next.delete("reel");
    setParams(next, { replace: true });
    void fetchUrl(reelParam);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reelParam]);

  async function fetchUrl(url: string) {
    setStatus("Downloading reel…");
    try {
      const data = await api<UploadResponse>("/upload-url", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, caption, cookies_from_browser: browserCookies, auto_run: autoRun }),
      });
      setReelUrl("");
      setStatus(
        `Added ${data.added?.length ?? 0}, duplicates ${data.duplicates?.length ?? 0}${
          data.auto_started ? " · pipeline started" : ""
        }`
      );
      await refresh();
      navigate("/processing");
    } catch (error) {
      setStatus(`Error: ${(error as Error).message}`);
    }
  }

  async function handleUploadFiles(files: FileList | null) {
    if (!files || files.length === 0) return;
    const fd = new FormData();
    Array.from(files).forEach((file) => fd.append("files", file, file.name));
    fd.append("caption", caption);
    fd.append("auto_run", String(autoRun));
    setStatus(`Uploading ${files.length} file(s)…`);
    try {
      const data = await api<UploadResponse>("/upload", { method: "POST", body: fd });
      setStatus(
        `Added ${data.added?.length ?? 0}, duplicates ${data.duplicates?.length ?? 0}${
          data.auto_started ? " · pipeline started" : ""
        }`
      );
      await refresh();
      navigate("/processing");
    } catch (error) {
      setStatus(`Upload failed: ${(error as Error).message}`);
    }
  }

  async function handleCookiesUpload(files: FileList | null) {
    const file = files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file, file.name);
    try {
      const data = await api<UploadResponse>("/api/cookies", { method: "POST", body: fd });
      setStatus(`cookies.txt saved on server (${data.bytes} bytes)`);
      await refresh();
    } catch (error) {
      setStatus(`cookies.txt rejected: ${(error as Error).message}`);
    }
  }

  return (
    <>
      <div>
        <p className="eyebrow">
          <span className="status-dot" /> INGEST
        </p>
        <h1 className="text-2xl font-medium text-zinc-100 mt-1">Add a reel</h1>
        <p className="text-xs text-zinc-500 mt-1">
          Drop a video, paste a reel URL, or use the bookmarklet. Server cookies unlock login-walled posts.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="border border-white/[0.08] rounded-lg bg-[#16181D] p-5 flex flex-col gap-4">
          <h2 className="text-xs font-medium text-zinc-400">Upload a video file</h2>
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
              void handleUploadFiles(e.dataTransfer.files);
            }}
            className={`border border-dashed rounded-lg p-8 text-center cursor-pointer transition ${
              dragOver
                ? "border-amber-400/70 bg-amber-400/5"
                : "border-white/[0.12] hover:border-white/25 bg-[#111214]/60"
            }`}
          >
            <UploadIcon className="w-5 h-5 mx-auto mb-2 text-zinc-400" strokeWidth={1.5} />
            <p className="text-sm text-zinc-300">Drop video files or click to browse</p>
            <p className="text-[11px] text-zinc-500 mt-1">.mp4 .mov .mkv .webm</p>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept="video/*"
              className="hidden"
              onChange={(e) => void handleUploadFiles(e.target.files)}
            />
          </div>

          <label className="flex items-center gap-2 text-[11px] text-zinc-400 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={autoRun}
              onChange={(e) => setAutoRun(e.target.checked)}
              className="accent-amber-400 rounded"
            />
            Auto-run pipeline after fetch
          </label>

          {status && <p className="text-[11px] text-amber-300/90 leading-snug">{status}</p>}
        </section>

        <section className="border border-white/[0.08] rounded-lg bg-[#16181D] p-5 flex flex-col gap-3">
          <h2 className="text-xs font-medium text-zinc-400">Fetch from a URL</h2>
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
              onClick={() => void fetchUrl(reelUrl.trim())}
              disabled={!reelUrl.trim()}
              className="px-3 py-1.5 rounded-md bg-white/[0.08] hover:bg-white/[0.14] text-xs font-medium text-zinc-200 transition disabled:opacity-50 cursor-pointer"
            >
              Fetch URL
            </button>
          </div>

          <div className="flex items-center justify-between gap-2 text-[11px] text-zinc-500">
            <span className={cookies?.stale ? "text-amber-400" : ""}>
              {cookies?.configured
                ? `Server cookies.txt: ${formatCookieAge(cookies.age_days)}${
                    cookies.stale ? " · may be stale, re-upload" : ""
                  }`
                : "Server cookies.txt: none"}
            </span>
            <label
              className="flex items-center gap-1 cursor-pointer text-zinc-400 hover:text-zinc-200"
              title="Upload a Netscape cookies.txt for login-walled posts"
            >
              <FileUp className="w-3.5 h-3.5" strokeWidth={1.5} />
              Upload cookies.txt
              <input
                type="file"
                accept=".txt,text/plain"
                className="hidden"
                onChange={(e) => void handleCookiesUpload(e.target.files)}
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
                void navigator.clipboard?.writeText(bookmarkletHref);
                setCopiedBookmarklet(true);
                setTimeout(() => setCopiedBookmarklet(false), 1800);
              }}
              className="text-[11px] text-zinc-400 hover:text-zinc-200 shrink-0 cursor-pointer"
            >
              {copiedBookmarklet ? "Copied" : "Copy bookmarklet"}
            </button>
          </div>
        </section>
      </div>

      <section className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4">
        <h2 className="text-xs font-medium text-zinc-300 mb-2">Latest uploads</h2>
        {jobs.length === 0 ? (
          <p className="text-xs text-zinc-500">No uploads yet.</p>
        ) : (
          <ul className="divide-y divide-white/[0.05]">
            {jobs.slice(0, 5).map((job) => (
              <li key={job.sha256} className="py-2 flex items-center justify-between gap-3 text-xs">
                <span className="text-zinc-200 truncate">{basename(job.path)}</span>
                <span className="text-[11px] text-zinc-500 font-mono shrink-0">{job.sha256.slice(0, 12)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
