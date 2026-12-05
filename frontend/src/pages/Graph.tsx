import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Network } from "lucide-react";
import { useAppData } from "../lib/store";

export function Graph() {
  const { notes } = useAppData();
  const [focusSlug, setFocusSlug] = useState<string | null>(null);
  const navigate = useNavigate();

  const graphData = useMemo(() => {
    const published = notes.filter((n) => n.status !== "draft");
    const slugSet = new Set(published.map((n) => n.slug));
    const count = published.length || 1;
    const radius = Math.min(180, Math.max(110, count * 22));
    const cx = 320;
    const cy = 220;

    const nodes = published.map((n, idx) => {
      const angle = (2 * Math.PI * idx) / count - Math.PI / 2;
      return {
        ...n,
        x: count === 1 ? cx : cx + radius * Math.cos(angle),
        y: count === 1 ? cy : cy + radius * Math.sin(angle),
      };
    });

    const bySlug = new Map(nodes.map((n) => [n.slug, n]));
    const edges: { from: string; to: string; kind: "prereq" | "related" }[] = [];

    for (const n of published) {
      for (const p of n.prerequisites || []) {
        if (slugSet.has(p) && p !== n.slug) edges.push({ from: p, to: n.slug, kind: "prereq" });
      }
      for (const r of n.related || []) {
        if (slugSet.has(r) && r !== n.slug) edges.push({ from: n.slug, to: r, kind: "related" });
      }
    }

    return { nodes, edges, bySlug };
  }, [notes]);

  return (
    <>
      <div>
        <p className="eyebrow">
          <span className="status-dot" /> MAP
        </p>
        <h1 className="text-2xl font-medium text-zinc-100 mt-1">Concept Graph</h1>
        <p className="text-xs text-zinc-500 mt-1">How your notes depend on and connect to each other.</p>
      </div>

      <section className="border border-white/[0.08] rounded-lg bg-[#16181D] flex-1 flex flex-col min-h-[520px] overflow-hidden">
        <div className="px-5 py-3 border-b border-white/[0.08] flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Network className="w-4 h-4 text-amber-400" strokeWidth={1.5} />
            <h2 className="text-xs font-medium text-zinc-200">Concept Graph</h2>
            <span className="text-[11px] text-zinc-500">
              {graphData.nodes.length} notes · {graphData.edges.length} links
            </span>
          </div>
          <div className="flex items-center gap-4 text-[11px] text-zinc-400">
            <span className="inline-flex items-center gap-1.5">
              <span className="w-3 h-0.5 bg-amber-400 inline-block" />
              prerequisite
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="w-3 h-0.5 border-t border-dashed border-sky-400 inline-block" />
              related
            </span>
          </div>
        </div>

        {graphData.nodes.length === 0 ? (
          <div className="flex-1 flex items-center justify-center text-sm text-zinc-500">
            No published notes to graph yet
          </div>
        ) : (
          <div className="flex-1 grid grid-cols-1 xl:grid-cols-[1fr_280px] min-h-0">
            <div className="relative flex items-center justify-center p-4 overflow-auto">
              <svg viewBox="0 0 640 440" className="w-full max-w-[680px] h-auto">
                <defs>
                  <marker
                    id="arrow-prereq"
                    viewBox="0 0 10 10"
                    refX="18"
                    refY="5"
                    markerWidth="6"
                    markerHeight="6"
                    orient="auto-start-reverse"
                  >
                    <path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24" />
                  </marker>
                </defs>
                {graphData.edges.map((edge, idx) => {
                  const from = graphData.bySlug.get(edge.from);
                  const to = graphData.bySlug.get(edge.to);
                  if (!from || !to) return null;
                  const active = !focusSlug || edge.from === focusSlug || edge.to === focusSlug;
                  return (
                    <line
                      key={`${edge.from}-${edge.to}-${edge.kind}-${idx}`}
                      x1={from.x}
                      y1={from.y}
                      x2={to.x}
                      y2={to.y}
                      stroke={edge.kind === "prereq" ? "#fbbf24" : "#38bdf8"}
                      strokeWidth={active ? 1.75 : 1}
                      strokeOpacity={active ? 0.8 : 0.18}
                      strokeDasharray={edge.kind === "related" ? "4 4" : undefined}
                      markerEnd={edge.kind === "prereq" ? "url(#arrow-prereq)" : undefined}
                    />
                  );
                })}
                {graphData.nodes.map((node) => {
                  const isFocused = focusSlug === node.slug;
                  return (
                    <g
                      key={node.slug}
                      onMouseEnter={() => setFocusSlug(node.slug)}
                      onMouseLeave={() => setFocusSlug(null)}
                      onClick={() => navigate(`/library/${encodeURIComponent(node.slug)}`)}
                      className="cursor-pointer"
                    >
                      <circle
                        cx={node.x}
                        cy={node.y}
                        r={isFocused ? 11 : 8}
                        fill={isFocused ? "#fbbf24" : "#23262E"}
                        stroke={isFocused ? "#fef3c7" : "#71717a"}
                        strokeWidth={1.5}
                      />
                      <text
                        x={node.x}
                        y={node.y + 22}
                        textAnchor="middle"
                        className="fill-zinc-300 text-[10px] select-none"
                      >
                        {(node.title || node.slug).slice(0, 22)}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>

            <aside className="border-t xl:border-t-0 xl:border-l border-white/[0.08] p-4 flex flex-col gap-3 overflow-y-auto">
              <h3 className="text-xs font-medium text-zinc-300">
                {focusSlug ? graphData.bySlug.get(focusSlug)?.title || focusSlug : "Hover a node to inspect"}
              </h3>
              {focusSlug &&
                (() => {
                  const focused = graphData.bySlug.get(focusSlug);
                  if (!focused) return null;
                  return (
                    <div className="flex flex-col gap-3 text-xs">
                      <div>
                        <div className="text-[11px] text-zinc-500 mb-1">Prerequisites</div>
                        <div className="flex flex-wrap gap-1">
                          {(focused.prerequisites || []).length === 0 ? (
                            <span className="text-zinc-500">None</span>
                          ) : (
                            (focused.prerequisites || []).map((p) => (
                              <span
                                key={p}
                                className="px-2 py-0.5 rounded bg-amber-500/10 border border-amber-500/25 text-amber-300 text-[11px]"
                              >
                                {p}
                              </span>
                            ))
                          )}
                        </div>
                      </div>
                      <div>
                        <div className="text-[11px] text-zinc-500 mb-1">Related</div>
                        <div className="flex flex-wrap gap-1">
                          {(focused.related || []).length === 0 ? (
                            <span className="text-zinc-500">None</span>
                          ) : (
                            (focused.related || []).map((r) => (
                              <span
                                key={r}
                                className="px-2 py-0.5 rounded bg-sky-500/10 border border-sky-500/25 text-sky-300 text-[11px]"
                              >
                                {r}
                              </span>
                            ))
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })()}
            </aside>
          </div>
        )}
      </section>
    </>
  );
}
