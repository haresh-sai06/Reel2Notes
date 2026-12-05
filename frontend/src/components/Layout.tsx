import { useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { AlertTriangle, Network, Play, Search, Upload } from "lucide-react";
import { api, type SearchMatch } from "../lib/api";
import { useAppData } from "../lib/store";

const NAV = [
  { to: "/", label: "Overview", end: true },
  { to: "/reels", label: "Reels", end: false },
  { to: "/processing", label: "Processing", end: false },
  { to: "/library", label: "Notes", end: false },
  { to: "/graph", label: "Concept Graph", end: false, icon: true },
];

export function Layout({ authEnabled, onLogout }: { authEnabled: boolean; onLogout: () => void }) {
  const { jobs, notes, setStatus, refresh } = useAppData();
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchMatch[] | null>(null);
  const [runningBatch, setRunningBatch] = useState(false);
  const navigate = useNavigate();
  const reviewQueue = notes.filter((n) => n.status === "needs_review");

  async function handleSearch(query: string) {
    setSearchQuery(query);
    if (!query.trim()) {
      setSearchResults(null);
      return;
    }
    try {
      const data = await api<{ matches: SearchMatch[] }>(`/search?q=${encodeURIComponent(query.trim())}&k=5`);
      setSearchResults(data.matches || []);
    } catch (error) {
      setStatus(`Search failed: ${(error as Error).message}`);
    }
  }

  async function handleRunAll() {
    setRunningBatch(true);
    setStatus("Batch started in background…");
    try {
      await api("/run", { method: "POST" });
    } catch (error) {
      setStatus(`Run failed: ${(error as Error).message}`);
    }
    setTimeout(() => {
      setRunningBatch(false);
      void refresh();
    }, 1500);
  }

  return (
    <div className="portal-shell min-h-screen bg-[#111214] text-[#ECEEF2] flex flex-col">
      <header className="portal-topbar h-12 border-b border-white/[0.08] px-6 flex items-center justify-between bg-[#141619]">
        <div className="portal-brand-row flex items-center gap-3">
          <span className="portal-monogram">
            r<span>2</span>n
          </span>
          <span className="portal-wordmark">
            reel<span>2</span>notes<span className="wordmark-period">.</span>
          </span>
          <span className="portal-edition">PRIVATE STUDY SPACE</span>
          <nav className="portal-tabs ml-4 flex items-center gap-1 bg-[#111214] p-0.5 rounded-md border border-white/[0.07]">
            {NAV.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) =>
                  `inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs transition ${
                    isActive
                      ? "bg-[#23262E] text-white font-medium"
                      : "text-zinc-400 hover:text-zinc-200"
                  }`
                }
              >
                {item.icon && <Network className="w-3 h-3" strokeWidth={1.5} />}
                {item.label}
              </NavLink>
            ))}
          </nav>
        </div>
        <div className="portal-top-actions flex items-center gap-4 text-xs text-zinc-400">
          <span className="portal-count">{String(jobs.length).padStart(2, "0")} REELS</span>
          <span className="portal-count">{String(notes.length).padStart(2, "0")} NOTES</span>
          <NavLink
            to="/add"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-white/[0.08] hover:bg-white/[0.14] text-zinc-200 font-medium transition"
          >
            <Upload className="w-3.5 h-3.5" strokeWidth={1.75} />
            Add reel
          </NavLink>
          <button
            onClick={handleRunAll}
            disabled={runningBatch}
            className="portal-run-button inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[#ECEEF2] text-[#111214] font-medium hover:bg-white transition disabled:opacity-50 cursor-pointer"
          >
            <Play className="w-3.5 h-3.5" strokeWidth={1.75} />
            Run pipeline
          </button>
          {authEnabled && (
            <button className="portal-signout" onClick={onLogout} type="button">
              Sign out <span aria-hidden="true">↗</span>
            </button>
          )}
        </div>
      </header>

      <div className="flex-1 grid grid-cols-1 lg:grid-cols-[300px_1fr] min-h-0">
        <aside className="portal-sidebar border-r border-white/[0.08] bg-[#141619]/60 p-4 flex flex-col gap-6 overflow-y-auto">
          <section className="flex flex-col gap-2">
            <h2 className="text-xs font-medium text-zinc-400">Search concepts</h2>
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-zinc-500 absolute left-2.5 top-2" strokeWidth={1.5} />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => void handleSearch(e.target.value)}
                placeholder="Search"
                className="w-full bg-[#111214] border border-white/[0.1] rounded-md pl-8 pr-2.5 py-1.5 text-xs text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-amber-400/60"
              />
            </div>
            {searchResults && (
              <ul className="flex flex-col gap-1 mt-1">
                {searchResults.length === 0 ? (
                  <li className="text-xs text-zinc-500">No matches</li>
                ) : (
                  searchResults.map((match) => (
                    <li key={match.note}>
                      <button
                        onClick={() => navigate(`/library/${encodeURIComponent(match.note)}`)}
                        className="w-full text-left px-2 py-1.5 rounded hover:bg-white/[0.05] text-xs flex items-center justify-between cursor-pointer"
                      >
                        <span className="text-zinc-200 truncate">{match.concept}</span>
                        <span className="text-zinc-500 font-mono text-[11px]">
                          {match.similarity.toFixed(2)}
                        </span>
                      </button>
                    </li>
                  ))
                )}
              </ul>
            )}
          </section>

          <section className="flex flex-col gap-2">
            <h2 className="text-xs font-medium text-zinc-400">
              Notes {reviewQueue.length > 0 && `(${reviewQueue.length} need review)`}
            </h2>
            <ul className="flex flex-col gap-0.5">
              {notes.length === 0 ? (
                <li className="text-xs text-zinc-500">No published notes yet</li>
              ) : (
                notes.map((note) => (
                  <li key={note.slug}>
                    <button
                      onClick={() => navigate(`/library/${encodeURIComponent(note.slug)}`)}
                      className="w-full text-left px-2.5 py-1.5 rounded-md text-xs flex items-center justify-between text-zinc-300 hover:bg-white/[0.04] transition cursor-pointer"
                    >
                      <span className="truncate">{note.title || note.slug}</span>
                      {note.status === "needs_review" && (
                        <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" strokeWidth={1.5} />
                      )}
                    </button>
                  </li>
                ))
              )}
            </ul>
          </section>

          <section className="mt-auto flex flex-col gap-2 border-t border-white/[0.06] pt-3">
            <NavLink to="/add" className="text-xs text-amber-300 hover:text-amber-200">
              + Upload or fetch a reel
            </NavLink>
            <NavLink to="/processing" className="text-xs text-zinc-400 hover:text-zinc-200">
              View processing queue
            </NavLink>
          </section>
        </aside>

        <main className="portal-main p-6 flex flex-col gap-6 overflow-y-auto">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
