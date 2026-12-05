export const STAGES = [
  "transcribe",
  "frames",
  "ocr",
  "understand",
  "resolve",
  "write",
  "verify",
  "publish",
] as const;

export type StageStatus = "pending" | "running" | "succeeded" | "failed";

export interface StageRun {
  stage: string;
  status: StageStatus;
  attempts: number;
  error?: string | null;
  logs?: string | null;
}

export interface Job {
  sha256: string;
  path: string;
  status: string;
  caption?: string | null;
  added_at?: string | null;
  stages: StageRun[];
}

export interface NoteSummary {
  slug: string;
  title: string;
  status?: string;
  grounding_score?: number;
  tags?: string[];
  prerequisites?: string[];
  related?: string[];
  sources?: string[];
}

export interface NoteDetail extends NoteSummary {
  markdown?: string;
  body?: string;
}

export interface SearchMatch {
  concept: string;
  note: string;
  similarity: number;
}

export interface CookiesInfo {
  configured: boolean;
  age_days: number | null;
  stale: boolean;
  stale_after_days?: number;
  updated_at?: string | null;
}

export class UnauthorizedError extends Error {}

export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (res.status === 401) throw new UnauthorizedError("unauthorized");
  if (!res.ok) {
    let detail = String(res.status);
    try {
      const data = await res.json();
      detail = data.detail ?? detail;
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export function basename(path: string): string {
  return path.split(/[\\/]/).pop() || path;
}

export function formatCookieAge(days: number | null | undefined): string {
  if (days === null || days === undefined) return "saved";
  if (days < 1) return "saved today";
  const whole = Math.floor(days);
  return `saved ${whole} day${whole === 1 ? "" : "s"} ago`;
}

export function stageMap(job: Job | undefined): Record<string, StageRun> {
  return Object.fromEntries((job?.stages || []).map((s) => [s.stage, s]));
}

export function jobProgress(job: Job): number {
  return (job.stages || []).filter((s) => s.status === "succeeded").length;
}

export function jobHasFailed(job: Job): boolean {
  return (job.stages || []).some((s) => s.status === "failed");
}

/** Source frontmatter links a note back to the reel it came from. */
export function noteForSha(notes: NoteSummary[], sha: string): NoteSummary | undefined {
  return (
    notes.find((n) => (n.sources || []).some((s) => s.includes(sha))) ||
    notes.find((n) => n.slug.includes(sha.slice(0, 12)))
  );
}

/** Run the pipeline for one reel only (per-reel action). */
export function runJob(sha: string): Promise<{ status: string; sha256: string }> {
  return api(`/jobs/${sha}/run`, { method: "POST" });
}

export function retryJob(sha: string): Promise<Record<string, unknown>> {
  return api(`/jobs/${sha}/retry`, { method: "POST" });
}
