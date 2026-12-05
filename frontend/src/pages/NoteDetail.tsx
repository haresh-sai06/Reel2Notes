import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { api, type NoteDetail as NoteDetailType } from "../lib/api";
import { NoteReader } from "../components/NoteReader";

export function NoteDetail() {
  const { slug = "" } = useParams();
  const [note, setNote] = useState<NoteDetailType | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setNote(null);
    setError("");
    api<NoteDetailType>(`/notes/${encodeURIComponent(slug)}`)
      .then((data) => {
        if (active) setNote(data);
      })
      .catch((err: Error) => {
        if (active) setError(err.message);
      });
    return () => {
      active = false;
    };
  }, [slug]);

  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <Link to="/library" className="text-xs text-zinc-400 hover:text-zinc-200 inline-flex items-center gap-1">
            <ArrowLeft className="w-3 h-3" /> Back to notes
          </Link>
          <h1 className="text-2xl font-medium text-zinc-100 mt-2">{note?.title || slug}</h1>
          <p className="text-[11px] text-zinc-500 font-mono">{slug}</p>
        </div>
        {note && (note.prerequisites || []).length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-400">
            <span className="text-zinc-500">Prerequisites</span>
            {(note.prerequisites || []).map((p) => (
              <Link
                key={p}
                to={`/library/${encodeURIComponent(p)}`}
                className="px-2 py-0.5 rounded bg-amber-500/10 border border-amber-500/25 text-amber-300"
              >
                {p}
              </Link>
            ))}
          </div>
        )}
      </div>

      {error ? (
        <p className="text-sm text-red-300">Could not load note: {error}</p>
      ) : !note ? (
        <p className="text-sm text-zinc-500">Loading note…</p>
      ) : (
        <NoteReader note={note} />
      )}
    </>
  );
}
