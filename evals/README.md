# Gold set + regression

**No scraping / no downloading.** Manual only. `evals/gold/reels/` is where you
**drop your own saved reels**. No real reels or fabricated expectations are
shipped; `case-01..10.yaml` are starter scaffolds — **hand-write** expectations.

## Layout

```
evals/gold/case-01.yaml ... case-10.yaml   # GoldCase
evals/gold/reels/<id>.mp4                  # your saved reel (matches reel_file)
src/reel2notes/evals.py                 # harness + metrics (load_gold_set, concept_hit_rate, ocr_code_similarity, run_eval, run_config_comparison)
```

## GoldCase

```yaml
id: case-01
reel_file: case-01.mp4
expected_key_concepts: ["KV cache", "CAP theorem"]   # hand-written
expected_code: ["loss.backward()"]                   # verbatim, hand-written
language: null        # auto-detect; or en/hi/ta; translate_to_english in config
notes: ""
curated: true
```

## Metrics

- **concept hit rate**: share of `expected_key_concepts` matched by produced concepts (`understanding.key_concepts` + `topic` + `resolution.canonical_title/primary/secondary`, normalized exact/contains). No expected → 1.0.
- **OCR code similarity**: best `difflib` ratio per `expected_code`, whitespace-insensitive, vs extracted (`ocr.json` `likely_code` blocks + `understanding.code_snippets`), averaged. No expected → 1.0; no extracted → 0.0.
- **average `grounding_score`**: mean of `verify.json`.
- **seconds per reel**: wall time of `run_all` per case; averages reported.

## Regression command (re-run after any prompt or model change)

```powershell
python -m reel2notes eval-gold [--gold-dir evals\gold] [--work-dir data\eval-work] [--output report.md]
```

Runs `run_all` per case in an isolated cache/vault; prints a table + averages;
prompt files are hashed (`prompt_versions` in note frontmatter) so you can tell
which prompt version produced what. Missing reels are reported, not invented.

## Config comparison runs

```powershell
python -m reel2notes eval-compare                         # all presets
python -m reel2notes eval-compare --set whisper-medium --set whisper-large
python -m reel2notes eval-compare --set vlm-3b --set vlm-4b
python -m reel2notes eval-compare --set writer-8b-local --set writer-8b-api-deep
python -m reel2notes eval-compare --set base=whisper.model_size=medium --set big=whisper.model_size=large-v3
python -m reel2notes eval-compare --set v3=ollama.understanding_model=qwen2.5vl:3b --set v4=ollama.understanding_model=qwen2.5vl:4b
python -m reel2notes eval-compare --set loc=write.deep_level_backend=local --set api=write.deep_level_backend=api
```

**Shipped presets:** `whisper-medium` vs `whisper-large`; `vlm-3b` vs `vlm-4b`;
`writer-8b-local` vs `writer-8b-api-deep`. Custom `--set name=key=value`
(repeatable); values parsed as YAML. Emits a comparison table. `writer-8b-api-deep`
requires `write.api_model` + `write.api_key_env`. API variants still keep one
local model at a time.
