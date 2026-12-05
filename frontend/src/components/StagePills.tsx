import { CheckCircle2, Clock, XCircle, MoreHorizontal } from "lucide-react";
import { STAGES, type StageRun } from "../lib/api";

export function StagePills({
  stages,
  className = "",
}: {
  stages: StageRun[];
  className?: string;
}) {
  const byStage = Object.fromEntries((stages || []).map((s) => [s.stage, s]));
  return (
    <div className={`flex items-center gap-1.5 flex-wrap ${className}`}>
      {STAGES.map((stage) => {
        const run = byStage[stage];
        const status = run?.status ?? "pending";
        const logs = run?.logs ?? "";
        const hasLogs = Boolean(logs);
        return (
          <span
            key={stage}
            title={`${stage}: ${status}${run?.error ? ` (${run.error})` : ""}`}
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
            {stage}
            {hasLogs && (
              <button
                onClick={() => alert(logs)}
                title="View logs"
                className="ml-1 text-[10px] text-zinc-400 hover:text-amber-300"
                aria-label="View stage logs"
              >
                <MoreHorizontal className="w-2 h-2" />
              </button>
            )}
          </span>
        );
      })}
    </div>
  );
}
