#!/usr/bin/env python3
"""
Fokused PYQ Database Zero-Tolerance QA Gate (v3.0.0 Clean-Room Release)
-----------------------------------------------------------------------
Inspects one or more .db.zip packs (or a directory containing .db.zip files),
scans ALL tables (questions, options, explanation, marking_schemes), prints a
Markdown Quality Report + per-chapter count table to stdout &
$GITHUB_STEP_SUMMARY, and exits non-zero (blocking release) if ANY count > 0:

  - Devanagari characters (U+0900–U+097F)
  - ■ or \\ufffd replacement/box glyphs
  - Private Use Area glyphs (U+E000–U+F8FF)
  - Unwrapped raw LaTeX commands (\\frac{, \\sqrt{, \\int, etc.) outside $ ... $
  - MCQs with missing or invalid correct_answer (not in {A, B, C, D})
  - Leaked .docx, Source:, P.T.O., or MS- PDF strings
  - Dead [IMAGE] tags, missing image files, duplicate image hashes, or 1D barcodes
  - CBSE subjective questions whose marking_steps sum does not match marks
  - Honest-tagging violations (practice rows with year!=NULL or repeat_count!=1)
  - Non-canonical / junk chapter names
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from syllabus import (
    BAD_GLYPH_RE,
    DEAD_IMAGE_TAG_RE,
    DEVANAGARI_RE,
    LEAKED_META_RE,
    PUA_RE,
    has_unwrapped_latex,
    is_barcode_image_array,
    is_numerical_type,
    is_subjective_type,
    is_valid_mcq_answer,
    is_valid_numeric_answer,
    valid_chapters_for_pack,
)


def detect_barcode(img_path: Path) -> bool:
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        # Should not happen in CI; fail closed? No, skip only when optional deps missing locally.
        return False
    try:
        with Image.open(img_path) as img:
            gray = img.convert("L")
            if max(gray.size) > 640:
                gray.thumbnail((640, 640))
            return is_barcode_image_array(np.asarray(gray))
    except Exception:
        return True  # Corrupt image inside pack fails gate


def _scan_text_violations(text: str, counts: Counter[str]) -> None:
    if not text:
        return
    if DEVANAGARI_RE.search(text):
        counts["devanagari"] += 1
    if BAD_GLYPH_RE.search(text):
        counts["bad_glyph"] += 1
    if PUA_RE.search(text):
        counts["pua_glyph"] += 1
    if has_unwrapped_latex(text):
        counts["unwrapped_latex"] += 1
    if LEAKED_META_RE.search(text):
        counts["leaked_meta"] += 1


def inspect_zip(zip_path: Path) -> tuple[dict, bool, list[str]]:
    errors: list[str] = []
    pack_id = zip_path.name.replace(".db.zip", "")
    counts: Counter[str] = Counter()
    chapter_counts: Counter[tuple[str, str]] = Counter()
    pyq_count = 0
    practice_count = 0

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmp_dir)
            db_candidates = list(tmp_dir.glob("*.db"))
            if not db_candidates:
                return {"pack": zip_path.name, "total": 0}, False, [f"{zip_path.name}: missing .db file"]
            db_path = db_candidates[0]
            members = set(zf.namelist())

        img_hashes: dict[str, str] = {}
        barcode_imgs: list[str] = []
        for member in sorted(members):
            if member.lower().endswith(".webp"):
                local_img = tmp_dir / member
                if local_img.exists():
                    img_hashes[member] = hashlib.sha256(local_img.read_bytes()).hexdigest()
                    if detect_barcode(local_img):
                        barcode_imgs.append(member)
        counts["barcode_img"] = len(barcode_imgs)

        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(questions)").fetchall()}
            has_source_type = "source_type" in cols
            has_question_type = "question_type" in cols
            has_explanation = "explanation" in cols

            q_sql = (
                "SELECT id, exam, subject, chapter, question_text, image_url, options_json, "
                "correct_answer, year, marks, "
                + ("COALESCE(NULLIF(question_type,''), type)" if has_question_type else "type")
                + ", repeat_count, "
                + ("COALESCE(explanation,'')" if has_explanation else "''")
                + ", "
                + ("COALESCE(source_type,'pyq')" if has_source_type else "'pyq'")
                + " FROM questions"
            )
            q_rows = conn.execute(q_sql).fetchall()

            ms_by_q: dict[str, list[tuple[int, str, float]]] = defaultdict(list)
            for qid, step_no, step_text, marks_alloc in conn.execute(
                "SELECT question_id, step_number, step_text, marks_allocated FROM marking_schemes"
            ).fetchall():
                ms_by_q[qid].append((int(step_no or 0), step_text or "", float(marks_alloc or 0.0)))
                _scan_text_violations(step_text or "", counts)
        finally:
            conn.close()

    valid_map = valid_chapters_for_pack(pack_id)
    img_hash_usage: Counter[str] = Counter()

    for (
        qid,
        exam,
        subj,
        chap,
        qtext,
        img_url,
        opts_json,
        correct_ans,
        year,
        marks,
        qtype,
        repeat_count,
        explanation,
        source_type,
    ) in q_rows:
        s = (subj or "").strip()
        c = (chap or "").strip()
        t = qtext or ""
        img = (img_url or "").strip()
        ans = (correct_ans or "").strip()
        st = (source_type or "pyq").strip().lower()
        qt = (qtype or "").strip()

        if st == "practice":
            practice_count += 1
            if year is not None:
                counts["bad_practice_tag"] += 1
            if int(repeat_count or 0) != 1:
                counts["bad_practice_tag"] += 1
        else:
            pyq_count += 1

        # Scan question text, explanation, answer, and every option value
        _scan_text_violations(t, counts)
        _scan_text_violations(explanation, counts)
        _scan_text_violations(ans, counts)
        if opts_json:
            try:
                opts = json.loads(opts_json)
                if isinstance(opts, dict):
                    for ov in opts.values():
                        _scan_text_violations(str(ov), counts)
            except Exception:
                counts["bad_mcq_answer"] += 1

        # Dead [IMAGE] tags & image integrity
        if DEAD_IMAGE_TAG_RE.search(t) and not img:
            counts["dead_image"] += 1
        if img:
            if img not in img_hashes:
                counts["missing_img_file"] += 1
            else:
                img_hash_usage[img_hashes[img]] += 1

        # Strict canonical chapter check
        if valid_map:
            if s not in valid_map or c not in valid_map[s]:
                counts["non_canonical_chapter"] += 1
        elif not c or c.lower() in {"general", "miscellaneous", "unknown", "none", "null", "n/a"}:
            counts["non_canonical_chapter"] += 1

        # Strict answer & marking-scheme sum validation
        if is_subjective_type(qt):
            steps = ms_by_q.get(qid, [])
            if not steps:
                counts["bad_marking_sum"] += 1
            else:
                step_sum = sum(m for _, _, m in steps)
                if marks is None or not math.isclose(step_sum, float(marks), abs_tol=1e-4):
                    counts["bad_marking_sum"] += 1
        elif is_numerical_type(qt):
            if not is_valid_numeric_answer(ans):
                counts["bad_mcq_answer"] += 1
        else:
            if not is_valid_mcq_answer(ans):
                counts["bad_mcq_answer"] += 1

        chapter_counts[(s or "Unknown", c or "Empty")] += 1

    counts["dup_img"] = sum(1 for _, cnt in img_hash_usage.items() if cnt > 1)

    checks = [
        ("devanagari", "Devanagari characters"),
        ("bad_glyph", "■ / \\ufffd replacement glyphs"),
        ("pua_glyph", "PUA glyphs (U+E000–U+F8FF)"),
        ("unwrapped_latex", "Unwrapped raw LaTeX outside $...$"),
        ("bad_mcq_answer", "Invalid/missing MCQ or numeric answers"),
        ("leaked_meta", "Leaked .docx / Source: / P.T.O. / MS-"),
        ("dead_image", "Dead [IMAGE] placeholders"),
        ("missing_img_file", "Referenced image missing from zip"),
        ("dup_img", "Duplicate image SHA-256 hashes"),
        ("barcode_img", "1D barcode images"),
        ("bad_marking_sum", "CBSE subjective marking_steps sum mismatch"),
        ("bad_practice_tag", "Practice rows with year!=NULL or repeat_count!=1"),
        ("non_canonical_chapter", "Non-canonical / junk chapters"),
    ]
    for key, label in checks:
        if counts[key] > 0:
            errors.append(f"{zip_path.name}: {counts[key]} {label}")

    stats = {
        "pack": zip_path.name,
        "total": len(q_rows),
        "pyq": pyq_count,
        "practice": practice_count,
        "counts": dict(counts),
        "chapter_counts": sorted(chapter_counts.items()),
    }
    return stats, len(errors) == 0, errors


def format_report(all_stats: list[dict], all_errors: list[str]) -> str:
    lines = [
        "## Fokused PYQ DB Zero-Tolerance QA Gate Report (`v3.0.0`)",
        "",
        "| Pack | Total | PYQ | Practice | Devanagari | `■`/`\\ufffd` | PUA | Raw LaTeX | Bad Ans | Meta Leak | Img Err | Dup Img | Barcode | MS Sum | Bad Tag | Bad Ch. | Status |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for s in all_stats:
        c = s.get("counts", {})
        img_err = c.get("dead_image", 0) + c.get("missing_img_file", 0)
        failed = any(
            c.get(k, 0) > 0
            for k in (
                "devanagari",
                "bad_glyph",
                "pua_glyph",
                "unwrapped_latex",
                "bad_mcq_answer",
                "leaked_meta",
                "dead_image",
                "missing_img_file",
                "dup_img",
                "barcode_img",
                "bad_marking_sum",
                "bad_practice_tag",
                "non_canonical_chapter",
            )
        )
        lines.append(
            f"| `{s['pack']}` | {s['total']} | {s.get('pyq', 0)} | {s.get('practice', 0)} | "
            f"{c.get('devanagari', 0)} | {c.get('bad_glyph', 0)} | {c.get('pua_glyph', 0)} | "
            f"{c.get('unwrapped_latex', 0)} | {c.get('bad_mcq_answer', 0)} | {c.get('leaked_meta', 0)} | "
            f"{img_err} | {c.get('dup_img', 0)} | {c.get('barcode_img', 0)} | "
            f"{c.get('bad_marking_sum', 0)} | {c.get('bad_practice_tag', 0)} | {c.get('non_canonical_chapter', 0)} | "
            f"{'FAIL' if failed else 'PASS'} |"
        )

    lines.append("")
    lines.append("### Per-Chapter Question Counts")
    for s in all_stats:
        lines.append(f"\n#### `{s['pack']}` ({s['total']} questions)")
        if not s.get("chapter_counts"):
            lines.append("_Empty pack_")
            continue
        lines.append("| Subject | Chapter | Count |")
        lines.append("|---|---|---:|")
        for (subj, chap), cnt in s["chapter_counts"]:
            lines.append(f"| {subj} | {chap} | {cnt} |")

    if all_errors:
        lines.append("")
        lines.append("### QA Gate Failures (Release Blocked)")
        for err in all_errors:
            lines.append(f"- {err}")

    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    targets: list[Path] = []
    args = argv[1:] or ["."]
    for arg in args:
        p = Path(arg)
        if p.is_dir():
            targets.extend(sorted(p.glob("*.db.zip")))
        elif p.is_file() and p.name.endswith(".db.zip"):
            targets.append(p)

    if not targets:
        print("QA Gate: No .db.zip files found to inspect.", file=sys.stderr)
        return 1

    all_stats: list[dict] = []
    all_errors: list[str] = []
    ok_all = True
    for zpath in targets:
        stats, ok, errs = inspect_zip(zpath)
        all_stats.append(stats)
        all_errors.extend(errs)
        if not ok:
            ok_all = False

    report = format_report(all_stats, all_errors)
    print(report)

    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as sf:
            sf.write(report)

    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
