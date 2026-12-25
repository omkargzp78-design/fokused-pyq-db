# fokused-pyq-db

Automated cloud pipeline that builds **modular offline SQLite PYQ databases** with semantic repetition analytics and publishes them to GitHub Releases.

## Output Packs

Each release publishes 4 compressed SQLite packs plus `manifest.json`:

| Pack ID | Filename | Exam |
|---|---|---|
| `cbse_10` | `cbse_10.db.zip` | CBSE Class 10 (Board / Official SQP & MS) |
| `cbse_12` | `cbse_12.db.zip` | CBSE Class 12 (Board / Official SQP & MS) |
| `jee_main` | `jee_main.db.zip` | JEE Main |
| `neet_ug` | `neet_ug.db.zip` | NEET UG |

Inside each `.db.zip` archive:
- `<pack_id>.db` — SQLite database built from [`schema.sql`](./schema.sql) (`questions`, `marking_schemes`, `concept_analytics`).
- `images/<question_id>.webp` — Compressed diagram assets referenced by `questions.image_url`.

Release download URL pattern:
```text
https://github.com/omkargzp78-design/fokused-pyq-db/releases/download/v1.4.0/<filename>
```

## How It Works

1. **Ingests open datasets**:
   - `HostServer001/jee_mains_pyqs_data_base` (GitHub)
   - `Samkarya/online-exam-questions` (GitHub)
   - `Reja1/jee-neet-benchmark` (Hugging Face, visual question images compressed to `.webp`)
2. **Scrapes official PDFs**: CBSE Academic Class X/XII SQP & Marking Schemes (`cbseacademic.nic.in`) and NTA archives (`nta.ac.in`, `jeemain.nta.nic.in`, `neet.nta.nic.in`).
3. **Extracts text, LaTeX & diagrams**: Uses PyMuPDF (`fitz`) + Pillow to preserve `$...$` math expressions, split questions/options/marking steps, and compress diagrams to `.webp`.
4. **Clusters repeated concepts**: Embeds questions within each `(exam, subject, chapter)` group using `sentence-transformers` (`BAAI/bge-small-en-v1.5`) on CPU and groups pairs with **cosine similarity > 0.82** via Union-Find to compute `repeat_count`, `years_asked`, and `repetition_probability`.
5. **Packages & publishes**: Writes `cbse_10.db.zip`, `cbse_12.db.zip`, `jee_main.db.zip`, `neet_ug.db.zip`, and `manifest.json` (with exact byte sizes and SHA-256 checksums) to GitHub Releases.

## Publish via GitHub Desktop

> Do **not** run `builder.py` locally — all dataset downloads, PDF parsing, and ML clustering run on GitHub Actions.

1. Open **GitHub Desktop**.
2. Click **File → Add local repository…** and select this `fokused-pyq-db` folder.
   - If GitHub Desktop asks to create a repository here, click **Create a repository**, keep the name `fokused-pyq-db`, and click **Create Repository**.
3. Verify the initial commit includes:
   - `schema.sql`
   - `builder.py`
   - `requirements.txt`
   - `.gitignore`
   - `README.md`
   - `.github/workflows/build_and_release.yml`
4. Click **Publish repository** and publish it under `omkargzp78-design/fokused-pyq-db`.

## Run the Cloud Build (GitHub Actions)

1. Open `https://github.com/omkargzp78-design/fokused-pyq-db` in your browser.
2. Go to the **Actions** tab (if prompted, enable workflows).
3. Select **Build and Release PYQ Databases** in the left sidebar.
4. Click **Run workflow**, keep `release_tag` as `v1.4.0`, and click the green **Run workflow** button.
5. Once complete, open the **Releases** tab to confirm `v1.4.0` contains:
   - `cbse_10.db.zip`
   - `cbse_12.db.zip`
   - `jee_main.db.zip`
   - `neet_ug.db.zip`
   - `manifest.json`

Re-running the workflow safely updates the existing release assets (`gh release upload --clobber`).
