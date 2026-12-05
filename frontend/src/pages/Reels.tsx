import { useState } from "react";
import { Link } from "react-router-dom";
import { FileVideo, Play, RotateCcw } from "lucide-react";
import {
  basename,
  jobProgress,
  jobHasFailed,
  noteForSha,
  retryJob,
  runJob,
  type Job,
} from "../lib/api";
import { useAppData } from "../lib/store";
import { StagePills } from "../components/StagePills";

export function Reels() {
  const { jobs, notes, status, setStatus, refresh } = useAppData();
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const visible: Job[] = jobs.filter((job) => {
    if (!filter.trim()) return true;
    const needle = filter.trim().toLowerCase();
    return basename(job.path).toLowerCase().includes(needle) || job.sha256.startsWith(needle);
  });

  async function handleRun(sha: string) {
    setBusy(sha);
    try {
      await runJob(sha);
      setStatus(`Running ${sha.slice(0, 8)} — stages will fill in as they finish.`);
      await refresh();
    } catch (error) {
      setStatus(`Run failed: ${(error as Error).message}`);
    } finally {
      setBusy(null);
    }
  }

  async function handleRetry(sha: string) {
    setBusy(sha);
    try {
      await retryJob(sha);
      setStatus(`Reset failed stages for ${sha.slice(0, 8)}`);
      await refresh();
    } catch (error) {
      setStatus(`Retry failed: ${(error as Error).message}`);
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="eyebrow">
            <span className="status-dot" /> LIBRARY
          </p>
          <h1 className="text-2xl font-medium text-zinc-100 mt-1">Reels</h1>
          <p className="text-xs text-zinc-500 mt-1">
            Everything you uploaded, with the option to run a single reel instead of the whole batch.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <input
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter by name or sha"
            className="bg-[#111214] border border-white/[0.1] rounded-md px-2.5 py-1.5 text-xs text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-amber-400/60"
          />
          <Link
            to="/add"
            className="px-3 py-1.5 rounded-md bg-[#ECEEF2] text-[#111214] text-xs font-medium hover:bg-white"
          >
            Add reel
          </Link>
        </div>
      </div>

      {status && <p className="text-[11px] text-amber-300/90 leading-snug -mt-3">{status}</p>}

      <section className="border border-white/[0.08] rounded-lg bg-[#16181D] overflow-hidden">
        <div className="px-4 py-3 border-b border-white/[0.08] flex items-center justify-between">
          <h2 className="text-xs font-medium text-zinc-300">Uploaded reels</h2>
          <span className="text-[11px] text-zinc-500">
            {visible.length} of {jobs.length}
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-white/[0.06] text-[11px] text-zinc-500">
                <th className="py-2 px-4 font-medium">Reel</th>
                <th className="py-2 px-4 font-medium">Progress</th>
                <th className="py-2 px-4 font-medium">Stages</th>
                <th className="py-2 px-4 font-medium text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05] text-xs">
              {visible.length === 0 ? (
                <tr>
                  <td colSpan={4} className="py-8 px-4 text-center text-zinc-500">
                    {jobs.length === 0 ? (
                      <>
                        No reels yet — <Link to="/add" className="text-amber-300">upload one</Link>
                      </>
                    ) : (
                      "No reel matches that filter"
                    )}
                  </td>
                </tr>
              ) : (
                visible.map((job) => {
                  const note = noteForSha(notes, job.sha256);
                  const failed = jobHasFailed(job);
                  return (
                    <tr key={job.sha256} className="hover:bg-white/[0.02]">
                      <td className="py-2.5 px-4">
                        <div className="flex items-center gap-2">
                          <FileVideo className="w-3.5 h-3.5 text-zinc-500 shrink-0" strokeWidth={1.5} />
                          <div className="min-w-0">
                            <Link
                              to={`/reels/${job.sha256}`}
                              className="text-zinc-200 font-medium hover:text-amber-200 block truncate"
                            >
                              {basename(job.path)}
                            </Link>
                            <div className="text-[11px] text-zinc-500 font-mono">{job.sha256.slice(0, 12)}</div>
                          </div>
                          <button
                            onClick={() => void handleRun(job.sha256)}
                            disabled={busy === job.sha256}
                            title="Run this reel only"
                            className="ml-2 inline-flex items-center gap-1 px-2 py-1 rounded bg-amber-400/10 border border-amber-400/25 text-amber-300 text-[11px] hover:bg-amber-400/20 disabled:opacity-50 cursor-pointer shrink-0"
                          >
                            <Play className="w-2.5 h-2.5" strokeWidth={2} />
                            {busy === job.sha256 ? "Starting…" : "Run"}
                          </button>
                        </div>
                      </td>
                      <td className="py-2.5 px-4 text-zinc-300">
                        <div className="flex items-center gap-2">
                          <div className="h-1 w-20 rounded bg-white/[0.08] overflow-hidden">
                            <div
                              className="h-full bg-emerald-400/80"
                              style={{ width: `${(jobProgress(job) / 8) * 100}%` }}
                            />
                          </div>
                          <span className="text-[11px] text-zinc-500">{jobProgress(job)}/8</span>
                        </div>
                      </td>
                      <td className="py-2.5 px-4">
                        <StagePills stages={job.stages} />
                      </td>
                      <td className="py-2.5 px-4 text-right whitespace-nowrap">
                        {failed && (
                          <button
                            onClick={() => void handleRetry(job.sha256)}
                            disabled={busy === job.sha256}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-white/[0.06] hover:bg-white/[0.12] text-zinc-200 text-[11px] mr-2 disabled:opacity-50 cursor-pointer"
                          >
                            <RotateCcw className="w-3 h-3" />
                            Retry
                          </button>
                        )}
                        {note && (
                          <Link
                            to={`/library/${encodeURIComponent(note.slug)}`}
                            className="text-[11px] text-amber-300 hover:text-amber-200 mr-3"
                          >
                            Open note
                          </Link>
                        )}
                        <Link to={`/reels/${job.sha256}`} className="text-[11px] text-zinc-400 hover:text-zinc-200">
                          Details
                        </Link>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
