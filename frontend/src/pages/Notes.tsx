import { useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle } from "lucide-react";
import { useAppData } from "../lib/store";

export function Notes() {
  const { notes } = useAppData();
  const [filter, setFilter] = useState("");
  const visible = notes.filter((note) => {
    if (!filter.trim()) return true;
    const needle = filter.trim().toLowerCase();
    return (
      (note.title || note.slug).toLowerCase().includes(needle) ||
      (note.tags || []).some((tag) => tag.toLowerCase().includes(needle))
    );
  });

  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="eyebrow">
            <span className="status-dot" /> STUDY
          </p>
          <h1 className="text-2xl font-medium text-zinc-100 mt-1">Field notes</h1>
          <p className="text-xs text-zinc-500 mt-1">
            {notes.length} note{notes.length === 1 ? "" : "s"} ·{" "}
            {notes.filter((n) => n.status === "needs_review").length} need review
          </p>
        </div>
        <input
          type="search"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter by title or tag"
          className="bg-[#111214] border border-white/[0.1] rounded-md px-2.5 py-1.5 text-xs text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-amber-400/60"
        />
      </div>

      {visible.length === 0 ? (
        <p className="text-sm text-zinc-500">
          {notes.length === 0 ? "No published notes yet — run a reel through the pipeline." : "No note matches that filter."}
        </p>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {visible.map((note) => (
            <Link
              key={note.slug}
              to={`/library/${encodeURIComponent(note.slug)}`}
              className="border border-white/[0.08] rounded-lg bg-[#16181D] p-4 hover:border-white/20 transition flex flex-col gap-2"
            >
              <div className="flex items-start justify-between gap-2">
                <h2 className="text-sm font-medium text-zinc-100 leading-snug">
                  {note.title || note.slug}
                </h2>
                {note.status === "needs_review" && (
                  <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" strokeWidth={1.5} />
                )}
              </div>
              <p className="text-[11px] text-zinc-500 font-mono truncate">{note.slug}</p>
              <div className="flex flex-wrap items-center gap-1.5 mt-auto pt-2">
                {(note.tags || []).slice(0, 3).map((tag) => (
                  <span
                    key={tag}
                    className="px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.08] text-[10px] text-zinc-400"
                  >
                    {tag}
                  </span>
                ))}
                {typeof note.grounding_score === "number" && (
                  <span className="ml-auto text-[10px] text-zinc-500 font-mono">
                    grounding {Math.round(note.grounding_score * 100)}%
                  </span>
                )}
              </div>
            </Link>
          ))}
        </div>
      )}
    </>
  );
}
