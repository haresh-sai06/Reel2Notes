import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, FileVideo, Play, RotateCcw } from "lucide-react";
import {
  basename,
  jobHasFailed,
  jobProgress,
  noteForSha,
  retryJob,
  runJob,
  STAGES,
  type StageStatus,
} from "../lib/api";
import { useAppData } from "../lib/store";
import { StagePills } from "../components/StagePills";

const STATUS_STYLES: Record<StageStatus, string> = {
  succeeded: "text-emerald-300",
  failed: "text-red-300",
  running: "text-amber-300",
  pending: "text-zinc-500",
};

export function ReelDetail() {
  const { sha = "" } = useParams();
  const { jobs, notes, status, setStatus, refresh } = useAppData();
  const [busy, setBusy] = useState(false);
  const [showLogs, setShowLogs] = useState<string | null>(null);
  const [selectedLogs, setSelectedLogs] = useState<string>("");
  const job = jobs.find((j) => j.sha256 === sha);
  const note = noteForSha(notes, sha);
  const byStage = Object.fromEntries((job?.stages || []).map((s) => [s.stage, s]));

  async function handleRun() {
    setBusy(true);
    try {
      await runJob(sha);
      setStatus(`Running ${sha.slice(0, 8)} only…`);
      await refresh();
    } catch (error) {
      setStatus(`Run failed: ${(error as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleRetry() {
    setBusy(true);
    try {
      await retryJob(sha);
      setStatus(`Reset failed stages for ${sha.slice(0, 8)}`);
      await refresh();
    } catch (error) {
      setStatus(`Retry failed: ${(error as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  if (!job) {
    return (
      <div className="flex flex-col gap-3">
        <Link to="/reels" className="text-xs text-zinc-400 hover:text-zinc-200 inline-flex items-center gap-1">
          <ArrowLeft className="w-3 h-3" /> Back to reels
        </Link>
        <p className="text-sm text-zinc-500">No reel with sha {sha.slice(0, 12)} — it may still be ingesting.</p>
      </div>
    );
  }

  return (
    <>
      <div>
        <Link to="/reels" className="text-xs text-zinc-400 hover:text-zinc-200 inline-flex items-center gap-1">
          <ArrowLeft className="w-3 h-3" /> Back to reels
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-3 mt-2">
          <div className="flex items-start gap-3">
            <FileVideo className="w-5 h-5 text-zinc-500 mt-1" strokeWidth={1.5} />
            <div>
              <h1 className="text-2xl font-medium text-zinc-100">{basename(job.path)}</h1>
              <p className="text-[11px] text-zinc-500 font-mono">{job.sha256}</p>
              <p className="text-xs text-zinc-500 mt-1">
                {job.caption || "No caption"} · {jobProgress(job)}/8 stages · {job.status}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => void handleRun()}
              disabled={busy}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-amber-400/10 border border-amber-400/25 text-amber-300 text-xs hover:bg-amber-400/20 disabled:opacity-50 cursor-pointer"
            >
              <Play className="w-3 h-3" strokeWidth={2} />
              Run this reel
            </button>
            {jobHasFailed(job) && (
              <button
                onClick={() => void handleRetry()}
                disabled={busy}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-white/[0.06] hover:bg-white/[0.12] text-zinc-200 text-xs disabled:opacity-50 cursor-pointer"
              >
                <RotateCcw className="w-3 h-3" />
                Retry failed
              </button>
            )}
            {note && (
              <Link
                to={`/library/${encodeURIComponent(note.slug)}`}
                className="px-3 py-1.5 rounded-md bg-[#ECEEF2] text-[#111214] text-xs font-medium hover:bg-white"
              >
                Open note
              </Link>
            )}
          </div>
        </div>
        {status && <p className="text-[11px] text-amber-300/90 mt-2">{status}</p>}
      </div>

      <section className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4">
        <h2 className="text-xs font-medium text-zinc-300 mb-3">Stages</h2>
        <StagePills stages={job.stages} />
        <ul className="mt-4 divide-y divide-white/[0.05]">
          {STAGES.map((stage) => {
            const run = byStage[stage];
            const stageStatus: StageStatus = run?.status ?? "pending";
            const stageLogs = run?.logs ?? "";
            return (
              <li key={stage} className="py-2 flex items-start justify-between gap-3 text-xs">
                <div>
                  <div className="text-zinc-200 capitalize">{stage}</div>
                  {run?.error && <div className="text-[11px] text-red-300/90 mt-0.5 break-all">{run.error}</div>}
                  {stageLogs && (
                    <button
                      onClick={() => setShowLogs(stage)}
                      className="text-xs text-amber-400 hover:text-amber-200 underline cursor-pointer"
                      title="View logs"
                    >
                      View logs
                    </button>
                  )}
                </div>
                <div className="text-right shrink-0">
                  <div className={STATUS_STYLES[stageStatus]}>{stageStatus}</div>
                  {run && run.attempts > 0 && (
                    <div className="text-[11px] text-zinc-500">{run.attempts} attempt(s)</div>
                  )}
                </div>
              </li>
            );
          })}
        </ul>

        {showLogs && (
          <div className="mt-4 p-3 bg-[#16181D] rounded border-white/[0.08] text-[11px] text-zinc-300 overflow-auto max-h-[300px]">
            <p className="font-medium text-zinc-200 mb-2">{selectedLogs} logs</p>
            <pre className="text-[10px] text-zinc-400 whitespace-pre-wrap">{selectedLogs || "No logs available"}</pre>
            <button
              onClick={() => setShowLogs(null)}
              className="mt-2 text-xs text-amber-300 hover:text-zinc-200 underline cursor-pointer float-right"
            >Close</button>
          </div>
        )}
      </section>
    </>
  );
}
