#!/usr/bin/env python3
"""
Fokused Clean-Room Generator (v3.0.0)
-------------------------------------
Schema-locked, 2-pass blind-verified Gemini generator using `google-genai`
and strict Pydantic `response_schema` Structured Outputs.

Design Guarantees:
  - Honest tagging: source_type='practice', year=NULL, repeat_count=1.
  - Strict current rationalized NCERT/NTA canonical chapter lists.
  - Pass 1 (Generate): batches of 10 per chapter with strict $ ... $ LaTeX.
  - Pass 2 (Blind Verify):
      * MCQs: sends ONLY question_md + options A-D (no answer/explanation);
        auto-drops any item where Pass 2 disagrees with Pass 1.
      * CBSE Subjective: verifies correctness and exact sum(step_marks)==marks;
        auto-drops any item that fails verification.
  - Zero-tolerance purity check applied before caching or DB insertion.
  - Persistent crash-safe cache: data/clean_bank/{pack}.jsonl
  - Rate-limit safety: exponential backoff on 429/5xx + --max-calls cap per pack.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import random
import re
import sqlite3
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from syllabus import (
    ALL_PACKS,
    CANONICAL_SYLLABUS,
    PACK_META,
    check_fields_purity,
)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

REPO_OWNER = "omkargzp78-design"
REPO_NAME = "fokused-pyq-db"
VERSION = os.environ.get("RELEASE_VERSION", "v3.0.0").strip() or "v3.0.0"
RELEASE_BASE_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/download/{VERSION}"
SCHEMA_VERSION = 2

ROOT_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = ROOT_DIR / "schema.sql"
DEFAULT_CACHE_DIR = ROOT_DIR / "data" / "clean_bank"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("fokused-clean-gen")


# ---------------------------------------------------------------------------
# Strict Pydantic Schemas (Structured Outputs via response_schema)
# ---------------------------------------------------------------------------

class McqItem(BaseModel):
    question_md: str = Field(description="Clean English question text with all math/chemical formulas inside $ ... $ LaTeX.")
    option_a: str = Field(description="Option A text with math wrapped in $ ... $.")
    option_b: str = Field(description="Option B text with math wrapped in $ ... $.")
    option_c: str = Field(description="Option C text with math wrapped in $ ... $.")
    option_d: str = Field(description="Option D text with math wrapped in $ ... $.")
    correct_answer: Literal["A", "B", "C", "D"] = Field(description="Strictly one of A, B, C, or D.")
    explanation_md: str = Field(description="Concise step-by-step derivation with math wrapped in $ ... $.")
    difficulty: Literal["Easy", "Medium", "Hard"]
    marks: int = Field(description="Marks for this MCQ (4 for JEE/NEET, 1 for CBSE).")


class McqBatch(BaseModel):
    items: list[McqItem]


class MarkingStepSchema(BaseModel):
    step_text: str = Field(description="One CBSE marking-scheme step with math/formulas inside $ ... $.")
    step_marks: float = Field(description="Positive mark allocation for this step (e.g. 0.5, 1.0, 1.5, 2.0).")


class SubjectiveItem(BaseModel):
    question_md: str = Field(description="Clean English CBSE board-style question with math wrapped in $ ... $.")
    marks: Literal[2, 3, 5] = Field(description="Total question marks (strictly 2, 3, or 5).")
    marking_steps: list[MarkingStepSchema] = Field(description="Ordered marking steps whose step_marks sum strictly to marks.")


class SubjectiveBatch(BaseModel):
    items: list[SubjectiveItem]


class McqVerifyResult(BaseModel):
    index: int
    picked_answer: Literal["A", "B", "C", "D"]


class McqVerifyBatch(BaseModel):
    results: list[McqVerifyResult]


class SubjectiveVerifyResult(BaseModel):
    index: int
    is_correct: bool = Field(description="True only if the question is unambiguous and the marking steps are factually and mathematically sound.")
    marks_sum_valid: bool = Field(description="True only if step_marks add up cleanly to the question's total marks.")


class SubjectiveVerifyBatch(BaseModel):
    results: list[SubjectiveVerifyResult]


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_question_sig(text: str) -> str:
    return re.sub(r"\W+", "", (text or "").lower())[:220]


def stable_practice_id(pack: str, subject: str, chapter: str, qtext: str) -> str:
    digest = hashlib.sha256(f"{pack}|{subject}|{chapter}|{norm_question_sig(qtext)}".encode("utf-8")).hexdigest()[:16]
    return f"prac_{pack}_{digest}"


def is_clean_mcq(item: McqItem) -> bool:
    fields = [
        item.question_md,
        item.option_a,
        item.option_b,
        item.option_c,
        item.option_d,
        item.explanation_md,
    ]
    if len(item.question_md.strip()) < 15:
        return False
    if any(not x.strip() for x in (item.option_a, item.option_b, item.option_c, item.option_d)):
        return False
    # Reject identical duplicate options
    norm_opts = {norm_question_sig(x) for x in (item.option_a, item.option_b, item.option_c, item.option_d)}
    if len(norm_opts) < 4:
        return False
    return not check_fields_purity(fields, check_unpaired_figure=True)


def is_clean_subjective(item: SubjectiveItem) -> bool:
    if len(item.question_md.strip()) < 15:
        return False
    if not item.marking_steps:
        return False
    if any(s.step_marks <= 0 or not s.step_text.strip() for s in item.marking_steps):
        return False
    total = sum(float(s.step_marks) for s in item.marking_steps)
    if not math.isclose(total, float(item.marks), abs_tol=1e-4):
        return False
    fields = [item.question_md, *(s.step_text for s in item.marking_steps)]
    return not check_fields_purity(fields, check_unpaired_figure=True)


def is_cached_entry_clean(entry: dict[str, Any]) -> bool:
    kind = entry.get("kind")
    if kind == "mcq":
        try:
            item = McqItem(
                question_md=entry["question_md"],
                option_a=entry["options"]["A"],
                option_b=entry["options"]["B"],
                option_c=entry["options"]["C"],
                option_d=entry["options"]["D"],
                correct_answer=entry["correct_answer"],
                explanation_md=entry.get("explanation_md", ""),
                difficulty=entry.get("difficulty", "Medium"),
                marks=int(entry.get("marks", 4)),
            )
            return is_clean_mcq(item)
        except Exception:
            return False
    if kind == "subjective":
        try:
            steps = [MarkingStepSchema(**s) for s in entry["marking_steps"]]
            item = SubjectiveItem(
                question_md=entry["question_md"],
                marks=entry["marks"],
                marking_steps=steps,
            )
            return is_clean_subjective(item)
        except Exception:
            return False
    return False


# ---------------------------------------------------------------------------
# Cache I/O (data/clean_bank/{pack}.jsonl)
# ---------------------------------------------------------------------------

def load_cache(cache_file: Path) -> list[dict[str, Any]]:
    if not cache_file.exists():
        return []
    entries: list[dict[str, Any]] = []
    seen_sigs: set[str] = set()
    dropped = 0
    for line in cache_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            dropped += 1
            continue
        sig = f"{obj.get('subject')}|{obj.get('chapter')}|{norm_question_sig(obj.get('question_md', ''))}"
        if sig in seen_sigs:
            continue
        if not is_cached_entry_clean(obj):
            dropped += 1
            continue
        seen_sigs.add(sig)
        entries.append(obj)
    log.info("Loaded %d verified cached items from %s (%d stale/invalid skipped)", len(entries), cache_file, dropped)
    return entries


def append_cache(cache_file: Path, new_entries: list[dict[str, Any]]) -> None:
    if not new_entries:
        return
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    with cache_file.open("a", encoding="utf-8") as f:
        for obj in new_entries:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Gemini Structured-Output Caller with Rate-Limit Safety
# ---------------------------------------------------------------------------

class BudgetExceeded(RuntimeError):
    pass


class GeminiRunner:
    def __init__(self, api_key: str, model: str, max_calls: int) -> None:
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.max_calls = max_calls
        self.calls_used = 0

    def call_structured(self, prompt: str, schema_cls: type[BaseModel], temperature: float = 0.4) -> Any | None:
        from google.genai import types

        if self.calls_used >= self.max_calls:
            raise BudgetExceeded(f"Reached --max-calls safety cap ({self.max_calls})")

        for attempt in range(5):
            self.calls_used += 1
            try:
                response = self.client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema_cls,
                        temperature=temperature,
                    ),
                )
                parsed = response.parsed
                if parsed is None and response.text:
                    parsed = schema_cls.model_validate_json(response.text)
                return parsed
            except Exception as exc:
                msg = str(exc).lower()
                transient = any(tok in msg for tok in ("429", "resource_exhausted", "quota", "503", "500", "timeout", "unavailable"))
                if transient and attempt < 4:
                    delay = min(60.0, (2.0 ** attempt) * 3.0 + random.uniform(0.5, 2.5))
                    log.warning("Transient Gemini error (attempt %d/5): %s — backing off %.1fs", attempt + 1, exc, delay)
                    time.sleep(delay)
                    if self.calls_used >= self.max_calls:
                        raise BudgetExceeded(f"Reached --max-calls safety cap ({self.max_calls})")
                    continue
                log.warning("Gemini call failed (no retry left): %s", exc)
                return None
        return None


# ---------------------------------------------------------------------------
# 2-Pass Blind Verification Generation
# ---------------------------------------------------------------------------

def _exam_display_name(pack: str) -> str:
    return {
        "cbse_10": "CBSE Class 10 Board Exam",
        "cbse_12": "CBSE Class 12 Board Exam",
        "jee_main": "NTA JEE Main",
        "neet_ug": "NTA NEET UG",
    }[pack]


def generate_and_verify_mcqs(
    runner: GeminiRunner,
    pack: str,
    subject: str,
    chapter: str,
    count: int,
) -> list[dict[str, Any]]:
    exam_name = _exam_display_name(pack)
    marks = 4 if pack in ("jee_main", "neet_ug") else 1

    gen_prompt = f"""You are a senior Indian exam paper setter for **{exam_name}**.
Generate exactly {count} **original, non-copied, conceptually accurate** single-correct MCQs for:
- Subject: {subject}
- Chapter: {chapter}

STRICT RULES:
1. Follow ONLY the current rationalized NCERT / NTA syllabus. Do NOT include any deleted NCERT topics.
2. Clean English ONLY (no Devanagari, no weird symbols, no '■', no PUA glyphs).
3. Wrap ALL mathematical expressions, symbols, equations, units with exponents, and chemical formulas cleanly inside `$ ... $` LaTeX (never leave raw `\\frac`, `\\sqrt`, `\\int` outside `$ ... $`).
4. Do NOT refer to any external or missing figure, diagram, graph, or image (every question must be 100% self-contained in text/LaTeX).
5. Each MCQ must have 4 distinct, plausible options and exactly ONE unambiguous `correct_answer` (`"A"`, `"B"`, `"C"`, or `"D"`).
6. Set `marks` to {marks}. Mix Easy, Medium, and Hard difficulties realistically.
7. Never mention filenames, `.docx`, `Source:`, `P.T.O.`, or `MS-`.
"""
    batch: McqBatch | None = runner.call_structured(gen_prompt, McqBatch, temperature=0.55)
    if not batch or not batch.items:
        return []

    candidates = [item for item in batch.items if is_clean_mcq(item)]
    if not candidates:
        return []

    # Pass 2: BLIND verification — send ONLY question_md + options A-D (no Pass 1 answer or explanation!)
    verify_lines: list[str] = []
    for idx, item in enumerate(candidates):
        verify_lines.append(
            f"[{idx}] {item.question_md}\n"
            f"A) {item.option_a}\n"
            f"B) {item.option_b}\n"
            f"C) {item.option_c}\n"
            f"D) {item.option_d}"
        )
    verify_prompt = (
        f"You are an independent expert grader for **{exam_name}** ({subject} — {chapter}).\n"
        f"Solve each question independently from first principles and pick the single best option (`A`, `B`, `C`, or `D`).\n"
        f"Return one result per question index.\n\n" + "\n\n".join(verify_lines)
    )
    verdict: McqVerifyBatch | None = runner.call_structured(verify_prompt, McqVerifyBatch, temperature=0.0)
    if not verdict or not verdict.results:
        log.warning("Pass 2 blind verification returned empty for %s / %s — dropping batch.", subject, chapter)
        return []

    picked_by_idx = {r.index: r.picked_answer for r in verdict.results}
    verified: list[dict[str, Any]] = []
    for idx, item in enumerate(candidates):
        if picked_by_idx.get(idx) != item.correct_answer:
            continue
        verified.append(
            {
                "kind": "mcq",
                "pack": pack,
                "subject": subject,
                "chapter": chapter,
                "question_md": item.question_md.strip(),
                "options": {
                    "A": item.option_a.strip(),
                    "B": item.option_b.strip(),
                    "C": item.option_c.strip(),
                    "D": item.option_d.strip(),
                },
                "correct_answer": item.correct_answer,
                "explanation_md": item.explanation_md.strip(),
                "difficulty": item.difficulty,
                "marks": marks,
            }
        )

    log.info("  [MCQ] %s / %s: gen=%d -> purity=%d -> blind_verified=%d", subject, chapter, len(batch.items), len(candidates), len(verified))
    return verified


def generate_and_verify_subjective(
    runner: GeminiRunner,
    pack: str,
    subject: str,
    chapter: str,
    count: int,
) -> list[dict[str, Any]]:
    exam_name = _exam_display_name(pack)

    gen_prompt = f"""You are a senior CBSE examiner for **{exam_name}**.
Generate exactly {count} **original, board-standard subjective questions** with step-wise CBSE marking schemes for:
- Subject: {subject}
- Chapter: {chapter}

STRICT RULES:
1. Follow ONLY the current rationalized NCERT syllabus (no deleted topics).
2. Clean English ONLY (no Devanagari, no weird symbols, no '■', no PUA glyphs).
3. Wrap ALL mathematical expressions, equations, symbols, and chemical formulas inside `$ ... $` LaTeX (never leave raw `\\frac`, `\\sqrt`, `\\int` outside `$ ... $`).
4. Do NOT refer to any external or missing figure, diagram, graph, or image.
5. `marks` must be strictly `2`, `3`, or `5` (mix across the batch).
6. `marking_steps` must be crisp step-by-step rubric lines whose `step_marks` values (positive floats like 0.5, 1.0, 1.5, 2.0) sum **EXACTLY** to `marks`.
7. Never mention filenames, `.docx`, `Source:`, `P.T.O.`, or `MS-`.
"""
    batch: SubjectiveBatch | None = runner.call_structured(gen_prompt, SubjectiveBatch, temperature=0.55)
    if not batch or not batch.items:
        return []

    candidates = [item for item in batch.items if is_clean_subjective(item)]
    if not candidates:
        return []

    # Pass 2: Verify factual/mathematical correctness & exact mark sum
    verify_lines: list[str] = []
    for idx, item in enumerate(candidates):
        steps_txt = "\n".join(f"  - ({s.step_marks:g} mark) {s.step_text}" for s in item.marking_steps)
        verify_lines.append(
            f"[{idx}] ({item.marks} marks) {item.question_md}\nMarking Scheme:\n{steps_txt}"
        )
    verify_prompt = (
        f"You are a senior CBSE moderation auditor for **{exam_name}** ({subject} — {chapter}).\n"
        f"For each question and marking scheme below, verify:\n"
        f"1. `is_correct`: True ONLY if the question is unambiguous, in syllabus, and every step in the marking scheme is factually and mathematically accurate.\n"
        f"2. `marks_sum_valid`: True ONLY if the step marks add up exactly to the stated total marks.\n\n"
        + "\n\n".join(verify_lines)
    )
    verdict: SubjectiveVerifyBatch | None = runner.call_structured(verify_prompt, SubjectiveVerifyBatch, temperature=0.0)
    if not verdict or not verdict.results:
        log.warning("Pass 2 subjective audit returned empty for %s / %s — dropping batch.", subject, chapter)
        return []

    verdict_by_idx = {r.index: r for r in verdict.results}
    verified: list[dict[str, Any]] = []
    for idx, item in enumerate(candidates):
        v = verdict_by_idx.get(idx)
        if not v or not (v.is_correct and v.marks_sum_valid):
            continue
        verified.append(
            {
                "kind": "subjective",
                "pack": pack,
                "subject": subject,
                "chapter": chapter,
                "question_md": item.question_md.strip(),
                "marks": int(item.marks),
                "marking_steps": [
                    {"step_text": s.step_text.strip(), "step_marks": float(s.step_marks)}
                    for s in item.marking_steps
                ],
                "difficulty": "Medium",
            }
        )

    log.info("  [SUBJ] %s / %s: gen=%d -> purity=%d -> audited=%d", subject, chapter, len(batch.items), len(candidates), len(verified))
    return verified


# ---------------------------------------------------------------------------
# SQLite Injection & Repackaging
# ---------------------------------------------------------------------------

def inject_into_pack_zip(pack: str, practice_entries: list[dict[str, Any]]) -> dict[str, Any]:
    filename = PACK_META[pack]["filename"]
    zip_path = ROOT_DIR / filename
    meta_path = ROOT_DIR / f"{pack}.meta.json"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        db_path = tmp_dir / f"{pack}.db"
        media_members: list[tuple[Path, str]] = []

        if zip_path.exists():
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(tmp_dir)
                for member in zf.namelist():
                    if not member.endswith(".db") and not member.endswith("/"):
                        media_members.append((tmp_dir / member, member))

        conn = sqlite3.connect(db_path)
        try:
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

            # Track existing normalized signatures to avoid duplicates
            existing_rows = conn.execute(
                "SELECT subject, chapter, question_text FROM questions"
            ).fetchall()
            seen_sigs = {
                f"{s}|{c}|{norm_question_sig(t)}" for s, c, t in existing_rows
            }

            q_rows: list[tuple[Any, ...]] = []
            ms_rows: list[tuple[Any, ...]] = []
            ca_rows: list[tuple[Any, ...]] = []

            for entry in practice_entries:
                subj = entry["subject"]
                chap = entry["chapter"]
                qtext = entry["question_md"]
                sig = f"{subj}|{chap}|{norm_question_sig(qtext)}"
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)

                qid = stable_practice_id(pack, subj, chap, qtext)
                cluster_id = f"prac_c_{qid}"

                if entry["kind"] == "mcq":
                    opts_json = json.dumps(entry["options"], ensure_ascii=False)
                    ans = entry["correct_answer"]
                    expl = entry.get("explanation_md", "")
                    qtype = "MCQ_PRACTICE"
                    marks = int(entry.get("marks", 4 if pack in ("jee_main", "neet_ug") else 1))
                    diff = entry.get("difficulty", "Medium")
                    q_rows.append(
                        (
                            qid, pack, subj, chap, qtext, "", opts_json,
                            ans, ans, expl, ans,
                            None, marks, qtype, qtype,
                            chap, cluster_id, 1, "[]",
                            "practice", diff,
                        )
                    )
                else:
                    qtype = "CBSE_SUBJECTIVE_PRACTICE"
                    marks = int(entry["marks"])
                    diff = entry.get("difficulty", "Medium")
                    q_rows.append(
                        (
                            qid, pack, subj, chap, qtext, "", "",
                            "", "", "", "",
                            None, marks, qtype, qtype,
                            chap, cluster_id, 1, "[]",
                            "practice", diff,
                        )
                    )
                    for step_no, step in enumerate(entry["marking_steps"], start=1):
                        ms_rows.append(
                            (qid, step_no, step["step_text"], float(step["step_marks"]))
                        )

                ca_rows.append((cluster_id, subj, chap, chap, 1, "[]", 0.0))

            if q_rows:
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
                    q_rows,
                )
            if ms_rows:
                conn.executemany(
                    """
                    INSERT INTO marking_schemes (
                        question_id, step_number, step_text, marks_allocated
                    ) VALUES (?, ?, ?, ?)
                    """,
                    ms_rows,
                )
            if ca_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO concept_analytics (
                        concept_cluster_id, subject, chapter, concept_name,
                        total_repeats, years_list, repetition_probability
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    ca_rows,
                )

            conn.commit()
            conn.execute("ANALYZE;")
            conn.execute("VACUUM;")

            total_q = conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
            pyq_q = conn.execute("SELECT COUNT(*) FROM questions WHERE source_type='pyq'").fetchone()[0]
            prac_q = conn.execute("SELECT COUNT(*) FROM questions WHERE source_type='practice'").fetchone()[0]
            total_ms = conn.execute("SELECT COUNT(*) FROM marking_schemes").fetchone()[0]
            total_ca = conn.execute("SELECT COUNT(*) FROM concept_analytics").fetchone()[0]
        finally:
            conn.close()

        # Re-zip cleanly
        tmp_zip = tmp_dir / filename
        img_count = 0
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.write(db_path, arcname=f"{pack}.db")
            for local_f, arcname in media_members:
                if local_f.exists():
                    zf.write(local_f, arcname=arcname)
                    if arcname.lower().endswith(".webp"):
                        img_count += 1
        tmp_zip.replace(zip_path)

    size_bytes = zip_path.stat().st_size
    checksum = sha256_file(zip_path)
    meta = {
        "id": pack,
        "name": PACK_META[pack]["name"],
        "filename": filename,
        "download_url": f"{RELEASE_BASE_URL}/{filename}",
        "size_bytes": size_bytes,
        "sha256": checksum,
        "schema_version": SCHEMA_VERSION,
        "question_count": total_q,
        "pyq_count": pyq_q,
        "practice_count": prac_q,
        "marking_scheme_count": total_ms,
        "concept_cluster_count": total_ca,
        "image_count": img_count,
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log.info(
        "Updated %s: %d total (%d pyq, %d practice), %d marking steps, %d WebP images -> %.2f MB",
        filename, total_q, pyq_q, prac_q, total_ms, img_count, size_bytes / (1024 * 1024),
    )
    return meta


def count_existing_by_chapter(pack: str) -> Counter[tuple[str, str]]:
    counts: Counter[tuple[str, str]] = Counter()
    zip_path = ROOT_DIR / PACK_META[pack]["filename"]
    if not zip_path.exists():
        return counts
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(zip_path, "r") as zf:
            db_names = [n for n in zf.namelist() if n.endswith(".db")]
            if not db_names:
                return counts
            zf.extract(db_names[0], tmp)
            conn = sqlite3.connect(f"file:{Path(tmp) / db_names[0]}?mode=ro", uri=True)
            try:
                for subj, chap, cnt in conn.execute(
                    "SELECT subject, chapter, COUNT(*) FROM questions GROUP BY subject, chapter"
                ).fetchall():
                    counts[(subj, chap)] += int(cnt)
            finally:
                conn.close()
    return counts


# ---------------------------------------------------------------------------
# Pack Driver
# ---------------------------------------------------------------------------

def run_pack(
    pack: str,
    model: str,
    chapter_floor: int,
    batch_size: int,
    max_calls: int,
    cache_dir: Path,
) -> None:
    log.info("=== Clean-Room Generator: %s | floor=%d | model=%s | max_calls=%d ===", pack, chapter_floor, model, max_calls)
    cache_file = cache_dir / f"{pack}.jsonl"
    cached_entries = load_cache(cache_file)

    cached_counts: Counter[tuple[str, str]] = Counter()
    cached_by_kind: Counter[tuple[str, str, str]] = Counter()
    seen_sigs: set[str] = set()
    for e in cached_entries:
        key = (e["subject"], e["chapter"])
        cached_counts[key] += 1
        cached_by_kind[(e["subject"], e["chapter"], e["kind"])] += 1
        seen_sigs.add(f"{e['subject']}|{e['chapter']}|{norm_question_sig(e['question_md'])}")

    pyq_counts = count_existing_by_chapter(pack)

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    runner: GeminiRunner | None = GeminiRunner(api_key=api_key, model=model, max_calls=max_calls) if api_key else None
    if runner is None:
        log.warning("GEMINI_API_KEY not set — injecting cached items only (skipping new generation).")

    new_entries: list[dict[str, Any]] = []
    syllabus = CANONICAL_SYLLABUS[pack]
    is_cbse = pack in ("cbse_10", "cbse_12")

    try:
        for subject, chapters in syllabus.items():
            for chapter in chapters.keys():
                if runner is None:
                    break
                key = (subject, chapter)
                current = pyq_counts[key] + cached_counts[key]
                deficit = max(0, chapter_floor - current)
                if deficit <= 0:
                    continue

                log.info("Chapter deficit: %s / %s -> have %d (pyq=%d, cached=%d), need +%d", subject, chapter, current, pyq_counts[key], cached_counts[key], deficit)

                # Guard against infinite loops if verification drops everything in a chapter
                max_chapter_attempts = max(2, math.ceil(deficit / max(batch_size, 1)) * 2 + 1)
                attempts = 0
                while deficit > 0 and attempts < max_chapter_attempts:
                    attempts += 1
                    ask_n = min(batch_size, max(deficit, 4))

                    if is_cbse:
                        mcq_have = cached_by_kind[(subject, chapter, "mcq")]
                        subj_have = cached_by_kind[(subject, chapter, "subjective")]
                        want_subj = subj_have < mcq_have
                        batch_verified = (
                            generate_and_verify_subjective(runner, pack, subject, chapter, ask_n)
                            if want_subj
                            else generate_and_verify_mcqs(runner, pack, subject, chapter, ask_n)
                        )
                    else:
                        batch_verified = generate_and_verify_mcqs(runner, pack, subject, chapter, ask_n)

                    kept_now: list[dict[str, Any]] = []
                    for item in batch_verified:
                        sig = f"{item['subject']}|{item['chapter']}|{norm_question_sig(item['question_md'])}"
                        if sig in seen_sigs:
                            continue
                        seen_sigs.add(sig)
                        kept_now.append(item)
                        cached_counts[key] += 1
                        cached_by_kind[(subject, chapter, item["kind"])] += 1

                    if kept_now:
                        append_cache(cache_file, kept_now)
                        new_entries.extend(kept_now)
                        deficit = max(0, deficit - len(kept_now))
                    else:
                        log.warning("  Zero verified items kept on attempt %d for %s / %s", attempts, subject, chapter)
    except BudgetExceeded as exc:
        log.warning("Stopping %s generation cleanly: %s", pack, exc)

    all_practice = cached_entries + new_entries
    log.info(
        "%s generator summary: %d newly verified, %d total cached, API calls used=%d/%d",
        pack,
        len(new_entries),
        len(all_practice),
        runner.calls_used if runner else 0,
        max_calls,
    )
    inject_into_pack_zip(pack, all_practice)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fokused v3.0.0 Schema-Locked 2-Pass Gemini Generator")
    parser.add_argument("--pack", choices=["all", *ALL_PACKS], default="all")
    parser.add_argument("--model", default="gemini-2.5-flash")
    parser.add_argument("--chapter-floor", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--max-calls", type=int, default=150)
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR))
    args = parser.parse_args()

    selected = list(ALL_PACKS) if args.pack == "all" else [args.pack]
    cache_dir = Path(args.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    for pack in selected:
        run_pack(
            pack=pack,
            model=args.model,
            chapter_floor=max(0, args.chapter_floor),
            batch_size=max(1, min(20, args.batch_size)),
            max_calls=max(1, args.max_calls),
            cache_dir=cache_dir,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
