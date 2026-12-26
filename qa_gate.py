#!/usr/bin/env python3
"""
Fokused PYQ Database Automated QA Gate (v2.3.1)
-----------------------------------------------
Inspects one or more .db.zip packs (or a directory containing .db.zip files),
prints a Markdown Quality Report to stdout & $GITHUB_STEP_SUMMARY, and exits
non-zero (blocking GitHub Release publication) if ANY hard purity check fails:

  - Devanagari Unicode characters in non-Hindi questions
  - Missing-glyph box runs ([■□\\ufffd]{3,})
  - Leaked P.T.O. page-turn footers
  - Dead [IMAGE] placeholders with no attached image_url
  - Oversized (>1,800 chars) multi-page dump questions
  - Duplicate PDF-extracted image hashes attached to >1 question
  - Junk/generic unnormalized chapters (General, Biology (test), Mathematics (2), etc.)
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
GLYPH_BOX_RUN_RE = re.compile(r"[■□\ufffd]{3,}")
PTO_RE = re.compile(r"\bP\.?\s*T\.?\s*O\.?\b", re.I)
DEAD_IMAGE_RE = re.compile(r"\[IMAGE\]", re.I)
JUNK_CHAPTER_RE = re.compile(
    r"^(?:general|unknown|none|null|n/a|biology|physics|chemistry|mathematics|science)"
    r"(?:\s*\([^)]*\))?$",
    re.I,
)
MAX_LEN = 1800


def is_pdf_image(path: str) -> bool:
    name = Path(path).name.lower()
    return ("_img_" in name) or name.startswith("nta_crop_")


def inspect_zip(zip_path: Path) -> tuple[dict, bool, list[str]]:
    errors: list[str] = []
    stats = {
        "pack": zip_path.name,
        "total": 0,
        "devanagari": 0,
        "glyph_runs": 0,
        "pto": 0,
        "dead_image": 0,
        "oversized": 0,
        "dup_pdf_img": 0,
        "junk_chapters": 0,
        "top_by_subject": {},
    }

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmp_dir)
            db_candidates = list(tmp_dir.glob("*.db"))
            if not db_candidates:
                return stats, False, [f"{zip_path.name}: no .db file found inside zip"]
            db_path = db_candidates[0]

            # Compute SHA-256 of embedded PDF images so duplicate PDF image ownership is caught
            img_hashes: dict[str, str] = {}
            for member in zf.namelist():
                if member.lower().endswith(".webp") and is_pdf_image(member):
                    local_f = tmp_dir / member
                    if local_f.exists():
                        img_hashes[member] = hashlib.sha256(local_f.read_bytes()).hexdigest()

        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT id, subject, chapter, question_text, image_url FROM questions"
            ).fetchall()
        finally:
            conn.close()

    stats["total"] = len(rows)
    pdf_hash_usage: Counter[str] = Counter()
    chapters_by_subj: dict[str, Counter[str]] = defaultdict(Counter)

    for qid, subj, chap, qtext, img_url in rows:
        s = (subj or "").strip()
        c = (chap or "").strip()
        t = qtext or ""
        img = (img_url or "").strip()

        if "hindi" not in s.lower() and DEVANAGARI_RE.search(t):
            stats["devanagari"] += 1
        if GLYPH_BOX_RUN_RE.search(t):
            stats["glyph_runs"] += 1
        if PTO_RE.search(t):
            stats["pto"] += 1
        if DEAD_IMAGE_RE.search(t) and not img:
            stats["dead_image"] += 1
        if len(t) > MAX_LEN:
            stats["oversized"] += 1
        if not c or JUNK_CHAPTER_RE.match(c):
            stats["junk_chapters"] += 1
        if img and is_pdf_image(img) and img in img_hashes:
            pdf_hash_usage[img_hashes[img]] += 1

        chapters_by_subj[s or "Unknown"][c or "Empty"] += 1

    stats["dup_pdf_img"] = sum(1 for _, cnt in pdf_hash_usage.items() if cnt > 1)
    stats["top_by_subject"] = {
        subj: counter.most_common(5)
        for subj, counter in sorted(chapters_by_subj.items())
    }

    checks = [
        ("devanagari", "Devanagari in non-Hindi questions"),
        ("glyph_runs", "[■□\\ufffd]{3,} font-box rows"),
        ("pto", "Leaked P.T.O. footers"),
        ("dead_image", "Dead [IMAGE] placeholders"),
        ("oversized", "Oversized (>1,800 chars) dumps"),
        ("dup_pdf_img", "Duplicate PDF image hashes"),
        ("junk_chapters", "Junk/generic chapters"),
    ]
    for key, label in checks:
        if stats[key] > 0:
            errors.append(f"{zip_path.name}: {stats[key]} {label}")

    return stats, len(errors) == 0, errors


def format_report(all_stats: list[dict], all_errors: list[str]) -> str:
    lines = [
        "## Fokused PYQ DB QA Gate Report (`v2.3.1`)",
        "",
        "| Pack | Total Qs | Devanagari | Glyph Boxes | `P.T.O.` | Dead `[IMAGE]` | `>1800` chars | Dup PDF Img | Junk Ch. | Status |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for s in all_stats:
        failed = any(
            s[k] > 0
            for k in ("devanagari", "glyph_runs", "pto", "dead_image", "oversized", "dup_pdf_img", "junk_chapters")
        )
        lines.append(
            f"| `{s['pack']}` | {s['total']} | {s['devanagari']} | {s['glyph_runs']} | {s['pto']} | "
            f"{s['dead_image']} | {s['oversized']} | {s['dup_pdf_img']} | {s['junk_chapters']} | "
            f"{'FAIL' if failed else 'PASS'} |"
        )
    lines.append("")
    lines.append("### Top 5 Chapters per Subject")
    for s in all_stats:
        lines.append(f"\n**`{s['pack']}`**")
        for subj, top5 in s["top_by_subject"].items():
            summary = ", ".join(f"{ch} ({cnt})" for ch, cnt in top5)
            lines.append(f"- **{subj}:** {summary}")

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
