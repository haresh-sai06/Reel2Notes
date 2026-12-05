import { useState } from "react";
import { Link } from "react-router-dom";
import { Play, RotateCcw } from "lucide-react";
import { basename, jobHasFailed, jobProgress, retryJob, runJob, type Job } from "../lib/api";
import { useAppData } from "../lib/store";
import { StagePills } from "../components/StagePills";

function isRunning(job: Job): boolean {
  return (job.stages || []).some((s) => s.status === "running");
}

export function Processing() {
  const { jobs, status, setStatus, refresh } = useAppData();
  const [busy, setBusy] = useState<string | null>(null);
  const [showLogs, setShowLogs] = useState<{ sha256: string; stage: string } | null>(null);
  const [selectedLogs, setSelectedLogs] = useState<string>("");

  const running = jobs.filter(isRunning);
  const failed = jobs.filter(jobHasFailed);
  const queued = jobs.filter((j) => !isRunning(j) && !jobHasFailed(j) && jobProgress(j) < 8);
  const done = jobs.filter((j) => jobProgress(j) === 8);

  async function handleRun(sha: string) {
    setBusy(sha);
    try {
      await runJob(sha);
      setStatus(`Running ${sha.slice(0, 8)}…`);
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
      <div>
        <p className="eyebrow">
          <span className="status-dot" /> PIPELINE
        </p>
        <h1 className="text-2xl font-medium text-zinc-100 mt-1">Processing</h1>
        <p className="text-xs text-zinc-500 mt-1">
          Live queue state, refreshed every few seconds. Run a single reel from its row or the Reels page.
        </p>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {[
          { label: "RUNNING", value: running.length, tone: "text-amber-300" },
          { label: "QUEUED", value: queued.length, tone: "text-zinc-200" },
          { label: "FAILED", value: failed.length, tone: "text-red-300" },
          { label: "COMPLETE", value: done.length, tone: "text-emerald-300" },
        ].map((stat) => (
          <div key={stat.label} className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4">
            <div className={`text-2xl font-medium ${stat.tone}`}>{String(stat.value).padStart(2, "0")}</div>
            <div className="text-[11px] text-zinc-500 mt-1">{stat.label}</div>
          </div>
        ))}
      </div>

      {status && <p className="text-[11px] text-amber-300/90 leading-snug -mt-3">{status}</p>}

      <section className="border border-white/[0.08] rounded-lg bg-[#16181D] overflow-hidden">
        <div className="px-4 py-3 border-b border-white/[0.08] flex items-center justify-between">
          <h2 className="text-xs font-medium text-zinc-300">Queue</h2>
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
                  <td colSpan={3} className="py-8 px-4 text-center text-zinc-500">
                    Nothing in the queue — <Link to="/add" className="text-amber-300">add a reel</Link>
                  </td>
                </tr>
              ) : (
                jobs.map((job) => (
                  <tr key={job.sha256} className="hover:bg-white/[0.02]">
                    <td className="py-2.5 px-4">
                      <Link to={`/reels/${job.sha256}`} className="text-zinc-200 font-medium hover:text-amber-200 block truncate">
                        {basename(job.path)}
                      </Link>
                      <div className="text-[11px] text-zinc-500 font-mono">{job.sha256.slice(0, 12)}</div>
                    </td>
                    <td className="py-2.5 px-4">
                      <StagePills stages={job.stages} />
                    </td>
                    <td className="py-2.5 px-4 text-right whitespace-nowrap">
                      <button
                        onClick={() => void handleRun(job.sha256)}
                        disabled={busy === job.sha256}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-amber-400/10 border border-amber-400/25 text-amber-300 text-[11px] mr-2 hover:bg-amber-400/20 disabled:opacity-50 cursor-pointer"
                      >
                        <Play className="w-2.5 h-2.5" strokeWidth={2} />
                        Run
                      </button>
                      {jobHasFailed(job) && (
                        <button
                          onClick={() => void handleRetry(job.sha256)}
                          disabled={busy === job.sha256}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-white/[0.06] hover:bg-white/[0.12] text-zinc-200 text-[11px] disabled:opacity-50 cursor-pointer"
                        >
                          <RotateCcw className="w-3 h-3" />
                          Retry
                        </button>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {showLogs && (
        <div className="fixed inset-0 bg-black/40 backdrop-blur-sm z-50 flex items-center justify-center p-4">
          <div className="bg-[#16181D] rounded-lg p-6 max-w-lg w-full border-white/[0.08]" role="dialog" aria-modal="true" aria-labelledby="logs-title">
            <h2 id="logs-title" className="text-xl font-medium text-zinc-100 mb-4">Stage Logs</h2>
            <button
              onClick={() => setShowLogs(null)}
              className="absolute top-3 right-3 text-zinc-400 hover:text-amber-300"
              aria-label="Close logs"
            >
              <XCircle className="w-4 h-4" />
            </button>
            <div className="h-[400px] overflow-y-auto text-[10px] text-zinc-400 whitespace-pre-wrap">{selectedLogs || "No logs available"}</div>
            <p className="mt-4 text-xs text-zinc-500 text-center">Copy and share these logs with support</p>
          </div>
        </div>
      )}
    </>
  );
}
