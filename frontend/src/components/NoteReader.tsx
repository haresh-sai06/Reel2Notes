import { useMemo, useState } from "react";
import { Eye, EyeOff, HelpCircle } from "lucide-react";
import { extractQuizItems, renderNoteHtml, splitLevel, type Level, type ViewerMode } from "../lib/notes";
import type { NoteDetail } from "../lib/api";

export function NoteReader({ note }: { note: NoteDetail }) {
  const [mode, setMode] = useState<ViewerMode>("beginner");
  const [revealed, setRevealed] = useState<Record<number, boolean>>({});

  const raw = note.body || note.markdown || "";
  const renderedHtml = useMemo(
    () => (mode === "quiz" ? "" : renderNoteHtml(splitLevel(raw, mode as Level))),
    [raw, mode]
  );
  const quizItems = useMemo(() => extractQuizItems(raw), [raw]);

  return (
    <section className="border border-white/[0.08] rounded-lg bg-[#16181D] flex-1 flex flex-col">
      <div className="px-5 py-3 border-b border-white/[0.08] flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1 bg-[#111214] p-0.5 rounded-md border border-white/[0.07]">
          {(["beginner", "intermediate", "deep"] as Level[]).map((level) => (
            <button
              key={level}
              onClick={() => setMode(level)}
              className={`px-3 py-1 rounded text-xs capitalize transition cursor-pointer ${
                mode === level
                  ? "bg-[#23262E] text-white font-medium"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              {level}
            </button>
          ))}
          <button
            onClick={() => setMode("quiz")}
            className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs transition cursor-pointer ${
              mode === "quiz"
                ? "bg-[#23262E] text-amber-300 font-medium"
                : "text-zinc-400 hover:text-zinc-200"
            }`}
          >
            <HelpCircle className="w-3 h-3" strokeWidth={1.5} />
            Quiz
            <span className="text-[10px] px-1.5 py-0.2 rounded bg-white/[0.06] text-zinc-300">
              {quizItems.length}
            </span>
          </button>
        </div>
        <div className="flex items-center gap-2 text-[11px] text-zinc-400">
          {typeof note.grounding_score === "number" && (
            <span className="px-2 py-0.5 rounded bg-white/[0.04] border border-white/[0.08] font-mono">
              grounding {Math.round(note.grounding_score * 100)}%
            </span>
          )}
          <span className="px-2 py-0.5 rounded bg-white/[0.04] border border-white/[0.08]">
            {note.status || "published"}
          </span>
        </div>
      </div>

      <div className="p-6 max-w-3xl">
        {mode === "quiz" ? (
          <div className="flex flex-col gap-4">
            <div className="flex items-center justify-between">
              <div className="text-xs text-zinc-400">
                {quizItems.length === 0
                  ? "No self-check or interview questions found in this note."
                  : `${Object.values(revealed).filter(Boolean).length} / ${quizItems.length} revealed`}
              </div>
              {quizItems.length > 0 && (
                <button
                  onClick={() => setRevealed({})}
                  className="text-xs text-zinc-400 hover:text-zinc-200 cursor-pointer"
                >
                  Reset all
                </button>
              )}
            </div>
            {quizItems.map((item, idx) => {
              const isRevealed = !!revealed[idx];
              return (
                <div
                  key={idx}
                  className="border border-white/[0.08] rounded-lg bg-[#111214] p-4 flex flex-col gap-3"
                >
                  <div className="flex items-start justify-between gap-3">
                    <p className="text-sm font-medium text-zinc-100">{item.question}</p>
                    <button
                      onClick={() => setRevealed((prev) => ({ ...prev, [idx]: !prev[idx] }))}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-white/[0.06] hover:bg-white/[0.12] text-xs text-zinc-200 shrink-0 cursor-pointer"
                    >
                      {isRevealed ? (
                        <>
                          <EyeOff className="w-3 h-3" /> Hide
                        </>
                      ) : (
                        <>
                          <Eye className="w-3 h-3" /> Reveal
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
          <article className="note-prose" dangerouslySetInnerHTML={{ __html: renderedHtml }} />
        )}
      </div>
    </section>
  );
}
