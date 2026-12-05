# reel2notes

Local-first pipeline that turns **saved** tech Instagram reels (you drop the
video files in yourself) into structured, Obsidian-compatible Markdown study
notes. Phase 1: transcribe + write. Phase 2: durable job state, staged
batching, retries with backoff, watch mode, CLI status/retry/requeue.
Phase 3: `frames` (scene-change, â‰¤12, first+last, perceptual-hash dedup,
JPEG â‰¤1024) + `ocr` (PaddleOCR, RapidOCR fallback, CPU-preferred, confidence
â‰¥0.5, repeat-merge, `likely_code`, `ocr.json`) + `debug contact-sheet`.

Phase 4: `understand` stage â€” local VLM (Ollama) â†’ schema-validated
`ReelUnderstanding` + `understanding.json`, transcript+OCR+â‰¤6 frames input,
text-only fallback recorded, `run --stage understand --compare`.

Phase 5: `resolve` stage â€” canonical concept normalization, flat numpy concept
index, cosine candidate search, LLM same/related/new, `resolution.json`.
Models unloaded + batched stage-by-stage (one GPU model at a time).

Phase 6: `write` stage reworked into THREE schema-validated passes
(beginner/intermediate/deep), each own Jinja template + own prompt,
`[reel]`/`[background]` source tagging, merge mode + Conflicts, writer loaded
once per batch, `write.deep_level_backend: local|api`.

Phase 7: `verify` stage - fresh-context fact-check, no writer reasoning,
unsupported/contradicted/factual-error/missing flags, `[needs-check]`, high ->
needs_review + Review callout, `grounding_score`, `verify.json`.

Phase 8: `publish` stage + `export-anki`. Obsidian `concepts/`, `sources/`,
`[[wikilinks]]`, index + map-of-content, git vault, one commit per note; Anki
one deck per concept (genanki: self-check + interview + cloze).

Phase 9: local FastAPI service (`reel2notes serve`, 127.0.0.1, no auth) + single-page
web UI (`web/index.html`): multi-upload + caption, per-reel progress, 3-level
note viewer, needs_review queue, semantic search, background `POST /run`.

Phase 10: containerized - `docker-compose` (api + worker[GPU] + optional ollama),
volumes, env+config, healthchecks, restart, GPU lock, `reel2notes worker`
batch mode, `REEL2NOTES_*` env overrides. Windows + optional AWS appendix.

Phase 11: trustworthy - gold set + regression (`eval-gold`), config comparison
(`eval-compare`), prompt-file versioning in frontmatter, edge cases, retention
(`retain` + disk usage), `whisper.translate_to_english`.

No scraping, no downloading from Instagram. Manual ingestion only.

## Requirements

- Windows 11, Python 3.11
- `ffmpeg` on PATH (e.g. `winget install Gyan.FFmpeg` or `choco install ffmpeg`)
- [Ollama](https://ollama.com) running locally; the writer model pulled, e.g.
  `ollama pull qwen2.5:7b-instruct` (name comes from `config.yaml`, not code)
- Nothing else model-wise runs concurrently: **one GPU model at a time**;
  GPU memory is released between stages.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .[dev]
# OCR stage (optional; lazily imported): primary + fallback engines
pip install -e .[ocr]
# Anki export (optional; lazily imported)
pip install -e .[anki]
# Local FastAPI service + web UI (optional; CLI unaffected)
pip install -e .[api]
```

## Layout

```
config.yaml                 # all model names + thresholds
src/reel2notes/
  config.py                 # pydantic config + YAML loading
  cli.py                    # python -m reel2notes run|status|retry|requeue|watch|ingest
  db.py                     # SQLite durable state: videos + stage_runs (data/reel2notes.db)
  stages/pipeline.py        # Stage enum, run_stage/run_all, retries + backoff, GPU freed
  stages/ingest.py          # inbox scan, SHA-256, dedup (same hash diff name ignored)
  stages/transcribe.py      # sha256 -> ffmpeg 16kHz mono wav -> faster-whisper
  stages/frames.py          # scene-change + first/last + aHash dedup + JPEG<=1024 + frames.json
  stages/ocr.py             # PaddleOCR + RapidOCR fallback + conf>=0.5 + merge + likely_code + ocr.json
  stages/contact_sheet.py   # debug HTML contact sheet (thumbnail + OCR)
  stages/understand.py      # local VLM -> ReelUnderstanding + fallback + understanding.json
  stages/resolve.py         # canonical titles + concept embed + cosine + LLM decision + prereqs
  stages/concept_index.py   # flat numpy concept index (index.npy + meta.json); cosine
  stages/write.py           # cached transcript -> Ollama -> schema-validated note
  llm/ollama_client.py      # stdlib-urllib Ollama /api/generate client
  llm/validate.py           # schema validation + retry(<= max_retries) then fail
  models/                   # pydantic models (transcript, note, artifacts, understanding, job)
  templates/note.md.tmpl    # (Phase-1) Obsidian note template
  templates/beginner.md.j2 / intermediate.md.j2 / deep.md.j2 / note.md.j2   # Phase-6 Jinja
  templates/beginner.prompt.j2 / intermediate.prompt.j2 / deep.prompt.j2    # Phase-6 own prompts
data/inbox/                 # drop reels here (.mp4 .mov .mkv .webm .avi .m4v)
data/cache/<sha256>/        # audio.wav, transcript.json, note.json, note.md, write/*.json,
                            #   frames/frame_*.jpg + frames/frames.json, ocr.json, contact_sheet.html,
                            #   understanding.json
data/vault/                 # Obsidian vault output
tests/                      # pytest (pure logic)
```

## Usage

```powershell
# 1. drop up to 3 reels into data\inbox
Copy-Item C:\path\to\reel1.mp4, C:\path\to\reel2.mp4, C:\path\to\reel3.mp4 data\inbox\

# 2. stage by stage (batch; no model swapping)
python -m reel2notes run --stage transcribe
python -m reel2notes run --stage write

# or everything in one go (GPU freed between stages)
python -m reel2notes run --stage all        # == run --all

# custom config location
python -m reel2notes run --stage all --config C:\path\to\config.yaml

# --- Phase 2: durable state CLI ---
python -m reel2notes status                 # table of videos by stage (attempts shown)
python -m reel2notes retry <sha256>         # reset failed stages -> pending (attempts=0)
python -m reel2notes requeue --stage write  # reset stage + downstream -> pending
python -m reel2notes requeue --stage frames
python -m reel2notes requeue --stage ocr

# --- Phase 3: frames + ocr ---
python -m reel2notes run --stage frames
python -m reel2notes run --stage ocr

# --- Phase 4: understand (local VLM) ---
python -m reel2notes run --stage understand
python -m reel2notes run --stage understand --compare     # text-only vs with-frames diff

# --- Phase 5: resolve (concept graph) ---
python -m reel2notes run --stage resolve
python -m reel2notes run --stage verify

# --- Phase 11: trustworthy ---
python -m reel2notes eval-gold [--gold-dir evals\gold] [--work-dir data\eval-work] [--output report.md]
python -m reel2notes eval-compare [--set whisper-medium --set whisper-large]   # + vlm-3b/4b, writer-8b-local/api-deep, name=key=value
python -m reel2notes retain [--dry-run]                                        # retention + disk usage                                # Phase 7: fresh-context fact-check

# --- Phase 8: publish + Anki ---
python -m reel2notes run --stage publish
python -m reel2notes export-anki [--output data\reel2notes.apkg]   # pip install -e .[anki]

# --- Phase 9: local API + web UI (127.0.0.1, no auth; CLI still works) ---
python -m reel2notes serve [--port 8000]      # pip install -e .[api]; then open http://127.0.0.1:8000

# API (same stage functions as CLI):
#   POST /upload            multiple files + optional `caption`; same SHA-256 check; writes inbox; no scraping
#   GET  /jobs              GET /jobs/{sha}     POST /jobs/{sha}/retry
#   GET  /notes             GET /notes/{slug}
#   GET  /search?q=...&k=5  semantic search over concepts (local embeddings + flat numpy)
#   POST /run               background worker: ingest + run all stages, one at a time (not re-entrant)
#   GET  /                  single-page UI (web/index.html): drag-drop multi-upload, progress, 3-level tabs, review queue
# `ollama pull nomic-embed-text` + resolve model; names in config.yaml
# model: `ollama pull qwen2.5vl:3b`; name in config.yaml ollama.understanding_model
python -m reel2notes debug contact-sheet <sha256>            # writes cache\<sha>\contact_sheet.html
python -m reel2notes debug contact-sheet <sha256> --output .\sheet.html
python -m reel2notes ingest                 # scan inbox once
python -m reel2notes watch                  # poll inbox every watch_interval_seconds (30), ingest new
```

## Job state (SQLite)

- `videos(sha256 pk, path, added_at, status, error)`
- `stage_runs(id, sha256, stage, status, started_at, finished_at, attempts, error)`, unique `(sha256, stage)`
- `status`: `pending | running | succeeded | failed`; transitions validated;
  stale `running` reset to `pending` at startup; `succeeded` terminal unless
  requeued/reset explicitly.
- `Stage`: `transcribe, frames, ocr, understand, resolve, write, verify, publish` (fixed order).
  Registered processors slot into the chain. `run_stage` selects videos whose
  required prerequisite stages are `succeeded` (optional per-processor
  `requires`; default = previous registered stage) and current stage is
  `pending`/`failed` with `attempts < stages.max_attempts` (3).
  Registered: `transcribe`, `frames`, `ocr`, `understand`, `resolve`, `write`, `verify`, `publish`.
  `write.requires = transcribe` (Phase-1 preserved); `framesâ†transcribe`,
  `ocrâ†frames`, `understandâ†ocr`, `resolveâ†understand`, `verifyâ†write`. `run --all` order:
  `transcribe â†’ frames â†’ ocr â†’ understand â†’ resolve â†’ write â†’ verify`.
- **Batching:** `run_stage(stage)` processes the whole runnable batch for one
  stage before returning; `run --all` runs registered stages in order.
- **Retries:** per-stage `attempts`, failed re-selected while `attempts < 3`;
  simple exponential backoff `min(cap, base * 2**(n-1))`; error text stored.
  Layered on Phase 1: LLM schema-invalid output still retried â‰¤2 then
  `failed` + reason; stage retry can re-run the stage; outputs unchanged.
- **Dedup:** SHA-256 keyed; same hash + different filename ignored.
- **Legacy:** Phase-1 `jobs` table auto-migrated to `videos` + `stage_runs`
  (original table preserved as `jobs_legacy`).

Exit code `0` on success; `1` if any job failed (see `job_failed` logs with
`reason`, and `status='failed'` rows in `data/reel2notes.db`). Re-running is
safe: cached outputs keyed by SHA-256 are skipped; `failed` jobs are retried;
stale `running` jobs are reset.

## Guarantees

- **Every stage idempotent + resumable.** Outputs cached on disk keyed by
  video SHA-256; job state in SQLite `(sha256, stage)`.
- **Batched stage-by-stage.** All reels through stage N before N+1; GPU
  memory freed (Whisper unload + gc; Ollama `keep_alive=0`) between stages.
- **Schema-validated LLM output.** `StudyNote` pydantic schema; Ollama JSON
  schema `format`; retry up to `llm.max_retries` (2) on invalid output; then
  job `failed` with reason.
- **No invented facts.** Summary/key points/(reel) examples must be supported
  by the transcript; anything added is separated under
  *Background knowledge added by the model*.
- **Model names + thresholds in `config.yaml` only.**
- **Observability.** structlog; per-stage `duration_seconds` + `peak_vram_mib`
  (nvidia-smi sampling); `job_started/succeeded/failed/skipped_cached`.
- **GPU hygiene.** Whisper deleted + CTranslate2 unload + `gc.collect()`;
  Ollama unloaded with `keep_alive=0`; free between stages. One model loaded
  at a time.

## Tests

```powershell
python -m pytest
```

Pure-logic coverage: job state transitions, config parsing/thresholds,
SHA-256, video discovery, ffmpeg arg construction, transcript parsing,
slugify, frontmatter rendering, template rendering, schema validation +
retry counting, VRAM parsing. (No GPU/model downloads needed for tests.)

## Containerization (Phase 10)

`Dockerfile.api`, `Dockerfile.worker`, `docker-compose.yml`, `.env.example`.
**No scraping; manual only.** CLI inside containers calls the same stage
functions. `api` binds 127.0.0.1; no auth. One GPU model at a time; **GPU lock
file** `data/cache/.gpu.lock` (atomic `O_EXCL`, released in `finally`) shared
across worker/api/CLI on the shared `/data` volume â€” only one GPU stage runs at
a time. Stale locks (killed process) must be removed manually.

### Services

- `api` â€” FastAPI + UI on `127.0.0.1:8000`; healthcheck `GET /jobs`; restart `unless-stopped`.
- `worker` â€” **GPU batch worker**: poll inbox; *when inbox has new jobs, run ALL stages in order, then idle*; `reel2notes worker [--interval 30] [--once]`; `nvidia` GPU reservation; healthcheck `reel2notes status`; restart `unless-stopped`.
- `ollama` â€” `ollama/ollama` (GPU), model cache volume, profile `ollama`, healthcheck `ollama list`. **Or use host Ollama**: `REEL2NOTES_OLLAMA_BASE_URL=http://host.docker.internal:11434` (`extra_hosts host.docker.internal:host-gateway`). Default `http://ollama:11434`.

### Volumes & config

`./data` â†’ `/data` (inbox/cache/vault/db/concepts); `ollama-models`; `reel2notes-cache`; `./config.yaml` read-only. **Config via `config.yaml` + env**: any `REEL2NOTES_<SECTION>_<KEY>` / `REEL2NOTES_<TOP_LEVEL_KEY>` (e.g. `REEL2NOTES_OLLAMA_BASE_URL`, `REEL2NOTES_WHISPER_MODEL_SIZE`, `REEL2NOTES_LLM_MAX_RETRIES`, `REEL2NOTES_PATHS_DATABASE`, `REEL2NOTES_OLLAMA_WRITER_MODEL`, `REEL2NOTES_WRITE_DEEP_LEVEL_BACKEND`), `.env` + `env_file`. `REEL2NOTES_API_KEY` for `write.api_key_env`. Nothing model-related hardcoded.

### Worker batch mode (non-Docker too)

`python -m reel2notes worker [--interval 30] [--once]`. On each tick: `reset_stale_running` + `ingest_inbox`; if **new jobs** or any runnable stage, acquire **GPU lock**, `run_all` (transcribeâ†’framesâ†’ocrâ†’understandâ†’resolveâ†’writeâ†’verifyâ†’publish, one model at a time, GPU freed between), release, **idle**. `--once` single pass. Safe to run alongside `api` (`POST /run` uses in-process `_RUN_LOCK` **and** the same GPU lock file).

### Copy-paste (Windows PowerShell + Docker Desktop, WSL2)

```powershell
cd C:\Users\share\Documents\Reel2Notes
Copy-Item .env.example .env

docker compose build
docker compose --profile ollama up -d        # container Ollama (GPU); pull models once:
docker compose exec ollama ollama pull qwen2.5:7b-instruct
docker compose exec ollama ollama pull qwen2.5vl:3b
docker compose exec ollama ollama pull nomic-embed-text
docker compose ps                            # health
# open http://127.0.0.1:8000  (drag-drop reels)  OR drop files in data\inbox
docker compose logs -f worker

# ...or use host Ollama instead of the container:
docker compose down
$env:REEL2NOTES_OLLAMA_BASE_URL = "http://host.docker.internal:11434"
docker compose up -d                         # api + worker; host Ollama must be running

docker compose down
```

### Windows notes

- **WSL2 backend** required for GPU + Linux containers: `wsl --install`, Docker Desktop â†’ Settings â†’ *Use WSL 2 based engine*; `wsl --update`.
- **`.wslconfig`** at `%UserProfile%\.wslconfig`, then `wsl --shutdown`:

```ini
[wsl2]
memory=10GB            # 10-12GB on a 16GB laptop; leave headroom for Windows
processors=8
swap=4GB
```

(10â€“12 GB WSL2 cap; the workload itself is designed for ~10 GB total / one 6 GB-VRAM model at a time.)
- **NVIDIA Container Toolkit**: recent Docker Desktop + WSL2 NVIDIA driver usually suffice; otherwise install the toolkit inside WSL2 (`nvidia-ctk runtime configure`, restart Docker). Verify `docker run --rm --gpus all nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04 nvidia-smi`.
- **Ollama**: install on host (Windows) `ollama serve`, or use the `ollama` service. `host.docker.internal` reaches host services.
- **ffmpeg/git** are inside the worker image; not needed on host for containers.

### Optional appendix: AWS

**Small always-on instance serves ONLY vault + search + API**; **GPU work stays on your laptop**, or on an **on-demand GPU spot instance started/stopped by a script**. Nothing here scrapes; synced vault is your data.

- **Serving node (small, always-on; no GPU):** e.g. `t4g.small`/`t3.small`. Run the [AWS serving stack](./infra/aws/README.md), which requires an admin username, password, and session secret in `.env`, terminates TLS with Caddy, and protects application APIs with an HTTP-only session cookie. Semantic `/search` needs read access to embeddings + an embedding model reachable (or precomputed index); **no GPU stages run here**.
- **Vault sync:** `git` vault (Phase 8 auto-commits) â†’ push/pull a remote; or `aws s3 sync data/vault s3://bucket/vault`. Serving node pulls; laptop pushes after `publish`.
- **GPU work on laptop (default):** laptop runs `worker`; syncs `data/` (SQLite + cache + concepts + vault) to serving node / S3; serving node reloads.
- **On-demand GPU spot instance (start/stop by script):** `g4dn.xlarge`/`g5.xlarge` (T4/A10; 16 GB, one model at a time) + AMI w/ NVIDIA driver + Docker + toolkit + this image. Script:

```bash
# start-gpu.sh: launch spot, wait for readiness, run worker batch, sync, stop
set -euo pipefail
ID=$(aws ec2 run-instances --image-id "$AMI" --instance-type g4dn.xlarge \
     --instance-market-options 'MarketType=spot' --key-name "$KEY" \
     --security-group-ids "$SG" --subnet-id "$SUBNET" \
     --query Instances[0].InstanceId --output text)
trap 'aws ec2 terminate-instances --instance-ids "$ID"' EXIT   # stop when done
aws ec2 wait instance-status-ok --instance-ids "$ID"
IP=$(aws ec2 describe-instances --instance-ids "$ID" --query Reservations[0].Instances[0].PublicIpAddress --output text)
ssh -o StrictHostKeyChecking=no "ec2-user@$IP" '
  sudo docker compose -f /app/docker-compose.yml up -d ollama &&
  aws s3 sync s3://bucket/data /data &&
  sudo docker compose run --rm worker &&
  aws s3 sync /data s3://bucket/data'
```

Keep S3/IAM + keys in your AWS setup; **no secrets in repo**. Spot GPU quotas/costs are yours. This is an appendix; nothing in the local pipeline requires AWS.

## Agent skills

Project skills live in `.agents/skills/` and are available to GitHub Copilot and other compatible agents. The selected skills are pinned to upstream commits; source revisions are recorded in each skill's metadata, and license details are in the [third-party notices](.agents/skills/THIRD_PARTY_NOTICES.md).

- [Karpathy guidelines](.agents/skills/karpathy-guidelines/SKILL.md) — keep changes simple, surgical, and verifiable.
- [Cloudflare security audit](.agents/skills/security-audit/SKILL.md) — defensive, source-first security guidance; use the full workflow only for an explicitly requested audit.
- [Test-driven development](.agents/skills/test-driven-development/SKILL.md) and [systematic debugging](.agents/skills/systematic-debugging/SKILL.md) — implementation and diagnosis workflows.
- [Frontend UI engineering](.agents/skills/frontend-ui-engineering/SKILL.md) and [API/interface design](.agents/skills/api-and-interface-design/SKILL.md) — the project's web UI and FastAPI boundaries.
