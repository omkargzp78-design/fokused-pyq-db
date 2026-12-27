# fokused-pyq-db (`v3.0.0` Clean-Room Public Release)

Automated cloud pipeline that builds **modular, schema-locked, zero-tolerance QA-gated offline SQLite question packs** for Fokused and publishes them to GitHub Releases.

> **`schema_version: 2`** — 100% backwards-compatible with Fokused desktop & mobile apps.

## Clean-Room Architecture

All brittle PDF/DOCX scrapers and messy community datasets have been deleted. Every release builds 4 packs initialized with complete, current rationalized official **NCERT / NTA canonical chapter lists** (zero `Miscellaneous` / `General` chapters):

| Pack ID | Filename | Sources |
|---|---|---|
| `cbse_10` | `cbse_10.db.zip` | 100% clean-room 2-pass verified Gemini generator (`source_type='practice'`) |
| `cbse_12` | `cbse_12.db.zip` | 100% clean-room 2-pass verified Gemini generator (`source_type='practice'`) |
| `jee_main` | `jee_main.db.zip` | `PhysicsWallahAI/JEE-Main-2025-Math` (Apache-2.0) + `Reja1/jee-neet-benchmark` (MIT) + clean-room generator |
| `neet_ug` | `neet_ug.db.zip` | `Reja1/jee-neet-benchmark` (MIT) + clean-room generator |

## Honest Tagging

- **Real PYQs:** `source_type = 'pyq'`, real exam `year`, `repeat_count` incremented **only** for near-exact duplicates (`cosine >= 0.92` within the same `(subject, chapter)`).
- **Generated Practice:** `source_type = 'practice'`, `year = NULL`, `repeat_count = 1`, `question_type = 'MCQ_PRACTICE'` or `'CBSE_SUBJECTIVE_PRACTICE'`.

## Pipeline Stages

1. **`builder.py`** — Ruthless **"Drop, Never Patch"** ingestion of only permissive clean Hugging Face datasets (`HF_TOKEN` supported). Drops any row with invalid MCQ/numeric answer, Devanagari, `■`/`\ufffd`, PUA glyphs, raw unwrapped LaTeX outside `$ ... $`, leaked metadata (`.docx`, `Source:`, `P.T.O.`, `MS-`), unpaired figure refs, duplicate images, or 1D barcodes.
2. **`clean_generator.py`** — `google-genai` (`gemini-2.5-flash`) with strict Pydantic `response_schema` Structured Outputs + **2-pass blind verification**:
   - **Pass 1:** Generate batches of 10 per canonical chapter with strict `$ ... $` LaTeX.
   - **Pass 2 (Blind Verify):** MCQs are re-solved with ONLY `question_md` + options A–D (mismatches auto-dropped). CBSE subjective items are audited for accuracy and exact `sum(step_marks) == marks`.
   - Verified items are cached persistently in `data/clean_bank/{pack}.jsonl` via `actions/cache@v4` with exponential backoff and `--max-calls 150` safety cap per pack.
3. **`qa_gate.py`** — Zero-tolerance release blocker scanning all tables (`questions`, `options_json`, `explanation`, `marking_schemes`) and printing a full per-chapter count table to `$GITHUB_STEP_SUMMARY`.

## Repository Secrets Required

Add these in **Settings → Secrets and variables → Actions**:
- `GEMINI_API_KEY` — Google AI Studio / Gemini API key for `clean_generator.py`
- `HF_TOKEN` — Hugging Face token (recommended to avoid hub rate limits)

## Run in GitHub Actions

> Do **not** run `builder.py` or `clean_generator.py` locally — all ML mapping, generation, and QA run in the cloud.

1. Push/sync this repository via **GitHub Desktop**.
2. Open the **Actions** tab → **Build and Release PYQ Databases (v3.0.0 Clean-Room)**.
3. Click **Run workflow** with defaults:
   - `release_tag`: `v3.0.0`
   - `target_pack`: `all`
   - `chapter_floor`: `30` (raise to `100` / `200` on later runs; cached chapters are never regenerated)
   - `enable_generator`: `true`
4. Verify `v3.0.0` in **Releases** contains `cbse_10.db.zip`, `cbse_12.db.zip`, `jee_main.db.zip`, `neet_ug.db.zip`, and `manifest.json`.
