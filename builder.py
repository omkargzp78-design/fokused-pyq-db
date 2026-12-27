#!/usr/bin/env python3
"""
Fokused Offline SQLite PYQ Database Builder (v3.0.0 Clean-Room Public Release)
------------------------------------------------------------------------------
Ruthless "Drop, Don't Patch" ingestion of ONLY natively clean, permissive
open-licensed Indian exam datasets:

  1. PhysicsWallahAI/JEE-Main-2025-Math (Apache-2.0) -> jee_main (Mathematics)
  2. Reja1/jee-neet-benchmark (MIT) -> jee_main / neet_ug (with paired images)

All brittle PDF/DOCX scrapers and messy community datasets have been deleted.
All 4 packs (cbse_10, cbse_12, jee_main, neet_ug) are initialized with complete,
current official NCERT/NTA canonical chapter lists (no Miscellaneous dumping
ground). Missing chapter coverage is filled by clean_generator.py (schema-locked
2-pass verified Gemini generator).

Clustering & Repeat Counts:
  - Model: BAAI/bge-small-en-v1.5 (fast CPU inference)
  - Scope: Per (subject, chapter)
  - Near-exact duplicates ONLY: cosine >= 0.92 increments repeat_count.
  - All source_type='practice' questions always keep repeat_count = 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from syllabus import (
    ALL_PACKS,
    CANONICAL_SYLLABUS,
    PACK_META,
    check_fields_purity,
    is_barcode_image_array,
    is_numerical_type,
    is_valid_mcq_answer,
    is_valid_numeric_answer,
)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

REPO_OWNER = "omkargzp78-design"
REPO_NAME = "fokused-pyq-db"
VERSION = os.environ.get("RELEASE_VERSION", "v3.0.0").strip() or "v3.0.0"
RELEASE_BASE_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/download/{VERSION}"

SCHEMA_VERSION = 2  # 100% backwards-compatible with Fokused app
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
NEAR_DUP_THRESHOLD = 0.92
EMBED_BATCH_SIZE = 128
SIM_CHUNK_SIZE = 512

WEBP_QUALITY = 80
MAX_IMAGE_DIM = 1280
MIN_IMAGE_DIM = 80

ROOT_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = ROOT_DIR / "schema.sql"
WORK_DIR = ROOT_DIR / "_tmp"
MEDIA_DIR = WORK_DIR / "media"
BUILD_DIR = WORK_DIR / "build"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("fokused-builder")


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class QuestionRecord:
    id: str
    exam: str
    subject: str
    chapter: str
    question_text: str
    image_url: str = ""
    options_json: str = ""
    correct_answer: str = ""
    correct_option: str = ""
    explanation: str = ""
    answer_key: str = ""
    year: int | None = None
    marks: int = 4
    qtype: str = "MCQ"
    concept_name: str = ""
    concept_cluster_id: str = ""
    repeat_count: int = 1
    years_asked: str = "[]"
    source_type: str = "pyq"
    difficulty: str = ""
    image_sha256: str = ""


@dataclass
class ConceptAnalytics:
    concept_cluster_id: str
    subject: str
    chapter: str
    concept_name: str
    total_repeats: int
    years_list: str
    repetition_probability: float


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def slugify(text: str, max_len: int = 32) -> str:
    value = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return (value[:max_len].strip("_")) or "item"


def stable_id(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]
    return f"{slugify(prefix, 16)}_{digest}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_ws(text: str) -> str:
    return re.sub(r"[ \t\f\v]+", " ", str(text or "").replace("\r\n", "\n").replace("\r", "\n")).strip()


def save_clean_webp(img: Image.Image, dest_path: Path) -> tuple[bool, str, str]:
    """
    Validate and save a PIL Image as compressed WebP.
    Returns (ok, sha256_hex, reason_if_rejected).
    """
    try:
        if img.width < MIN_IMAGE_DIM or img.height < MIN_IMAGE_DIM:
            return False, "", "tiny_image"
        gray = img.convert("L")
        if max(gray.size) > 640:
            gray.thumbnail((640, 640))
        if is_barcode_image_array(np.asarray(gray)):
            return False, "", "barcode_image"

        work_img = img.convert("RGB") if img.mode not in ("RGB", "RGBA") else img.copy()
        if max(work_img.size) > MAX_IMAGE_DIM:
            work_img.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM), Image.Resampling.LANCZOS)

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        work_img.save(dest_path, format="WEBP", quality=WEBP_QUALITY, method=4)
        digest = sha256_file(dest_path)
        return True, digest, ""
    except Exception as exc:
        log.debug("Image save failed (%s): %s", dest_path, exc)
        return False, "", "image_encode_error"


def hf_token() -> str | None:
    tok = os.getenv("HF_TOKEN", "").strip()
    return tok or None


# ---------------------------------------------------------------------------
# Strict "Drop, Never Patch" Filter
# ---------------------------------------------------------------------------

def evaluate_pyq_drop_reason(rec: QuestionRecord, used_img_hashes: set[str]) -> str | None:
    """
    Return a drop reason code if the imported PYQ violates ANY v3.0.0 purity rule,
    or None if it is completely clean.
    """
    if not rec.question_text or len(rec.question_text.strip()) < 8:
        return "empty_question"

    # Collect all text fields to scan cleanly
    fields = [rec.question_text, rec.explanation, rec.correct_answer, rec.correct_option]
    if rec.options_json:
        try:
            opt_map = json.loads(rec.options_json)
            if isinstance(opt_map, dict):
                fields.extend(str(v) for v in opt_map.values())
        except Exception:
            return "invalid_options_json"

    violations = check_fields_purity(
        fields,
        check_unpaired_figure=not bool(rec.image_url),
    )
    if violations:
        return violations[0]

    # Strict answer validation
    if is_numerical_type(rec.qtype):
        if not is_valid_numeric_answer(rec.correct_answer):
            return "invalid_numeric_answer"
    else:
        ans = (rec.correct_answer or "").strip().upper()
        if not is_valid_mcq_answer(ans):
            return "invalid_mcq_answer"
        # Ensure paired options exist if not an image-only benchmark row
        if not rec.image_url:
            if not rec.options_json:
                return "missing_mcq_options"
            try:
                opt_map = json.loads(rec.options_json)
            except Exception:
                return "invalid_options_json"
            if not isinstance(opt_map, dict) or not {"A", "B", "C", "D"}.issubset(opt_map.keys()):
                return "incomplete_mcq_options"

    # Strict year check for real PYQs
    if rec.source_type == "pyq":
        if rec.year is None or not (2000 <= rec.year <= 2030):
            return "invalid_year"

    # Strict duplicate image protection
    if rec.image_url:
        if not rec.image_sha256:
            return "missing_image_hash"
        if rec.image_sha256 in used_img_hashes:
            return "duplicate_image"

    return None


# ---------------------------------------------------------------------------
# Clean Permissive Source 1: PhysicsWallahAI/JEE-Main-2025-Math (Apache-2.0)
# ---------------------------------------------------------------------------

def load_pw_jee_main_2025_math() -> tuple[list[QuestionRecord], Counter[str]]:
    drops: Counter[str] = Counter()
    records: list[QuestionRecord] = []

    try:
        from datasets import load_dataset
    except Exception as exc:
        log.warning("datasets library unavailable: %s", exc)
        return records, drops

    token = hf_token()
    log.info("Loading PhysicsWallahAI/JEE-Main-2025-Math (Apache-2.0) ...")

    for subset in ("jan", "apr"):
        try:
            ds = load_dataset(
                "PhysicsWallahAI/JEE-Main-2025-Math",
                subset,
                split="test",
                token=token,
            )
        except Exception as exc:
            log.warning("Could not load PhysicsWallahAI/JEE-Main-2025-Math (%s): %s", subset, exc)
            continue

        for idx, row in enumerate(ds):
            q_raw = clean_ws(row.get("question") or "")
            q_type_code = row.get("question_type")
            raw_opts = row.get("options") or []
            raw_correct_idxs = row.get("correct_options") or []
            raw_ans = clean_ws(row.get("answer") or "")
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}

            if q_type_code == 0:
                # Numerical Answer Type (NAT)
                if not is_valid_numeric_answer(raw_ans):
                    drops["pw_invalid_numeric_answer"] += 1
                    continue
                qtype = "NUMERICAL"
                correct_answer = raw_ans.replace(",", "")
                correct_option = ""
                options_json = ""
            elif q_type_code == 1:
                # Multiple Choice Question (MCQ) — drop if not exactly 4 options or 1 answer
                if not isinstance(raw_opts, list) or len(raw_opts) != 4:
                    drops["pw_incomplete_options"] += 1
                    continue
                if not isinstance(raw_correct_idxs, list) or len(raw_correct_idxs) != 1:
                    drops["pw_ambiguous_correct_option"] += 1
                    continue
                ans_idx = raw_correct_idxs[0]
                if not isinstance(ans_idx, int) or not (0 <= ans_idx <= 3):
                    drops["pw_invalid_option_index"] += 1
                    continue
                labels = ("A", "B", "C", "D")
                opt_dict = {labels[i]: clean_ws(raw_opts[i]) for i in range(4)}
                if any(not v for v in opt_dict.values()):
                    drops["pw_blank_option"] += 1
                    continue
                correct_answer = labels[ans_idx]
                correct_option = correct_answer
                options_json = json.dumps(opt_dict, ensure_ascii=False)
                qtype = "MCQ"
            else:
                drops["pw_unknown_type"] += 1
                continue

            paper_tag = str(meta.get("paper") or meta.get("shift") or subset)
            qid = stable_id("pw25_math", subset, paper_tag, idx, q_raw[:100])
            records.append(
                QuestionRecord(
                    id=qid,
                    exam="jee_main",
                    subject="Mathematics",
                    chapter="",  # Assigned strictly via canonical syllabus mapper
                    question_text=q_raw,
                    image_url="",
                    options_json=options_json,
                    correct_answer=correct_answer,
                    correct_option=correct_option,
                    explanation="",
                    answer_key=correct_answer,
                    year=2025,
                    marks=4,
                    qtype=qtype,
                    concept_name=f"JEE Main 2025 ({subset.upper()})",
                    source_type="pyq",
                )
            )

    log.info(
        "Source [PhysicsWallahAI/JEE-Main-2025-Math] -> %d candidate rows (%d dropped pre-filter)",
        len(records),
        sum(drops.values()),
    )
    return records, drops


# ---------------------------------------------------------------------------
# Clean Permissive Source 2: Reja1/jee-neet-benchmark (MIT, paired images)
# ---------------------------------------------------------------------------

def _normalize_reja1_subject(raw: str, exam: str) -> str | None:
    s = clean_ws(raw).lower()
    if "phy" in s:
        return "Physics"
    if "chem" in s:
        return "Chemistry"
    if "math" in s and exam == "jee_main":
        return "Mathematics"
    if any(k in s for k in ("bio", "bot", "zoo")) and exam == "neet_ug":
        return "Biology"
    return None


def load_reja1_benchmark(target_pack: str) -> tuple[list[QuestionRecord], Counter[str]]:
    drops: Counter[str] = Counter()
    records: list[QuestionRecord] = []

    if target_pack not in ("jee_main", "neet_ug"):
        return records, drops

    try:
        from datasets import load_dataset
    except Exception as exc:
        log.warning("datasets library unavailable: %s", exc)
        return records, drops

    log.info("Loading Reja1/jee-neet-benchmark (MIT) for %s ...", target_pack)
    try:
        ds_dict = load_dataset("Reja1/jee-neet-benchmark", token=hf_token())
    except Exception as exc:
        log.warning("Failed loading Reja1/jee-neet-benchmark: %s", exc)
        return records, drops

    seen_img_hashes: set[str] = set()

    for split_name, ds in ds_dict.items():
        for row in ds:
            exam_name = str(row.get("exam_name") or "").upper()
            if target_pack == "neet_ug":
                if "NEET" not in exam_name:
                    continue
            else:
                if "JEE" not in exam_name:
                    continue

            subject = _normalize_reja1_subject(str(row.get("subject") or ""), target_pack)
            if not subject:
                drops["reja1_invalid_subject"] += 1
                continue

            raw_year = row.get("exam_year")
            try:
                year = int(raw_year)
            except (TypeError, ValueError):
                drops["reja1_invalid_year"] += 1
                continue
            if not (2000 <= year <= 2030):
                drops["reja1_invalid_year"] += 1
                continue

            raw_qtype = str(row.get("question_type") or "").upper()
            raw_ans = row.get("correct_answer")
            ans_list: list[str] = []
            if isinstance(raw_ans, str):
                try:
                    parsed = json.loads(raw_ans)
                    ans_list = [str(x).strip() for x in parsed] if isinstance(parsed, list) else [str(parsed).strip()]
                except json.JSONDecodeError:
                    ans_list = [raw_ans.strip()]
            elif isinstance(raw_ans, list):
                ans_list = [str(x).strip() for x in raw_ans]
            else:
                drops["reja1_missing_answer"] += 1
                continue

            if len(ans_list) != 1 or not ans_list[0]:
                # Strictly drop multi-correct / blank answers ("drop, never patch")
                drops["reja1_non_single_answer"] += 1
                continue

            ans_val = ans_list[0]
            if is_numerical_type(raw_qtype):
                if not is_valid_numeric_answer(ans_val):
                    drops["reja1_invalid_numeric_answer"] += 1
                    continue
                qtype = "NUMERICAL"
                correct_answer = ans_val.replace(",", "")
                correct_option = ""
            else:
                ans_up = ans_val.upper()
                if not is_valid_mcq_answer(ans_up):
                    drops["reja1_invalid_mcq_answer"] += 1
                    continue
                qtype = "ADV_MCQ" if "ADVANCED" in exam_name else "MCQ"
                correct_answer = ans_up
                correct_option = ans_up

            img_obj = row.get("image")
            if not isinstance(img_obj, Image.Image):
                drops["reja1_missing_image"] += 1
                continue

            raw_qid = str(row.get("question_id") or "")
            paper_id = str(row.get("paper_id") or split_name)
            qid = stable_id("reja1", target_pack, raw_qid or paper_id, year, subject)
            out_path = MEDIA_DIR / target_pack / f"{qid}.webp"

            ok, img_sha, img_err = save_clean_webp(img_obj, out_path)
            if not ok:
                drops[f"reja1_{img_err}"] += 1
                continue
            if img_sha in seen_img_hashes:
                out_path.unlink(missing_ok=True)
                drops["reja1_duplicate_image"] += 1
                continue
            seen_img_hashes.add(img_sha)

            exam_label = exam_name.replace("_", " ").title()
            qtext = (
                f"{exam_label} ({year}) — {subject} "
                f"(Paper {paper_id}, Q.{raw_qid}, {qtype.replace('_', ' ')}). "
                f"Solve the problem shown in the attached question card."
            )

            records.append(
                QuestionRecord(
                    id=qid,
                    exam=target_pack,
                    subject=subject,
                    chapter="",  # Assigned strictly to canonical chapter below
                    question_text=clean_ws(qtext),
                    image_url=f"images/{qid}.webp",
                    options_json="",
                    correct_answer=correct_answer,
                    correct_option=correct_option,
                    explanation="",
                    answer_key=correct_answer,
                    year=year,
                    marks=4,
                    qtype=qtype,
                    concept_name=f"{exam_label} Visual PYQ",
                    source_type="pyq",
                    image_sha256=img_sha,
                )
            )

    log.info(
        "Source [Reja1/jee-neet-benchmark -> %s] -> %d candidate rows (%d dropped pre-filter)",
        target_pack,
        len(records),
        sum(drops.values()),
    )
    return records, drops


# ---------------------------------------------------------------------------
# Canonical Chapter Mapping & Near-Exact Duplicate Repeat Counting
# ---------------------------------------------------------------------------

def assign_chapters_and_cluster(
    pack: str,
    records: list[QuestionRecord],
) -> list[ConceptAnalytics]:
    """
    1. Map every PYQ row strictly into a canonical NCERT/NTA chapter inside
       CANONICAL_SYLLABUS[pack][subject] using BAAI/bge-small-en-v1.5.
       Zero 'Miscellaneous' or 'General' dumping ground.
    2. Increment repeat_count ONLY for near-exact duplicates (cosine >= 0.92
       within the same (subject, chapter)).
    """
    if not records:
        return []

    from sentence_transformers import SentenceTransformer

    log.info("Loading %s on CPU for chapter mapping & near-exact dedup clustering ...", EMBEDDING_MODEL)
    model = SentenceTransformer(EMBEDDING_MODEL, device="cpu")

    syllabus_for_pack = CANONICAL_SYLLABUS[pack]
    chapter_embed_cache: dict[str, tuple[list[str], np.ndarray]] = {}

    def get_chapter_embeddings(subject: str) -> tuple[list[str], np.ndarray]:
        if subject not in chapter_embed_cache:
            chap_map = syllabus_for_pack[subject]
            names = list(chap_map.keys())
            prompts = [f"{name}: {chap_map[name]}" for name in names]
            embs = model.encode(
                prompts,
                batch_size=64,
                normalize_embeddings=True,
                show_progress_bar=False,
                convert_to_numpy=True,
            ).astype(np.float32, copy=False)
            chapter_embed_cache[subject] = (names, embs)
        return chapter_embed_cache[subject]

    # Step 1: Canonical chapter assignment per subject
    by_subject: dict[str, list[QuestionRecord]] = defaultdict(list)
    for rec in records:
        if rec.subject in syllabus_for_pack:
            by_subject[rec.subject].append(rec)

    for subject, subj_recs in by_subject.items():
        names, chap_embs = get_chapter_embeddings(subject)
        unassigned = [r for r in subj_recs if r.chapter not in syllabus_for_pack[subject]]
        if not unassigned:
            continue
        texts = [f"{subject}: {r.question_text[:512]}" for r in unassigned]
        q_embs = model.encode(
            texts,
            batch_size=EMBED_BATCH_SIZE,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        ).astype(np.float32, copy=False)
        sims = q_embs @ chap_embs.T
        best_idxs = np.argmax(sims, axis=1)
        for rec, bi in zip(unassigned, best_idxs.tolist()):
            rec.chapter = names[bi]

    # Step 2: Near-exact duplicate clustering ONLY (cosine >= 0.92) within (subject, chapter)
    all_years = sorted({r.year for r in records if r.year})
    year_span = max(len(all_years), 1)
    analytics: list[ConceptAnalytics] = []

    groups: dict[tuple[str, str], list[QuestionRecord]] = defaultdict(list)
    for rec in records:
        if rec.source_type == "pyq":
            groups[(rec.subject, rec.chapter)].append(rec)

    for (subject, chapter), members in sorted(groups.items()):
        n = len(members)
        # Visual-only Reja1 descriptions share templated text; never falsely merge distinct cards
        text_idx = [i for i, m in enumerate(members) if not m.image_url]
        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        if len(text_idx) >= 2:
            t_list = [members[i].question_text[:512] for i in text_idx]
            embs = model.encode(
                t_list,
                batch_size=EMBED_BATCH_SIZE,
                normalize_embeddings=True,
                show_progress_bar=False,
                convert_to_numpy=True,
            ).astype(np.float32, copy=False)

            nt = len(text_idx)
            for start in range(0, nt, SIM_CHUNK_SIZE):
                end = min(start + SIM_CHUNK_SIZE, nt)
                sim_block = embs[start:end] @ embs[start:nt].T
                rows, cols = np.where(sim_block >= NEAR_DUP_THRESHOLD)
                for r_off, c_off in zip(rows.tolist(), cols.tolist()):
                    li = start + r_off
                    lj = start + c_off
                    if lj > li:
                        union(text_idx[li], text_idx[lj])

        clusters: dict[int, list[QuestionRecord]] = defaultdict(list)
        for i, m in enumerate(members):
            clusters[find(i)].append(m)

        for cluster_members in clusters.values():
            seed = sorted(m.id for m in cluster_members)[0]
            cid = stable_id(f"{pack}_c", subject, chapter, seed)
            years = sorted({m.year for m in cluster_members if m.year})
            years_json = json.dumps(years)
            rep_count = len(cluster_members)
            prob = round(min(1.0, len(years) / year_span), 4) if years else 0.0
            cname = chapter

            for m in cluster_members:
                m.concept_cluster_id = cid
                m.concept_name = m.concept_name or cname
                m.repeat_count = rep_count
                m.years_asked = years_json

            analytics.append(
                ConceptAnalytics(
                    concept_cluster_id=cid,
                    subject=subject,
                    chapter=chapter,
                    concept_name=cname,
                    total_repeats=rep_count,
                    years_list=years_json,
                    repetition_probability=prob,
                )
            )

    return analytics


# ---------------------------------------------------------------------------
# SQLite Build & Packaging (100% Fokused schema_version: 2 Compatible)
# ---------------------------------------------------------------------------

def build_pack_zip(
    pack: str,
    records: list[QuestionRecord],
    analytics: list[ConceptAnalytics],
) -> dict[str, Any]:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    db_path = BUILD_DIR / f"{pack}.db"
    if db_path.exists():
        db_path.unlink()

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)

        if records:
            conn.executemany(
                """
                INSERT OR REPLACE INTO questions (
                    id, exam, subject, chapter, question_text, image_url,
                    options_json, correct_answer, correct_option, explanation, answer_key,
                    year, marks, type, question_type,
                    concept_name, concept_cluster_id, repeat_count, years_asked,
                    source_type, difficulty
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r.id,
                        r.exam,
                        r.subject,
                        r.chapter,
                        r.question_text,
                        r.image_url,
                        r.options_json,
                        r.correct_answer,
                        r.correct_option,
                        r.explanation,
                        r.answer_key,
                        r.year,
                        r.marks,
                        r.qtype,
                        r.qtype,
                        r.concept_name,
                        r.concept_cluster_id,
                        1 if r.source_type == "practice" else r.repeat_count,
                        "[]" if r.source_type == "practice" else r.years_asked,
                        r.source_type,
                        r.difficulty,
                    )
                    for r in records
                ],
            )

        if analytics:
            conn.executemany(
                """
                INSERT OR REPLACE INTO concept_analytics (
                    concept_cluster_id, subject, chapter, concept_name,
                    total_repeats, years_list, repetition_probability
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        a.concept_cluster_id,
                        a.subject,
                        a.chapter,
                        a.concept_name,
                        a.total_repeats,
                        a.years_list,
                        a.repetition_probability,
                    )
                    for a in analytics
                ],
            )

        conn.commit()
        conn.execute("ANALYZE;")
        conn.execute("VACUUM;")
    finally:
        conn.close()

    filename = PACK_META[pack]["filename"]
    zip_path = ROOT_DIR / filename
    if zip_path.exists():
        zip_path.unlink()

    image_count = 0
    referenced_images = sorted({r.image_url for r in records if r.image_url})

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(db_path, arcname=f"{pack}.db")
        for img_rel in referenced_images:
            local_img = MEDIA_DIR / pack / Path(img_rel).name
            if local_img.exists():
                zf.write(local_img, arcname=img_rel)
                image_count += 1

    size_bytes = zip_path.stat().st_size
    checksum = sha256_file(zip_path)
    pyq_count = sum(1 for r in records if r.source_type == "pyq")
    practice_count = sum(1 for r in records if r.source_type == "practice")

    log.info(
        "Packaged %s: %d total (%d pyq, %d practice), %d clusters, %d WebP images -> %.2f MB",
        filename,
        len(records),
        pyq_count,
        practice_count,
        len(analytics),
        image_count,
        size_bytes / (1024 * 1024),
    )

    return {
        "id": pack,
        "name": PACK_META[pack]["name"],
        "filename": filename,
        "download_url": f"{RELEASE_BASE_URL}/{filename}",
        "size_bytes": size_bytes,
        "sha256": checksum,
        "schema_version": SCHEMA_VERSION,
        "question_count": len(records),
        "pyq_count": pyq_count,
        "practice_count": practice_count,
        "marking_scheme_count": 0,
        "concept_cluster_count": len(analytics),
        "image_count": image_count,
    }


def write_pack_meta(meta: dict[str, Any]) -> Path:
    meta_path = ROOT_DIR / f"{meta['id']}.meta.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log.info("Wrote %s", meta_path.name)
    return meta_path


def write_manifest(packs: list[dict[str, Any]]) -> Path:
    manifest = {
        "version": VERSION,
        "last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repository": f"https://github.com/{REPO_OWNER}/{REPO_NAME}",
        "embedding_model": EMBEDDING_MODEL,
        "similarity_threshold": NEAR_DUP_THRESHOLD,
        "packs": packs,
    }
    manifest_path = ROOT_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log.info("Wrote %s", manifest_path.name)
    return manifest_path


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def build_single_pack(pack: str) -> dict[str, Any]:
    log.info("--- Building clean-room pack: %s (%s) ---", pack, VERSION)
    raw_records: list[QuestionRecord] = []
    pre_drops: Counter[str] = Counter()

    if pack == "jee_main":
        pw_recs, pw_drops = load_pw_jee_main_2025_math()
        raw_records.extend(pw_recs)
        pre_drops.update(pw_drops)

        rj_recs, rj_drops = load_reja1_benchmark("jee_main")
        raw_records.extend(rj_recs)
        pre_drops.update(rj_drops)
    elif pack == "neet_ug":
        rj_recs, rj_drops = load_reja1_benchmark("neet_ug")
        raw_records.extend(rj_recs)
        pre_drops.update(rj_drops)
    else:
        # cbse_10 & cbse_12: 0 PDF scraping — 100% clean-room generated via clean_generator.py
        log.info("%s: initializing empty schema-compliant DB with canonical NCERT syllabus (no PDF scraping).", pack)

    # Ruthless "Drop, Never Patch" purity filter
    clean_records: list[QuestionRecord] = []
    filter_drops: Counter[str] = Counter()
    used_img_hashes: set[str] = set()
    seen_ids: set[str] = set()

    for rec in raw_records:
        if rec.id in seen_ids:
            filter_drops["duplicate_id"] += 1
            continue
        reason = evaluate_pyq_drop_reason(rec, used_img_hashes)
        if reason is not None:
            filter_drops[reason] += 1
            if rec.image_url:
                (MEDIA_DIR / pack / Path(rec.image_url).name).unlink(missing_ok=True)
            continue
        seen_ids.add(rec.id)
        if rec.image_sha256:
            used_img_hashes.add(rec.image_sha256)
        clean_records.append(rec)

    if pre_drops or filter_drops:
        log.info("Drop summary (%s): pre=%s | purity=%s", pack, dict(pre_drops), dict(filter_drops))

    analytics = assign_chapters_and_cluster(pack, clean_records)
    meta = build_pack_zip(pack, clean_records, analytics)
    write_pack_meta(meta)
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Fokused v3.0.0 Clean-Room PYQ Builder (schema v2)")
    parser.add_argument(
        "--pack",
        choices=["all", *ALL_PACKS],
        default="all",
        help="Build a single pack or all 4 packs.",
    )
    args = parser.parse_args()
    selected = list(ALL_PACKS) if args.pack == "all" else [args.pack]

    for d in (WORK_DIR, MEDIA_DIR, BUILD_DIR):
        d.mkdir(parents=True, exist_ok=True)

    metas = [build_single_pack(pack) for pack in selected]

    if args.pack == "all":
        write_manifest(metas)

    shutil.rmtree(BUILD_DIR, ignore_errors=True)
    log.info("=== Clean-room builder complete (%s) ===", ",".join(selected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
