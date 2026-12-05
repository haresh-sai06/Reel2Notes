import { Link } from "react-router-dom";
import { ArrowUpRight, FileVideo } from "lucide-react";
import { basename, jobProgress, noteForSha } from "../lib/api";
import { useAppData } from "../lib/store";
import { StagePills } from "../components/StagePills";

export function Overview() {
  const { jobs, notes } = useAppData();
  const reviewQueue = notes.filter((n) => n.status === "needs_review");
  const queue = jobs.slice(0, 6);

  return (
    <>
      <section className="portal-hero">
        <div className="portal-hero-copy">
          <p className="eyebrow">
            <span className="status-dot" /> YOUR PERSONAL KNOWLEDGE EDIT
          </p>
          <h1>
            Save the scroll.
            <br />
            <em>Keep the signal.</em>
          </h1>
          <p>Turn passing reels into ideas worth coming back to.</p>
        </div>
        <div className="portal-hero-index" aria-hidden="true">
          <span>THE LIBRARY</span>
          <strong>
            R<span>2</span>N
          </strong>
          <i>VOL. 01&nbsp; / &nbsp;2026</i>
        </div>
        <div className="portal-hero-stats">
          <div>
            <strong>{String(jobs.length).padStart(2, "0")}</strong>
            <span>REELS SAVED</span>
          </div>
          <div>
            <strong>{String(notes.length).padStart(2, "0")}</strong>
            <span>FIELD NOTES</span>
          </div>
          <div>
            <strong>{String(reviewQueue.length).padStart(2, "0")}</strong>
            <span>TO REVIEW</span>
          </div>
        </div>
      </section>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Link
          to="/reels"
          className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4 hover:border-white/20 transition group"
        >
          <div className="text-[11px] text-zinc-500 mb-1">LIBRARY</div>
          <div className="flex items-center justify-between">
            <span className="text-sm text-zinc-100 font-medium">All reels</span>
            <ArrowUpRight className="w-4 h-4 text-zinc-500 group-hover:text-amber-300" strokeWidth={1.5} />
          </div>
          <p className="text-xs text-zinc-500 mt-1">Every upload with its pipeline stages and a per-reel run.</p>
        </Link>
        <Link
          to="/processing"
          className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4 hover:border-white/20 transition group"
        >
          <div className="text-[11px] text-zinc-500 mb-1">PIPELINE</div>
          <div className="flex items-center justify-between">
            <span className="text-sm text-zinc-100 font-medium">Processing</span>
            <ArrowUpRight className="w-4 h-4 text-zinc-500 group-hover:text-amber-300" strokeWidth={1.5} />
          </div>
          <p className="text-xs text-zinc-500 mt-1">Live queue state, stage errors and retries.</p>
        </Link>
        <Link
          to="/library"
          className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4 hover:border-white/20 transition group"
        >
          <div className="text-[11px] text-zinc-500 mb-1">STUDY</div>
          <div className="flex items-center justify-between">
            <span className="text-sm text-zinc-100 font-medium">Field notes</span>
            <ArrowUpRight className="w-4 h-4 text-zinc-500 group-hover:text-amber-300" strokeWidth={1.5} />
          </div>
          <p className="text-xs text-zinc-500 mt-1">Beginner, intermediate and deep reads with quizzes.</p>
        </Link>
      </div>

      <section className="border border-white/[0.08] rounded-lg bg-[#16181D] overflow-hidden">
        <div className="px-4 py-3 border-b border-white/[0.08] flex items-center justify-between">
          <h2 className="text-xs font-medium text-zinc-300">Pipeline queue</h2>
          <Link to="/reels" className="text-[11px] text-zinc-400 hover:text-zinc-200">
            View all reels
          </Link>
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
              {queue.length === 0 ? (
                <tr>
                  <td colSpan={3} className="py-6 px-4 text-center text-zinc-500">
                    No reels in queue — <Link to="/add" className="text-amber-300">upload one</Link>
                  </td>
                </tr>
              ) : (
                queue.map((job) => {
                  const note = noteForSha(notes, job.sha256);
                  return (
                    <tr key={job.sha256} className="hover:bg-white/[0.02]">
                      <td className="py-2.5 px-4">
                        <Link to={`/reels/${job.sha256}`} className="flex items-center gap-2 group">
                          <FileVideo className="w-3.5 h-3.5 text-zinc-500 shrink-0" strokeWidth={1.5} />
                          <div>
                            <div className="text-zinc-200 font-medium group-hover:text-amber-200">
                              {basename(job.path)}
                            </div>
                            <div className="text-[11px] text-zinc-500 font-mono">{job.sha256.slice(0, 12)}</div>
                          </div>
                        </Link>
                      </td>
                      <td className="py-2.5 px-4">
                        <StagePills stages={job.stages} />
                      </td>
                      <td className="py-2.5 px-4 text-right">
                        {note ? (
                          <Link
                            to={`/library/${encodeURIComponent(note.slug)}`}
                            className="text-[11px] text-amber-300 hover:text-amber-200"
                          >
                            Open note
                          </Link>
                        ) : (
                          <span className="text-[11px] text-zinc-500">
                            {jobProgress(job)}/8 stages
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4">
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-xs font-medium text-zinc-300">Recent notes</h2>
          <Link to="/library" className="text-[11px] text-zinc-400 hover:text-zinc-200">
            All notes
          </Link>
        </div>
        {notes.length === 0 ? (
          <p className="text-xs text-zinc-500">No published notes yet.</p>
        ) : (
          <ul className="divide-y divide-white/[0.05]">
            {notes.slice(0, 4).map((note) => (
              <li key={note.slug}>
                <Link
                  to={`/library/${encodeURIComponent(note.slug)}`}
                  className="flex items-center justify-between gap-3 py-2 text-xs hover:text-amber-200"
                >
                  <span className="text-zinc-200 truncate">{note.title || note.slug}</span>
                  <span className="text-[11px] text-zinc-500 shrink-0">{note.status || "published"}</span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
