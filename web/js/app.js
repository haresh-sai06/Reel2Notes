/* ==========================================================================
   reel2notes — single-page web UI (vanilla JS, no build step)
   ERP-inspired: dense, information-first, simultaneous progress.
   ========================================================================== */

(function () {
  "use strict";

  // ---------------- State ---------------------------------------------------
  const state = {
    base: window.location.origin,
    route: "#/",
    jobs: [],          // list of {sha256, path, status, stages:[...]}
    notes: [],         // list of {slug, title, status, grounding_score, tags, sources, path}
    currentNote: null,
    sse: null,
    connected: false,
    stages: [
      "transcribe",
      "frames",
      "ocr",
      "understand",
      "resolve",
      "write",
      "verify",
      "publish",
    ],
    stageLabels: {
      transcribe: "Transcribe",
      frames: "Frames",
      ocr: "OCR",
      understand: "Understand",
      resolve: "Resolve",
      write: "Write",
      verify: "Verify",
      publish: "Publish",
    },
    stageColor: {
      transcribe: "#4f46e5",
      frames: "#0891b2",
      ocr: "#7c3aed",
      understand: "#047857",
      resolve: "#b45309",
      write: "#1d4ed8",
      verify: "#be185d",
      publish: "#0f766e",
    },
  };

  // ---------------- DOM refs ----------------------------------------------
  const els = {
    sidebar: document.getElementById("sidebar"),
    navItems: document.querySelectorAll(".nav-item"),
    view: document.getElementById("view"),
    toastContainer: document.getElementById("toasts"),
    connectedBadge: document.getElementById("connected-badge"),
    reconnectBtn: document.getElementById("btn-reconnect"),
  };

  // ---------------- Helpers ------------------------------------------------
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function esc(html) {
    return String(html)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function shortSha(sha) {
    return sha ? sha.slice(0, 12) : "";
  }

  function statusSym(status) {
    const map = {
      succeeded: ["OK", "ok"],
      failed: ["FAIL", "fail"],
      pending: [".", "pend"],
      running: [">", "run"],
    };
    return map[status] || [status, "pend"];
  }

  function toast(msg, kind = "info") {
    const t = document.createElement("div");
    t.className = `toast ${kind === "error" ? "error" : kind === "success" ? "success" : ""}`;
    t.innerHTML = `<div class="toast-msg">${esc(msg)}</div><button class="toast-close" onclick="this.closest('.toast').remove()">×</button>`;
    els.toastContainer.appendChild(t);
    setTimeout(() => t.remove(), 5000);
  }

  function setConnected(on) {
    state.connected = on;
    const b = els.connectedBadge;
    if (!b) return;
    b.textContent = on ? "connected" : "disconnected";
    b.className = `badge ${on ? "ok" : "fail"}`;
  }

  // ---------------- API -----------------------------------------------------
  async function api(path, opts = {}) {
    const res = await fetch(`${state.base}${path}`, {
      headers: { "Content-Type": "application/json", ...opts.headers },
      ...opts,
    });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) return res.json();
    return res.text();
  }

  async function loadJobs() {
    try {
      state.jobs = await api("/jobs");
    } catch (e) {
      /* silent on refresh failures */
    }
  }

  async function loadNotes() {
    try {
      state.notes = await api("/notes");
    } catch (e) {
      /* silent */
    }
  }

  async function uploadFiles(files, caption) {
    if (!files || !files.length) return;
    const fd = new FormData();
    for (const f of files) fd.append("files", f, f.name);
    fd.append("caption", caption || "");
    const j = await api("/upload", { method: "POST", body: fd });
    toast(`Added ${j.added?.length ?? 0}, duplicates ${j.duplicates?.length ?? 0}`);
    await Promise.all([loadJobs(), loadNotes()]);
    render();
  }

  async function retrySha(sha) {
    await api(`/jobs/${encodeURIComponent(sha)}/retry`, { method: "POST" });
    toast("Retry queued");
    await loadJobs();
    render();
  }

  // ---------------- SSE -----------------------------------------------------
  function connectSSE() {
    if (state.sse) {
      try { state.sse.close(); } catch (_) {}
    }
    const es = new EventSource(`${state.base}/api/progress/stream`);
    state.sse = es;

    es.onopen = () => {
      setConnected(true);
      toast("Live progress connected", "success");
      loadJobs();
    };

    es.onerror = () => {
      setConnected(false);
      es.close();
      setTimeout(connectSSE, 3000);
    };

    es.addEventListener("message", (ev) => {
      try {
        const e = JSON.parse(ev.data);
        handleEvent(e);
      } catch (_) {}
    });
  }

  function handleEvent(e) {
    const t = e.type;
    const sha = e.sha256;
    const stage = e.stage;
    if (!sha || !stage) return;

    // Update in-memory job state
    let job = state.jobs.find((j) => j.sha256 === sha);
    if (!job) {
      job = { sha256: sha, path: e.source_file || "", status: "pending", stages: [] };
      state.jobs.push(job);
    }
    job.path = e.source_file || job.path;

    let st = job.stages.find((s) => s.stage === stage);
    if (!st) {
      st = { stage, status: "pending", attempts: 0, error: null };
      job.stages.push(st);
    }
    st.status = t === "job_succeeded" ? "succeeded" : t === "job_failed" ? "failed" : t === "job_skipped_cached" ? "succeeded" : "running";
    if (t === "job_failed") st.error = e.reason || "";
    if (t !== "job_failed") st.error = null;

    // Aggregate job status
    const statuses = job.stages.map((s) => s.status);
    if (statuses.some((s) => s === "failed")) job.status = "failed";
    else if (statuses.every((s) => s === "succeeded")) job.status = "succeeded";
    else if (statuses.some((s) => s === "running")) job.status = "running";
    else job.status = "pending";

    if (t === "job_failed") toast(`Failed: ${esc(job.path || shortSha(sha))} — ${esc(e.reason || "")}`, "error");
    if (t === "job_succeeded") toast(`Done: ${esc(job.path || shortSha(sha))}`, "success");

    render();
  }

  // ---------------- Renderers ---------------------------------------------
  function navLinkActive(route) {
    const map = {
      "#/": "dashboard",
      "#/upload": "upload",
      "#/pipeline": "pipeline",
      "#/documents": "documents",
      "#/review": "review",
      "#/settings": "settings",
      "#/export": "export",
    };
    return map[route] || "dashboard";
  }

  function setNav(route) {
    $$(".nav-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.route === navLinkActive(route));
    });
  }

  function progressHtml(stageKey, status, pct) {
    const [sym, cls] = statusSym(status);
    const fill = status === "running" ? Math.min(pct, 95) : status === "succeeded" ? 100 : 0;
    const color = state.stageColor[stageKey] || "#6b7280";
    return `
      <td class="pipeline-stage-td">
        <div class="pipeline-cell ${status === "pending" ? "empty" : ""}" title="${stageKey}: ${status}">
          <div class="cell-dot ${cls}" style="background:${status === "succeeded" ? "var(--success)" : status === "failed" ? "var(--danger)" : status === "running" ? color : "#d1d5db"}"></div>
          <div class="progress-mini"><div class="fill" style="width:${fill}%;background:${color}"></div></div>
          <span class="text-sm" style="font-size:0.6875rem;color:${cls === "fail" ? "var(--danger)" : cls === "run" ? "var(--primary)" : "var(--text-muted)"}">${sym}</span>
        </div>
      </td>
    `;
  }

  function renderDashboard() {
    const jobs = state.jobs;
    const total = jobs.length;
    const completed = jobs.filter((j) => (j.stages || []).length > 0 && j.stages.every((s) => s.status === "succeeded")).length;
    const failed = jobs.filter((j) => (j.stages || []).some((s) => s.status === "failed")).length;
    const running = jobs.filter((j) => (j.stages || []).some((s) => s.status === "running")).length;
    const pending = Math.max(0, total - completed - failed - running);

    const rows = jobs
      .map((j) => {
        const name = (j.path || shortSha(j.sha256)).split(/[\\/]/).pop();
        const cells = state.stages
          .map((s) => {
            const st = j.stages.find((x) => x.stage === s) || { status: "pending", attempts: 0 };
            return progressHtml(s, st.status, 0);
          })
          .join("");
        return `
          <tr>
            <td class="pipeline-reel" title="${esc(j.path || j.sha256)}" onclick="app.openNote('${esc(j.sha256)}')">
              <div class="truncate">${esc(name)}</div>
              <div class="text-sm text-muted font-mono" style="font-weight:400">${esc(shortSha(j.sha256))}</div>
            </td>
            ${cells}
          </tr>
        `;
      })
      .join("") || `<tr><td colspan="${state.stages.length + 1}" style="text-align:center;color:var(--text-muted);padding:var(--space-6)">No reels yet. Upload some.</td></tr>`;

    return `
      <div class="stat-grid">
        <div class="stat-card">
          <div class="stat-label">Reels</div>
          <div class="stat-value">${total}</div>
        </div>
        <div class="stat-card">
          <div class="stat-value text-success">${completed}</div>
          <div class="stat-label">Completed</div>
        </div>
        <div class="stat-card">
          <div class="stat-value text-danger">${failed}</div>
          <div class="stat-label">Failed</div>
        </div>
        <div class="stat-card">
          <div class="stat-value text-muted">${running}</div>
          <div class="stat-label">Running</div>
        </div>
        <div class="stat-card">
          <div class="stat-value text-muted">${pending}</div>
          <div class="stat-label">Pending</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div><div style="font-weight:700">Pipeline</div><div class="text-sm text-muted">All reels × stages, live</div></div>
          <div class="gap-2">
            <button class="btn btn-sm btn-ghost" onclick="app.runAll()">Run all stages</button>
            <button class="btn btn-sm btn-primary" onclick="location.href='#/upload'">Upload reel</button>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data">
            <thead>
              <tr>
                <th style="width:220px">Reel</th>
                ${state.stages.map((s) => `<th class="pipeline-stage-col" title="${state.stageLabels[s]}">${s.slice(0,3).toUpperCase()}</th>`).join("")}
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function bookmarkletCode() {
    const origin = location.origin;
    const code = `(async()=>{const api=${JSON.stringify(origin)};const v=document.querySelector('video');if(v&&v.src&&v.src.startsWith('http')){try{const r=await fetch(v.src);const b=await r.blob();const fd=new FormData();fd.append('files',b,'reel.mp4');fd.append('auto_run','true');const res=await fetch(api+'/upload',{method:'POST',body:fd});const j=await res.json();alert('reel2notes: added '+j.added.length+', duplicates '+j.duplicates.length);return;}catch(e){}}const res=await fetch(api+'/upload-url',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:location.href,auto_run:true})});const j=await res.json();alert(res.ok?'reel2notes: added '+j.added.length:'reel2notes error: '+(j.detail||res.status));})();`;
    return "javascript:" + encodeURIComponent(code);
  }

  function renderUpload() {
    return `
      <div class="card">
        <div class="card-body">
          <div class="dropzone" id="dropzone">
            <div style="font-size:2rem;opacity:0.4;margin-bottom:var(--space-2)">⬇</div>
            <div style="font-weight:600">Drop reel videos here</div>
            <p class="text-muted">Multiple files · .mp4 .mov .mkv .webm .avi .m4v</p>
            <input type="file" id="fileInput" multiple accept="video/*" style="display:none">
          </div>
          <div class="field mt-4">
            <label class="field-label">Or paste Reel / Shorts URL</label>
            <div class="gap-2">
              <input type="url" id="reelUrlInput" placeholder="https://www.instagram.com/reel/..." style="flex:1">
              <select id="browserCookies" style="width:140px">
                <option value="">No cookies</option>
                <option value="chrome">Chrome</option>
                <option value="edge">Edge</option>
                <option value="firefox">Firefox</option>
                <option value="brave">Brave</option>
              </select>
              <button class="btn btn-primary" id="btnFetchUrl">Fetch URL</button>
            </div>
            <p class="field-hint">Downloads via Cobalt or yt-dlp and deduplicates by SHA-256.</p>
          </div>
          <div class="field">
            <label class="field-label">Caption (optional)</label>
            <input type="text" id="captionInput" placeholder="e.g. saved tech reel">
          </div>
          <div class="field">
            <label style="display:inline-flex;align-items:center;gap:8px;cursor:pointer">
              <input type="checkbox" id="autoRunCheck" checked>
              <span class="text-sm">Auto-run pipeline after upload/fetch</span>
            </label>
          </div>
          <div class="gap-2">
            <button class="btn btn-primary" id="btnUpload">Upload selected</button>
            <button class="btn btn-ghost" onclick="app.runAll()">Run all stages</button>
            <a id="bookmarkletLink" class="btn btn-ghost" href="#" onclick="return false" title="Drag to bookmarks bar">Send to reel2notes</a>
            <button class="btn btn-ghost" id="btnCopyBookmarklet">Copy bookmarklet</button>
          </div>
          <div id="uploadMsg" class="text-sm text-muted mt-2"></div>
        </div>
      </div>
    `;
  }

  function renderDocuments() {
    const notes = state.notes;
    const rows = notes
      .map((n) => {
        const [sym, cls] = statusSym(n.status || "pending");
        return `
          <tr>
            <td><a href="#/documents/${encodeURIComponent(n.slug)}" class="font-medium">${esc(n.title || n.slug)}</a></td>
            <td><span class="badge ${cls}">${sym}</span></td>
            <td>${(n.grounding_score != null ? Number(n.grounding_score).toFixed(2) : "—")}</td>
            <td class="text-muted font-mono">${esc(shortSha(n.path || n.slug))}</td>
            <td>${(n.tags || []).map((t) => `<span class="badge" style="background:var(--border);color:var(--text-muted)">${esc(t)}</span>`).join(" ") || "—"}</td>
          </tr>
        `;
      })
      .join("") || `<tr><td colspan="5" style="text-align:center;color:var(--text-muted);padding:var(--space-6)">No notes published yet.</td></tr>`;

    return `
      <div class="card-header">
        <div><div style="font-weight:700">Published notes</div><div class="text-sm text-muted">Obsidian-compatible vault</div></div>
        <div class="gap-2">
          <input type="search" id="docSearchInput" placeholder="Semantic search concepts..." style="width:240px">
          <button class="btn btn-sm btn-primary" id="btnDocSearch">Search</button>
        </div>
      </div>
      <div id="docSearchResults" class="mb-4" style="display:none"></div>
      <div class="table-wrap">
        <table class="data">
          <thead>
            <tr><th>Title</th><th>Status</th><th>Grounding</th><th>Source</th><th>Tags</th></tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;
  }

  function renderReview() {
    const items = state.notes.filter((n) => n.status === "needs_review");
    const rows = items
      .map((n) => `
        <div class="review-item">
          <div>
            <div class="review-title">${esc(n.title || n.slug)}</div>
            <div class="review-meta">${esc(n.path || n.slug)} · grounding ${(n.grounding_score != null ? Number(n.grounding_score).toFixed(2) : "—")}</div>
          </div>
          <button class="btn btn-sm btn-primary ml-auto" onclick="app.openNote('${esc(n.slug)}')">Review</button>
        </div>
      `)
      .join("") || `<div class="empty-state" style="padding:var(--space-4)"><div class="empty-icon">✓</div><h3>Nothing needs review</h3><p>All published notes passed verification.</p></div>`;

    return `<div class="card"><div class="card-body">${rows}</div></div>`;
  }

  function renderSettings() {
    return `
      <div class="card">
        <div class="card-body">
          <div style="font-weight:700;margin-bottom:var(--space-2)">Configuration</div>
          <p class="text-sm text-muted">Edit <code>config.yaml</code> in the project root. Model names, thresholds, and paths live there — never hardcoded.</p>
          <div class="field mt-4">
            <label class="field-label">Config path</label>
            <input type="text" value="config.yaml" disabled class="bg-gray-100">
          </div>
          <div class="field">
            <label class="field-label">Ollama base URL</label>
            <input type="text" id="cfgOllamaUrl" placeholder="http://127.0.0.1:11434">
          </div>
          <div class="field">
            <label class="field-label">Writer model</label>
            <input type="text" id="cfgWriterModel" placeholder="qwen2.5:7b-instruct">
          </div>
          <div class="field">
            <label class="field-label">Understanding model (VLM)</label>
            <input type="text" id="cfgUnderstandModel" placeholder="qwen2.5vl:3b">
          </div>
          <div class="field">
            <label class="field-label">Embedding model</label>
            <input type="text" id="cfgEmbedModel" placeholder="nomic-embed-text">
          </div>
          <div class="field">
            <label class="field-label">Deep-level backend</label>
            <select id="cfgDeepBackend">
              <option value="local">local</option>
              <option value="api">api</option>
            </select>
          </div>
          <button class="btn btn-primary mt-4" onclick="app.saveConfig()">Save config</button>
          <p class="text-sm text-muted mt-2">Note: config is loaded from config.yaml on server start; UI edits are a convenience placeholder until persisted.</p>
        </div>
      </div>
    `;
  }

  function renderExport() {
    return `
      <div class="card">
        <div class="card-body">
          <div style="font-weight:700;margin-bottom:var(--space-1)">Export to Anki</div>
          <p class="text-sm text-muted">Builds one Anki deck per concept from self-check questions, interview questions, and cloze cards from key definitions. Requires <code>pip install -e .[anki]</code>.</p>
          <div class="gap-2 mt-4">
            <input type="text" id="ankiOutput" value="data/reel2notes.apkg" placeholder="Output .apkg path">
            <button class="btn btn-primary" onclick="app.exportAnki()">Export .apkg</button>
          </div>
        </div>
      </div>
    `;
  }

  async function renderNote(slug) {
    try {
      const note = await api(`/notes/${encodeURIComponent(slug)}`);
      state.currentNote = note;
      const body = note.body || note.markdown || "";
      // Extract level section
      const levels = { beginner: "# Beginner", intermediate: "# Intermediate", deep: "# Deep" };
      const available = Object.entries(levels).filter(([, h]) => body.includes(h)).map(([k]) => k);
      let active = available.includes("deep") ? "deep" : (available[0] || "deep");

      function renderMarkdown(md) {
        const blocks = [];
        let text = String(md || "").replace(/\r\n/g, "\n");
        // Extract fenced code blocks
        text = text.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
          const i = blocks.length;
          blocks.push(`<pre><code class="lang-${esc(lang)}">${esc(code.trimEnd())}</code></pre>`);
          return `\n@@BLOCK_${i}@@\n`;
        });
        // Convert numbered question + Answer outline pairs into collapsible Q&A cards
        text = text.replace(/^\s*(\d+\.)\s+\*\*([^*]+)\*\*\n\s*-\s*Answer outline:\s*(.+)$/gm, (_, num, q, ans) => {
          const i = blocks.length;
          blocks.push(`<details class="doc-details"><summary><span class="text-muted font-mono" style="margin-right:6px">${esc(num)}</span>${esc(q.trim())}</summary><div class="doc-details-body">${inlineMd(ans.trim())}</div></details>`);
          return `\n@@BLOCK_${i}@@\n`;
        });
        // Extract <details><summary>...</summary>...</details>
        text = text.replace(/<details>\s*<summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/gi, (_, sum, inner) => {
          const i = blocks.length;
          blocks.push(`<details class="doc-details"><summary>${inlineMd(sum.trim())}</summary><div class="doc-details-body">${inlineMd(inner.trim())}</div></details>`);
          return `\n@@BLOCK_${i}@@\n`;
        });

        function inlineMd(s) {
          let h = esc(s);
          h = h.replace(/`([^`]+)`/g, "<code>$1</code>");
          h = h.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
          h = h.replace(/\*([^*]+)\*/g, "<em>$1</em>");
          h = h.replace(/\[\[([^\]]+)\]\]/g, '<span class="tag" style="background:var(--border);color:var(--text)">$1</span>');
          h = h.replace(/\[reel\]/g, '<span class="tag reel">reel</span>');
          h = h.replace(/\[background\]/g, '<span class="tag bg">background</span>');
          h = h.replace(/\[needs-check\]/g, '<span class="tag conflict">needs-check</span>');
          return h;
        }

        const lines = text.split("\n");
        const out = [];
        let listType = null;
        const closeList = () => {
          if (listType) { out.push(`</${listType}>`); listType = null; }
        };

        for (const rawLine of lines) {
          const line = rawLine.trimEnd();
          if (!line.trim()) { closeList(); continue; }
          const blk = line.trim().match(/^@@BLOCK_(\d+)@@$/);
          if (blk) { closeList(); out.push(blocks[Number(blk[1])]); continue; }
          if (line.startsWith("### ")) { closeList(); out.push(`<h3>${inlineMd(line.slice(4))}</h3>`); continue; }
          if (line.startsWith("## ")) { closeList(); out.push(`<h2>${inlineMd(line.slice(3))}</h2>`); continue; }
          if (line.startsWith("# ")) { closeList(); out.push(`<h1>${inlineMd(line.slice(2))}</h1>`); continue; }
          if (line.startsWith("> ")) { closeList(); out.push(`<div class="doc-conflict">${inlineMd(line.slice(2))}</div>`); continue; }
          const ul = line.match(/^\s*[-*]\s+(.+)$/);
          if (ul) {
            if (listType !== "ul") { closeList(); listType = "ul"; out.push("<ul>"); }
            out.push(`<li>${inlineMd(ul[1])}</li>`);
            continue;
          }
          const ol = line.match(/^\s*\d+\.\s+(.+)$/);
          if (ol) {
            if (listType !== "ol") { closeList(); listType = "ol"; out.push("<ol>"); }
            out.push(`<li>${inlineMd(ol[1])}</li>`);
            continue;
          }
          closeList();
          out.push(`<p>${inlineMd(line)}</p>`);
        }
        closeList();
        return out.join("\n");
      }

      window._renderMarkdown = renderMarkdown;

      function sectionFor(key) {
        const title = levels[key];
        let idx = body.indexOf(title);
        if (idx < 0) return "<p class='text-muted'>No content for this level.</p>";
        let rest = body.slice(idx + title.length);
        const next = rest.search(/\n# (Beginner|Intermediate|Deep)/);
        const content = (next >= 0 ? rest.slice(0, next) : rest).trim();
        return `<div class="doc-section">${renderMarkdown(content)}</div>`;
      }

      const fm = note.frontmatter || {};
      return `
        <div class="doc-viewer">
          <div class="doc-header">
            <h1 class="doc-title">${esc(note.title || note.slug)}</h1>
            <div class="doc-meta">
              <span class="badge ok">Deep Dive</span>
              <span class="badge">${esc(note.status || "draft")}</span>
              <span class="badge">grounding ${(note.grounding_score != null ? Number(note.grounding_score).toFixed(2) : "—")}</span>
              ${Array.isArray(note.tags) ? note.tags.map((t) => `<span class="badge" style="background:var(--border);color:var(--text-muted)">${esc(t)}</span>`).join(" ") : ""}
              <span class="text-muted font-mono">${esc(shortSha(note.path || note.slug))}</span>
            </div>
            ${available.length > 1 ? `
            <div class="doc-tabs">
              ${available.map((k) => `<button class="doc-tab ${active === k ? "active" : ""}" onclick="app.setTab('${k}')">${k.charAt(0).toUpperCase() + k.slice(1)}</button>`).join("")}
            </div>` : ""}
          </div>
          <div class="doc-body" id="docBody">${sectionFor(active)}</div>
          <div class="doc-actions">
            <button class="btn btn-sm btn-ghost" onclick="app.copyNote()">Copy markdown</button>
            <button class="btn btn-sm btn-primary" onclick="app.openVaultNote('${esc(note.slug)}')">Open in vault</button>
          </div>
        </div>
      `;
    } catch (e) {
      return `<div class="empty-state"><h3>Note not found</h3><p>${esc(e.message || String(e))}</p></div>`;
    }
  }

  // ---------------- Router --------------------------------------------------
  async function render() {
    const route = window.location.hash || "#/";
    state.route = route;
    setNav(route);
    const view = els.view;
    view.innerHTML = "";

    if (route === "#/" || route === "#") {
      await loadJobs();
      view.innerHTML = renderDashboard();
    } else if (route === "#/upload") {
      await loadJobs();
      view.innerHTML = renderUpload();
      setupUploadHandlers();
    } else if (route === "#/pipeline") {
      await loadJobs();
      view.innerHTML = renderDashboard(); // same grid, full width
    } else if (route === "#/documents") {
      await loadNotes();
      view.innerHTML = renderDocuments();
      setupDocumentSearch();
    } else if (route === "#/review") {
      await loadNotes();
      view.innerHTML = renderReview();
    } else if (route === "#/settings") {
      view.innerHTML = renderSettings();
      await loadSettingsForm();
    } else if (route === "#/export") {
      view.innerHTML = renderExport();
    } else if (route.startsWith("#/documents/")) {
      const slug = route.split("#/documents/")[1].split("?")[0];
      view.innerHTML = await renderNote(decodeURIComponent(slug));
    } else {
      view.innerHTML = `<div class="empty-state"><h3>Unknown route</h3><p>${esc(route)}</p></div>`;
    }
  }

  function setupDocumentSearch() {
    const input = $("#docSearchInput");
    const btn = $("#btnDocSearch");
    const out = $("#docSearchResults");
    if (!input || !btn || !out) return;
    const runSearch = async () => {
      const q = (input.value || "").trim();
      if (!q) { out.style.display = "none"; out.innerHTML = ""; return; }
      out.style.display = "block";
      out.innerHTML = `<div class="text-sm text-muted">Searching...</div>`;
      try {
        const res = await api(`/search?q=${encodeURIComponent(q)}&k=5`);
        const matches = res.matches || [];
        if (!matches.length) {
          out.innerHTML = `<div class="card"><div class="card-body text-sm text-muted">No matching concepts found.</div></div>`;
          return;
        }
        out.innerHTML = `<div class="card"><div class="card-body">${matches.map((m) => `
          <div class="review-item">
            <div><a href="#/documents/${encodeURIComponent(m.note)}" class="font-medium">${esc(m.concept)}</a></div>
            <span class="badge ml-auto font-mono">${Number(m.similarity).toFixed(2)}</span>
          </div>`).join("")}</div></div>`;
      } catch (e) {
        out.innerHTML = `<div class="text-sm text-muted">Search error: ${esc(e.message)}</div>`;
      }
    };
    btn.onclick = runSearch;
    input.onkeydown = (e) => { if (e.key === "Enter") runSearch(); };
  }

  async function loadSettingsForm() {
    try {
      const s = await api("/api/settings");
      if ($("#cfgOllamaUrl")) $("#cfgOllamaUrl").value = s.ollama_base_url || "";
      if ($("#cfgWriterModel")) $("#cfgWriterModel").value = s.writer_model || "";
      if ($("#cfgUnderstandModel")) $("#cfgUnderstandModel").value = s.understanding_model || "";
      if ($("#cfgEmbedModel")) $("#cfgEmbedModel").value = s.embedding_model || "";
      if ($("#cfgDeepBackend")) $("#cfgDeepBackend").value = s.deep_level_backend || "local";
    } catch { /* ignore */ }
  }

  function setupUploadHandlers() {
    const dz = $("#dropzone");
    const input = $("#fileInput");
    if (!dz) return;

    const autoRun = () => Boolean($("#autoRunCheck") && $("#autoRunCheck").checked);

    dz.onclick = () => input.click();
    dz.ondragover = (e) => { e.preventDefault(); dz.classList.add("drag-active"); };
    dz.ondragleave = () => dz.classList.remove("drag-active");
    dz.ondrop = async (e) => {
      e.preventDefault();
      dz.classList.remove("drag-active");
      await uploadFiles(e.dataTransfer.files, $("#captionInput").value);
      if (autoRun()) await window.app.runAll();
    };

    input.onchange = async (e) => {
      await uploadFiles(e.target.files, $("#captionInput").value);
      if (autoRun()) await window.app.runAll();
    };

    const btn = $("#btnUpload");
    if (btn) btn.onclick = async () => {
      await uploadFiles(input.files, $("#captionInput").value);
      if (autoRun()) await window.app.runAll();
    };

    const btnUrl = $("#btnFetchUrl");
    if (btnUrl) btnUrl.onclick = async () => {
      const url = ($("#reelUrlInput").value || "").trim();
      if (!url) return;
      const msg = $("#uploadMsg");
      if (msg) msg.textContent = "Downloading reel via Cobalt / yt-dlp...";
      try {
        const res = await api("/upload-url", {
          method: "POST",
          body: JSON.stringify({
            url,
            caption: $("#captionInput").value || "",
            cookies_from_browser: ($("#browserCookies") && $("#browserCookies").value) || "",
            auto_run: autoRun(),
          }),
        });
        $("#reelUrlInput").value = "";
        const txt = `Added ${res.added?.length || 0}, duplicates ${res.duplicates?.length || 0}${res.auto_started ? " · pipeline started" : ""}`;
        if (msg) msg.textContent = txt;
        toast(txt);
        await loadJobs();
      } catch (e) {
        if (msg) msg.textContent = `Error: ${e.message}`;
        toast(`Fetch failed: ${e.message}`, "error");
      }
    };

    const bmLink = $("#bookmarkletLink");
    const bmHref = bookmarkletCode();
    if (bmLink) bmLink.setAttribute("href", bmHref);
    const btnCopyBm = $("#btnCopyBookmarklet");
    if (btnCopyBm) btnCopyBm.onclick = () => {
      navigator.clipboard?.writeText(bmHref).then(() => toast("Bookmarklet copied"));
    };
  }

  // ---------------- Exposed API (for HTML inline handlers) ------------------
  window.app = {
    openNote: (sha) => {
      // Try to match a note by source sha prefix
      const note = state.notes.find((n) => (n.sources || []).join(" ").includes(sha) || n.path?.includes(sha));
      if (note) location.hash = `#/documents/${encodeURIComponent(note.slug)}`;
      else toast("No published note for this reel yet.");
    },
    setTab: (key) => {
      $$(".doc-tab").forEach((el) => el.classList.toggle("active", el.textContent.toLowerCase().includes(key.charAt(0).toUpperCase() + key.slice(1))));
      const body = (state.currentNote && state.currentNote.body) || "";
      const levels = { beginner: "# Beginner", intermediate: "# Intermediate", deep: "# Deep" };
      let idx = body.indexOf(levels[key]);
      if (idx < 0) {
        $("#docBody").innerHTML = "<p class='text-muted'>No content for this level.</p>";
        return;
      }
      let rest = body.slice(idx + levels[key].length);
      const next = rest.search(/\n# (Beginner|Intermediate|Deep)/);
      const content = (next >= 0 ? rest.slice(0, next) : rest).trim();
      const html = window._renderMarkdown ? window._renderMarkdown(content) : esc(content);
      $("#docBody").innerHTML = `<div class="doc-section">${html}</div>`;
      $$(".doc-tab").forEach((el) => el.classList.toggle("active", el.textContent.trim().toLowerCase() === key));
    },
    copyNote: () => {
      const text = (state.currentNote && state.currentNote.markdown) || "";
      navigator.clipboard.writeText(text).then(() => toast("Markdown copied"));
    },
    openVaultNote: (slug) => toast(`Vault note: ${slug}`),
    runAll: async () => {
      try {
        await api("/run", { method: "POST" });
        toast("Pipeline started");
        await loadJobs();
        render();
      } catch (e) {
        toast(`Start failed: ${e.message}`, "error");
      }
    },
    exportAnki: async () => {
      try {
        const res = await fetch("/export-anki", { method: "POST" });
        if (!res.ok) {
          const j = await res.json().catch(() => ({}));
          throw new Error(j.detail || `HTTP ${res.status}`);
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "reel2notes.apkg";
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        toast("Downloaded reel2notes.apkg");
      } catch (e) {
        toast(`Export failed: ${e.message}`, "error");
      }
    },
    saveConfig: async () => {
      try {
        await api("/api/settings", {
          method: "POST",
          body: JSON.stringify({
            ollama_base_url: $("#cfgOllamaUrl")?.value,
            writer_model: $("#cfgWriterModel")?.value,
            understanding_model: $("#cfgUnderstandModel")?.value,
            embedding_model: $("#cfgEmbedModel")?.value,
            deep_level_backend: $("#cfgDeepBackend")?.value,
          }),
        });
        toast("Saved config.yaml");
      } catch (e) {
        toast(`Save failed: ${e.message}`, "error");
      }
    },
  };

  // ---------------- Init ----------------------------------------------------
  window.addEventListener("hashchange", render);
  window.addEventListener("DOMContentLoaded", () => {
    connectSSE();
    render();
    setInterval(loadJobs, 5000);
    setInterval(loadNotes, 5000);
  });
})();
