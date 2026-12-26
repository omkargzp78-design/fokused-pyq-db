#!/usr/bin/env python3
"""
Fokused Offline SQLite PYQ Database Builder
-------------------------------------------
Runs in GitHub Actions (CPU-only Ubuntu runner) to build 4 compressed offline
SQLite databases with semantic repetition clustering and WebP diagram assets:

  - cbse_10.db.zip
  - cbse_12.db.zip
  - jee_main.db.zip
  - neet_ug.db.zip
  - manifest.json

Sources:
  1. HostServer001/jee_mains_pyqs_data_base (GitHub)
  2. Samkarya/online-exam-questions (GitHub)
  3. Reja1/jee-neet-benchmark (Hugging Face)
  4. Official CBSE Academic Class X & XII SQP / Marking Scheme PDFs
  5. Official NTA archives (JEE Main & NEET UG PDFs, best-effort)

Clustering:
  - Model: BAAI/bge-small-en-v1.5 (fast CPU inference via sentence-transformers)
  - Scope: Per (exam, subject, chapter)
  - Rule: Connected components (Union-Find) where cosine similarity > 0.82
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import importlib.util
import io
import json
import logging
import os
import pickle
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse

import fitz  # PyMuPDF
import numpy as np
import requests
from bs4 import BeautifulSoup
from PIL import Image
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

REPO_OWNER = "omkargzp78-design"
REPO_NAME = "fokused-pyq-db"
VERSION = os.environ.get("RELEASE_VERSION", "v2.3.1").strip() or "v2.3.1"
RELEASE_BASE_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/download/{VERSION}"

SCHEMA_VERSION = 2
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
SIMILARITY_THRESHOLD = 0.82
EMBED_BATCH_SIZE = 128
SIM_CHUNK_SIZE = 512

WEBP_QUALITY = 76
MAX_IMAGE_DIM = 1280
MIN_IMAGE_DIM = 80

ROOT_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = ROOT_DIR / "schema.sql"
WORK_DIR = ROOT_DIR / "_tmp"
REPOS_DIR = WORK_DIR / "repos"
PDF_DIR = WORK_DIR / "pdfs"
MEDIA_DIR = WORK_DIR / "media"
BUILD_DIR = WORK_DIR / "build"

PACK_META: dict[str, dict[str, str]] = {
    "cbse_10": {
        "name": "CBSE Class 10 PYQ Pack",
        "filename": "cbse_10.db.zip",
    },
    "cbse_12": {
        "name": "CBSE Class 12 PYQ Pack",
        "filename": "cbse_12.db.zip",
    },
    "jee_main": {
        "name": "JEE Main PYQ Pack",
        "filename": "jee_main.db.zip",
    },
    "neet_ug": {
        "name": "NEET UG PYQ Pack",
        "filename": "neet_ug.db.zip",
    },
}

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 "
    "FokusedPYQBuilder/2.1"
)

# Official CBSE Academic SQP & Marking Scheme archive pages (2015–2026)
CBSE_SQP_INDEX_URL = "https://cbseacademic.nic.in/sqp_class.html"
CBSE_BOARD_QP_URL = "https://www.cbse.gov.in/cbsenew/question-paper.html"
CBSE_BOARD_MS_URL = "https://www.cbse.gov.in/cbsenew/marking-scheme.html"

CBSE_SQP_PAGES: dict[str, list[tuple[int, str]]] = {
    "cbse_10": [
        (2026, "https://cbseacademic.nic.in/SQP_CLASSX_2025-26.html"),
        (2025, "https://cbseacademic.nic.in/SQP_CLASSX_2024-25.html"),
        (2024, "https://cbseacademic.nic.in/SQP_CLASSX_2023-24.html"),
        (2023, "https://cbseacademic.nic.in/SQP_CLASSX_2022-23.html"),
        (2022, "https://cbseacademic.nic.in/SQP_CLASSX_2021-22.html"),
        (2022, "https://cbseacademic.nic.in/SQP_CLASSX_2021-22_Term1.html"),
        (2022, "https://cbseacademic.nic.in/SQP_CLASSX_2021-22_Term2.html"),
        (2021, "https://cbseacademic.nic.in/SQP_CLASSX_2020-21.html"),
        (2020, "https://cbseacademic.nic.in/SQP_CLASSX_2019-20.html"),
        (2019, "https://cbseacademic.nic.in/SQP_CLASSX_2018-19.html"),
        (2018, "https://cbseacademic.nic.in/SQP_CLASSX_2017-18.html"),
        (2017, "https://cbseacademic.nic.in/SQP_CLASSX_2016-17.html"),
        (2016, "https://cbseacademic.nic.in/SQP_CLASSX_2015-16.html"),
        (2015, "https://cbseacademic.nic.in/SQP_CLASSX_2014-15.html"),
    ],
    "cbse_12": [
        (2026, "https://cbseacademic.nic.in/SQP_CLASSXII_2025-26.html"),
        (2025, "https://cbseacademic.nic.in/SQP_CLASSXII_2024-25.html"),
        (2024, "https://cbseacademic.nic.in/SQP_CLASSXII_2023-24.html"),
        (2023, "https://cbseacademic.nic.in/SQP_CLASSXII_2022-23.html"),
        (2022, "https://cbseacademic.nic.in/SQP_CLASSXII_2021-22.html"),
        (2022, "https://cbseacademic.nic.in/SQP_CLASSXII_2021-22_Term1.html"),
        (2022, "https://cbseacademic.nic.in/SQP_CLASSXII_2021-22_Term2.html"),
        (2021, "https://cbseacademic.nic.in/SQP_CLASSXII_2020-21.html"),
        (2020, "https://cbseacademic.nic.in/SQP_CLASSXII_2019-20.html"),
        (2019, "https://cbseacademic.nic.in/SQP_CLASSXII_2018-19.html"),
        (2018, "https://cbseacademic.nic.in/SQP_CLASSXII_2017-18.html"),
        (2017, "https://cbseacademic.nic.in/SQP_CLASSXII_2016-17.html"),
        (2016, "https://cbseacademic.nic.in/SQP_CLASSXII_2015-16.html"),
        (2015, "https://cbseacademic.nic.in/SQP_CLASSXII_2014-15.html"),
    ],
}

CBSE_MIN_YEAR = 2015
CBSE_MAX_YEAR = 2026

# Core subjects (normalized lowercase substrings)
CBSE_ALLOWED_SUBJECTS = {
    "science": "Science",
    "mathematics (standard)": "Mathematics",
    "mathematics standard": "Mathematics",
    "mathematics (basic)": "Mathematics Basic",
    "mathematics basic": "Mathematics Basic",
    "mathematics": "Mathematics",
    "maths": "Mathematics",
    "math": "Mathematics",
    "physics": "Physics",
    "chemistry": "Chemistry",
    "biology": "Biology",
    "social science": "Social Science",
    "english": "English",
    "computer science": "Computer Science",
    "informatics practices": "Informatics Practices",
    "economics": "Economics",
    "accountancy": "Accountancy",
    "business studies": "Business Studies",
}

# All artificial row/PDF/question caps removed for v1.5.0 full build.

# Unicode-to-LaTeX replacement table for PDF math extraction
MATH_SYMBOL_MAP = {
    "α": r"\alpha",
    "β": r"\beta",
    "γ": r"\gamma",
    "δ": r"\delta",
    "Δ": r"\Delta",
    "ε": r"\epsilon",
    "θ": r"\theta",
    "λ": r"\lambda",
    "μ": r"\mu",
    "π": r"\pi",
    "ρ": r"\rho",
    "σ": r"\sigma",
    "Σ": r"\sum",
    "φ": r"\phi",
    "ω": r"\omega",
    "Ω": r"\Omega",
    "∫": r"\int",
    "∑": r"\sum",
    "∏": r"\prod",
    "√": r"\sqrt{}",
    "∞": r"\infty",
    "≈": r"\approx",
    "≠": r"\neq",
    "≤": r"\leq",
    "≥": r"\geq",
    "±": r"\pm",
    "×": r"\times",
    "÷": r"\div",
    "·": r"\cdot",
    "→": r"\rightarrow",
    "⇒": r"\Rightarrow",
    "⇔": r"\Leftrightarrow",
    "∈": r"\in",
    "∉": r"\notin",
    "⊂": r"\subset",
    "∪": r"\cup",
    "∩": r"\cap",
    "∂": r"\partial",
    "∇": r"\nabla",
    "°": r"^\circ",
    "²": r"^2",
    "³": r"^3",
}

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "what", "which", "who", "when", "where",
    "why", "how", "all", "any", "both", "each", "more", "most", "other", "some",
    "such", "only", "own", "same", "than", "too", "very", "can", "will", "just",
    "should", "now", "find", "value", "following", "given", "below", "above",
    "option", "options", "correct", "statement", "statements", "question",
    "calculate", "determine", "choose", "select", "then", "into", "about",
    "over", "under", "between", "after", "before", "also", "one", "two", "three",
    "four", "five", "six", "let", "if", "its", "their", "them", "they", "you",
    "your", "does", "did", "done", "being", "been", "is", "in", "on", "at", "of",
    "to", "by", "as", "an", "or", "be", "no", "so", "up", "out",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("fokused-builder")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class MarkingStep:
    question_id: str
    step_number: int
    step_text: str
    marks_allocated: float = 0.0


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
    year: int = 0
    marks: int = 4
    qtype: str = "MCQ"
    concept_name: str = ""
    concept_cluster_id: str = ""
    repeat_count: int = 1
    years_asked: str = "[]"
    marking_steps: list[MarkingStep] = field(default_factory=list)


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
# Utilities
# ---------------------------------------------------------------------------

from concurrent.futures import ThreadPoolExecutor, as_completed
import time

def make_http_session(retries: int = 3, backoff: float = 1.5) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    retry = Retry(
        total=retries,
        backoff_factor=backoff,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


CBSE_REQUEST_TIMEOUT = (8, 15)          # Strict 15s HTTP read timeout for cbse.gov.in
CBSE_STREAM_DEADLINE_SEC = 15.0         # Hard wall-clock cap per PDF/ZIP download
CBSE_PDF_MAX_BYTES = 15 * 1024 * 1024   # Skip corrupted/huge PDFs & ZIPs > 15 MB
CBSE_PDF_PARSE_TIMEOUT_SEC = 25.0       # Per-PDF MuPDF parsing time limit
CBSE_BOARD_MIN_YEAR = 2019              # Focus Board QP/MS on 2019–2026 syllabus
CBSE_MS_TIME_BUDGET_SEC = 20 * 60       # Hard 20-minute budget on CBSE Marking Schemes
CBSE_QP_TIME_BUDGET_SEC = 25 * 60       # Hard 25-minute budget on CBSE Board Question Papers
CBSE_DOWNLOAD_WORKERS = 6               # Concurrent PDF/ZIP downloads

# v2.3.1 strict data-purity regexes & canonical syllabus references
DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
GLYPH_BOX_RUN_RE = re.compile(r"[■□\ufffd]{3,}")
KRUTI_DEV_RE = re.compile(r"(?:;fn\s*o\\?`?Uk|ds\s+fcUnq|js\[kk|rFkk|djrh|o\s+ml\s+mRdsUærk,sa)", re.I)
FOOTER_JUNK_RE = re.compile(
    r"(?:\bP\.?\s*T\.?\s*O\.?\b|~~\{\}|\b\d{4}-\d{1,2}\b|\b\d{1,3}\([A-Z]\)/\d{1,2}\b|\b\d{1,3}/\d{1,2}/\d{1,2}\b|\b\d{1,2}\s*\*)",
    re.I,
)
SECTION_HEADER_RE = re.compile(r"(?:^|\n|\s)(?:SECTION\s+[A-D]|खण्ड\s*[क-घ])\b", re.I)
FIGURE_REF_RE = re.compile(
    r"\b(?:figure|fig\.?|diagram|graph|circuit|shown|given\s+below|adjacent|ray\s+diagram)\b",
    re.I,
)
GENERIC_CHAPTER_RE = re.compile(
    r"^(?:general|misc(?:ellaneous)?|unknown|none|null|n/a|biology|physics|chemistry|mathematics|science|social science|english)"
    r"(?:\s*\([^)]*\))?$",
    re.I,
)
CHAPTER_PREFIX_RE = re.compile(r"^(?:chapter|unit|ch\.?)\s*\d+\s*[:.\-–]\s*", re.I)
MULTI_Q_NUM_RE = re.compile(r"(?:^|\s)\d{1,2}\.\s+[A-Z]")

MAX_QUESTION_LEN = 1800

# Explicit alias map -> NCERT/NTA canonical chapter names (subject-locked)
CANONICAL_CHAPTER_ALIASES: dict[str, tuple[str, str]] = {
    # Mathematics
    "limits": ("Mathematics", "Limits, Continuity & Differentiability"),
    "limits, continuity and derivability": ("Mathematics", "Limits, Continuity & Differentiability"),
    "limits and continuity": ("Mathematics", "Limits, Continuity & Differentiability"),
    "continuity and differentiability": ("Mathematics", "Limits, Continuity & Differentiability"),
    "differentiation": ("Mathematics", "Limits, Continuity & Differentiability"),
    "definite integration": ("Mathematics", "Integral Calculus"),
    "indefinite integration": ("Mathematics", "Integral Calculus"),
    "integrals": ("Mathematics", "Integral Calculus"),
    "definite integrals": ("Mathematics", "Integral Calculus"),
    "application of integrals": ("Mathematics", "Integral Calculus"),
    "matrix and determinant": ("Mathematics", "Matrices & Determinants"),
    "matrices and determinants": ("Mathematics", "Matrices & Determinants"),
    "matrices": ("Mathematics", "Matrices & Determinants"),
    "determinants": ("Mathematics", "Matrices & Determinants"),
    "differential equation": ("Mathematics", "Differential Equations"),
    "differential equations": ("Mathematics", "Differential Equations"),
    "vector algebra": ("Mathematics", "Vectors & 3D Geometry"),
    "three dimensional geometry": ("Mathematics", "Vectors & 3D Geometry"),
    "vectors and 3d": ("Mathematics", "Vectors & 3D Geometry"),
    "probability": ("Mathematics", "Probability & Statistics"),
    "statistics": ("Mathematics", "Probability & Statistics"),
    "complex numbers": ("Mathematics", "Complex Numbers & Quadratic Equations"),
    "quadratic equations": ("Mathematics", "Complex Numbers & Quadratic Equations"),
    "sequences and series": ("Mathematics", "Sequences & Series"),
    "permutations and combinations": ("Mathematics", "Permutations & Combinations"),
    "binomial theorem": ("Mathematics", "Binomial Theorem"),
    "straight lines": ("Mathematics", "Coordinate Geometry"),
    "circles": ("Mathematics", "Coordinate Geometry"),
    "conic sections": ("Mathematics", "Coordinate Geometry"),
    "trigonometric functions": ("Mathematics", "Trigonometry"),
    "inverse trigonometric functions": ("Mathematics", "Trigonometry"),
    # Physics
    "ray optics": ("Physics", "Ray Optics & Optical Instruments"),
    "ray optics and optical instruments": ("Physics", "Ray Optics & Optical Instruments"),
    "wave optics": ("Physics", "Wave Optics"),
    "optics": ("Physics", "Ray Optics & Optical Instruments"),
    "electrostatics": ("Physics", "Electrostatics"),
    "electric charges and fields": ("Physics", "Electrostatics"),
    "electrostatic potential and capacitance": ("Physics", "Electrostatics"),
    "current electricity": ("Physics", "Current Electricity"),
    "moving charges and magnetism": ("Physics", "Magnetism & Moving Charges"),
    "magnetism and matter": ("Physics", "Magnetism & Moving Charges"),
    "electromagnetic induction": ("Physics", "EMI & Alternating Current"),
    "alternating current": ("Physics", "EMI & Alternating Current"),
    "electromagnetic waves": ("Physics", "Electromagnetic Waves"),
    "dual nature of radiation and matter": ("Physics", "Modern Physics"),
    "atoms": ("Physics", "Modern Physics"),
    "nuclei": ("Physics", "Modern Physics"),
    "semiconductor electronics": ("Physics", "Semiconductors & Logic Gates"),
    "thermodynamics": ("Physics", "Thermodynamics & KTG"),
    "kinetic theory": ("Physics", "Thermodynamics & KTG"),
    "laws of motion": ("Physics", "Laws of Motion"),
    "work energy and power": ("Physics", "Work, Energy & Power"),
    "gravitation": ("Physics", "Gravitation"),
    "rotational motion": ("Physics", "Rotational Motion"),
    "oscillations": ("Physics", "Oscillations & Waves"),
    "waves": ("Physics", "Oscillations & Waves"),
    # Chemistry
    "chemical bonding": ("Chemistry", "Chemical Bonding & Molecular Structure"),
    "chemical bonding and molecular structure": ("Chemistry", "Chemical Bonding & Molecular Structure"),
    "chemical kinetics": ("Chemistry", "Chemical Kinetics"),
    "electrochemistry": ("Chemistry", "Electrochemistry"),
    "solutions": ("Chemistry", "Solutions"),
    "equilibrium": ("Chemistry", "Equilibrium"),
    "chemical thermodynamics": ("Chemistry", "Chemical Thermodynamics"),
    "coordination compounds": ("Chemistry", "Coordination Compounds"),
    "d and f block elements": ("Chemistry", "d- & f-Block Elements"),
    "p block elements": ("Chemistry", "p-Block Elements"),
    "aldehydes ketones and carboxylic acids": ("Chemistry", "Carbonyl Compounds"),
    "haloalkanes and haloarenes": ("Chemistry", "Haloalkanes & Haloarenes"),
    "alcohols phenols and ethers": ("Chemistry", "Alcohols, Phenols & Ethers"),
    "amines": ("Chemistry", "Amines"),
    "biomolecules": ("Chemistry", "Biomolecules"),
    # Biology
    "animal kingdom": ("Biology", "Animal Kingdom"),
    "plant kingdom": ("Biology", "Plant Kingdom"),
    "biological classification": ("Biology", "Biological Classification"),
    "cell the unit of life": ("Biology", "Cell Biology"),
    "cell cycle and cell division": ("Biology", "Cell Cycle & Division"),
    "molecular basis of inheritance": ("Biology", "Molecular Basis of Inheritance"),
    "principles of inheritance and variation": ("Biology", "Principles of Inheritance"),
    "human reproduction": ("Biology", "Human Reproduction"),
    "reproductive health": ("Biology", "Reproductive Health"),
    "photosynthesis in higher plants": ("Biology", "Photosynthesis"),
    "respiration in plants": ("Biology", "Respiration in Plants"),
    "biotechnology principles and processes": ("Biology", "Biotechnology"),
    "biotechnology and its applications": ("Biology", "Biotechnology"),
    "ecosystems": ("Biology", "Ecology & Ecosystems"),
    "biodiversity and conservation": ("Biology", "Biodiversity & Conservation"),
}

# Canonical chapters + 10–15 signature concepts for BAAI/bge-small-en-v1.5 fallback classification
CANONICAL_CHAPTER_CONCEPTS: dict[str, dict[str, str]] = {
    "Physics": {
        "Electrostatics": "coulomb law electric dipole gauss law electric flux capacitor dielectric parallel plate potential energy point charge field intensity",
        "Current Electricity": "kirchhoff rule wheatstone bridge meter bridge ohm law drift velocity resistivity potentiometer internal resistance emf resistor network",
        "Magnetism & Moving Charges": "biot savart law ampere circuital law lorentz force cyclotron solenoid toroid moving coil galvanometer magnetic dipole susceptibility",
        "EMI & Alternating Current": "faraday law lenz law self inductance mutual inductance motional emf lcr circuit resonance impedance power factor transformer eddy current",
        "Ray Optics & Optical Instruments": "snell law refraction convex lens concave mirror focal length prism critical angle total internal reflection lens maker microscope telescope",
        "Wave Optics": "young double slit interference diffraction huygens principle fringe width polarization brewster law coherent sources single slit resolving power",
        "Modern Physics": "photoelectric effect work function threshold frequency de broglie wavelength bohr model hydrogen spectrum nuclear binding energy radioactivity half life alpha beta",
        "Semiconductors & Logic Gates": "pn junction diode zener diode rectifier transistor amplifier logic gate nand nor xor boolean band gap intrinsic extrinsic",
        "Thermodynamics & KTG": "carnot engine adiabatic isothermal isobaric entropy internal energy first law thermodynamics specific heat ideal gas rms speed mean free path",
        "Laws of Motion": "newton laws friction free body diagram pulley tension banked road centripetal force pseudo force impulse momentum conservation",
        "Work, Energy & Power": "work energy theorem kinetic energy potential energy conservative force spring constant elastic collision inelastic collision power",
        "Rotational Motion": "moment of inertia parallel axis theorem torque angular momentum rolling motion radius of gyration center of mass pure rolling",
        "Gravitation": "kepler law escape velocity orbital velocity gravitational potential satellite acceleration due to gravity binding energy",
        "Oscillations & Waves": "simple harmonic motion pendulum spring mass system standing wave organ pipe beats doppler effect wave velocity resonance",
    },
    "Chemistry": {
        "Chemical Bonding & Molecular Structure": "hybridization vsepr theory molecular orbital bond order dipole moment hydrogen bonding sigma pi bond resonance lattice energy",
        "Equilibrium": "le chatelier principle buffer solution henderson equation solubility product ksp kp kc conjugate acid base degree of dissociation ph",
        "Chemical Thermodynamics": "enthalpy change hess law gibbs free energy entropy spontaneous reaction calorimetry internal energy born haber cycle standard enthalpy",
        "Electrochemistry": "nernst equation faraday electrolysis molar conductance kohlrausch law standard electrode potential emf galvanic cell salt bridge fuel cell",
        "Chemical Kinetics": "rate constant order of reaction first order half life arrhenius equation activation energy molecularity zero order rate law",
        "Solutions": "raoult law ideal solution non ideal azeotrope osmotic pressure vant hoff factor boiling point elevation freezing point depression molarity molality",
        "Coordination Compounds": "crystal field theory ligand chelate coordination number werner theory isomerism spectrochemical series magnetic moment hybridization",
        "d- & f-Block Elements": "lanthanoid contraction actinoid oxidation state potassium permanganate dichromate catalytic property colored ion interstitial compound",
        "p-Block Elements": "halogen interhalogen noble gas xenon fluoride oxyacid phosphorous sulphur nitrogen oxide disproportionation allotrope",
        "Carbonyl Compounds": "aldol condensation cannizzaro reaction tollens reagent fehling test nucleophilic addition ketone aldehyde carboxylic acid esterification",
        "Haloalkanes & Haloarenes": "sn1 sn2 mechanism nucleophilic substitution elimination zaitsev markovnikov chiral optical activity grignard reagent aryl halide",
        "Alcohols, Phenols & Ethers": "reimer tiemann kolbe reaction lucas test dehydration ether williamson synthesis phenol acidity esterification",
        "Amines": "gabriel phthalimide hoffmann bromamide carbylamine diazonium salt basicity order hinsberg reagent coupling reaction aniline",
        "Biomolecules": "glucose mutarotation amino acid zwitterion peptide bond protein denaturation enzyme dna rna nucleotide vitamin glycosidic linkage",
    },
    "Mathematics": {
        "Limits, Continuity & Differentiability": "limit l hospital continuity differentiability chain rule mean value theorem rolle theorem derivative implicit function logarithmic differentiation",
        "Integral Calculus": "indefinite integral definite integral integration by parts partial fraction king property area under curve leibniz rule substitution",
        "Differential Equations": "ordinary differential equation integrating factor homogeneous equation variable separable order degree linear differential equation",
        "Matrices & Determinants": "matrix inverse adjoint determinant cramer rule eigenvalue rank singular matrix symmetric skew symmetric system of linear equations",
        "Vectors & 3D Geometry": "dot product cross product scalar triple product direction cosine skew lines shortest distance plane equation vector projection",
        "Probability & Statistics": "bayes theorem conditional probability binomial distribution random variable variance standard deviation mean median expectation independent events",
        "Complex Numbers & Quadratic Equations": "argand plane modulus argument de moivre theorem cube root unity discriminant vieta relation quadratic roots conjugate",
        "Sequences & Series": "arithmetic progression geometric progression harmonic progression telescoping sum sigma notation am gm inequality nth term",
        "Permutations & Combinations": "factorial combination permutation circular arrangement derangement multinomial theorem identical objects distribution",
        "Binomial Theorem": "binomial coefficient general term middle term multinomial expansion remainder divisibility pascal triangle independent term",
        "Coordinate Geometry": "straight line slope circle tangent chord parabola focus directrix ellipse eccentricity hyperbola asymptote focal chord",
        "Trigonometry": "trigonometric identity compound angle general solution inverse trigonometric principal value sin cos tan domain range",
    },
    "Biology": {
        "Animal Kingdom": "porifera cnidaria platyhelminthes annelida arthropoda mollusca echinodermata chordata coelom symmetry notochord mammalia aves",
        "Plant Kingdom": "algae bryophyte pteridophyte gymnosperm angiosperm alternation of generations sporophyte gametophyte chlorophyceae rhodophyceae",
        "Biological Classification": "monera protista fungi plantae animalia virus viroid prion lichen archaebacteria cyanobacterium mycoplasma basidiomycetes",
        "Cell Biology": "mitochondria ribosome golgi apparatus endoplasmic reticulum lysosome chloroplast cell wall plasma membrane fluid mosaic nucleolus",
        "Cell Cycle & Division": "mitosis meiosis prophase metaphase anaphase telophase crossing over synapsis pachytene checkpoint interphase",
        "Principles of Inheritance": "mendel law dominance segregation independent assortment linkage recombination pedigree haemophilia down syndrome pleiotropy",
        "Molecular Basis of Inheritance": "dna replication transcription translation genetic code lac operon central dogma histone nucleosome polymerase ribosome",
        "Human Reproduction": "spermatogenesis oogenesis menstrual cycle ovulation fertilization implantation placenta corpus luteum blastocyst LH FSH",
        "Reproductive Health": "contraception iud mtp ivf zift gift amniocentesis sexually transmitted infection sterilization vasectomy tubectomy",
        "Photosynthesis": "calvin cycle rubisco photosystem ii photophosphorylation c3 c4 pathway kranz anatomy photorespiration light reaction",
        "Respiration in Plants": "glycolysis krebs cycle electron transport chain oxidative phosphorylation respiratory quotient fermentation atp synthase",
        "Biotechnology": "restriction enzyme plasmid pcr gel electrophoresis recombinant dna bt toxin agrobacterium vector selectable marker insulin",
        "Ecology & Ecosystems": "trophic level food web ecological pyramid energy flow productivity decomposition nutrient cycle keystone species niche",
        "Biodiversity & Conservation": "species richness hotspot endemic in situ ex situ biosphere reserve national park extinction red data book",
    },
    "Science": {
        "Chemical Reactions & Equations": "balancing equation oxidation reduction exothermic endothermic precipitation decomposition displacement corrosion rancidity",
        "Acids, Bases & Salts": "ph scale neutralization indicator baking soda washing soda plaster of paris bleaching powder alkali litmus",
        "Metals & Non-Metals": "reactivity series ionic bond roasting calcination thermit galvanization ore metallurgy corrosion amphoteric",
        "Carbon & Its Compounds": "covalent bond homologous series functional group ethanol ethanoic acid esterification saponification micelle soap detergent isomer",
        "Life Processes": "photosynthesis nutrition respiration alveoli nephron excretion xylem phloem heart double circulation peristalsis",
        "Control & Coordination": "neuron synapse reflex arc cerebrum cerebellum auxin gibberellin cytokinin hormone insulin adrenaline pituitary",
        "How do Organisms Reproduce": "binary fission budding spore regeneration vegetative propagation pollination fertilization placenta menstruation contraception",
        "Heredity": "mendel monohybrid dihybrid dominant recessive genotype phenotype sex determination chromosomes allele",
        "Light — Reflection & Refraction": "concave mirror convex lens refractive index snell law focal length magnification power lens mirror formula",
        "Human Eye & Colourful World": "myopia hypermetropia presbyopia prism dispersion scattering tyndall effect atmospheric refraction spectrum",
        "Electricity": "ohm law resistance resistivity series parallel joule heating power kwh circuit ammeter voltmeter",
        "Magnetic Effects of Electric Current": "magnetic field lines right hand thumb rule solenoid electromagnet fleming left hand domestic circuit fuse earthing",
        "Our Environment": "food chain trophic level ten percent law biomagnification ozone layer biodegradable ecosystem",
    },
    "Social Science": {
        "Nationalism in Europe & India": "french revolution napoleon giuseppe mazzini non cooperation civil disobedience salt march gandhi satyagraha khilafat",
        "Print Culture & Global World": "gutenberg printing press vernacular press silk route great depression indentured labour bretton woods",
        "Resources & Agriculture": "alluvial soil black soil soil erosion biodiversity kharif rabi cropping pattern tea coffee wheat rice",
        "Minerals, Energy & Manufacturing": "iron ore coal petroleum non conventional energy textile steel plant industrial pollution",
        "Power Sharing & Federalism": "belgium sri lanka majoritarianism decentralization panchayati raj union list state list concurrent list coalition",
        "Political Parties & Democracy": "multi party system election commission secularism caste gender outcomes of democracy accountability",
        "Development, Sectors & Money": "gdp per capita hdi primary secondary tertiary sector organized unorganized credit reserve bank collateral self help group",
        "Globalisation & Indian Economy": "mnc foreign trade liberalization wto outsourcing privatization foreign investment",
    },
    "Economics": {
        "National Income & Accounting": "gdp gnp nnp factor cost market price value added income method expenditure method nominal real gdp",
        "Money & Banking": "money supply m1 commercial bank credit creation repo rate reverse repo crr slr rbi central bank",
        "Income & Employment": "aggregate demand aggregate supply mpc mps investment multiplier autonomous consumption deflationary inflationary gap",
        "Government Budget": "revenue deficit fiscal deficit primary deficit direct tax indirect tax capital expenditure disinvestment",
        "Balance of Payments & Forex": "current account capital account exchange rate depreciation appreciation managed floating deficit surplus",
        "Indian Economy Development": "five year plan green revolution lpg reforms 1991 liberalization privatization globalization human capital rural development",
    },
    "Accountancy": {
        "Partnership Fundamentals & Goodwill": "profit sharing ratio interest on capital interest on drawings super profit average profit capitalization goodwill",
        "Reconstitution & Dissolution": "admission retirement death sacrificing ratio gaining ratio revaluation account realization account",
        "Share Capital & Debentures": "equity share preference share forfeiture reissue securities premium debenture collateral redemption",
        "Financial Statement Analysis": "balance sheet ratio analysis current ratio quick ratio debt equity solvency turnover cash flow operating financing",
    },
    "Business Studies": {
        "Principles & Nature of Management": "henri fayol taylor scientific management unity of command scalar chain planning organizing staffing directing controlling",
        "Business Environment & Planning": "pestle liberalization privatization policy objective strategy procedure budget rule",
        "Organising, Staffing & Directing": "delegation decentralization recruitment selection training maslow hierarchy leadership motivation communication",
        "Financial Management & Markets": "capital structure working capital dividend decision sebi stock exchange money market treasury bill",
        "Marketing & Consumer Protection": "marketing mix product price place promotion branding packaging labeling consumer rights redressal",
    },
    "Informatics Practices": {
        "Pandas DataFrames & Series": "pandas series dataframe loc iloc groupby merge concat fillna dropna csv matplotlib plot",
        "SQL & Database Queries": "select where group by having order by join aggregate count sum avg mysql primary key foreign key",
        "Computer Networks & Societal Impacts": "lan wan man topology router switch gateway protocol tcp ip cybersecurity digital footprint plagiarism e waste",
    },
    "Computer Science": {
        "Python & Data Structures": "python list tuple dictionary recursion stack queue file handling pickle csv exception handling",
        "Computer Networks": "packet switching bandwidth ip address dns http ftp firewall topology transmission media",
        "Database Management & SQL": "rdbms normalization primary key foreign key candidate key sql join group by having python mysql connector",
    },
    "English": {
        "Reading Comprehension": "passage inference tone vocabulary central idea summary heading",
        "Writing Skills": "formal letter notice invitation article report job application editorial",
        "Literature & Poetry": "theme character sketch poetic device metaphor irony narrator extract",
    },
}

_CHAPTER_EMBED_CACHE: dict[str, tuple[list[str], np.ndarray]] = {}

NTA_PORTAL_URL = "https://nta.gov.in/downloads/"
NTA_REQUEST_TIMEOUT = (8, 15)           # Strict (connect, read) HTTP timeout
NTA_STREAM_DEADLINE_SEC = 25.0          # Hard wall-clock cap per NTA PDF download
NTA_PDF_MAX_BYTES = 25 * 1024 * 1024    # Skip corrupted/huge PDFs > 25 MB
NTA_PDF_PARSE_TIMEOUT_SEC = 25.0        # Per-PDF MuPDF parse deadline
NTA_TIME_BUDGET_SEC = 45 * 60           # Hard 45-minute total NTA stage budget per pack
NTA_DOWNLOAD_WORKERS = 6                # Concurrent NTA PDF downloads
NTA_MIN_YEAR = 2019
NTA_MAX_YEAR = 2026
NTA_CROP_DPI = 165                      # 150–180 DPI WebP diagram/math auto-crop

# Explicit NEET data-quality blocklist (never ingest NEET-PG or synthetic datasets)
FORBIDDEN_NEET_REPOS = {
    "medmcqa",
    "openlifescienceai/medmcqa",
    "169pi/exambench",
}

_THREAD_LOCAL = threading.local()


def get_thread_session(retries: int = 1, backoff: float = 0.4) -> requests.Session:
    """Thread-local requests.Session so worker pools never share mutable socket state."""
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = make_http_session(retries=retries, backoff=backoff)
        _THREAD_LOCAL.session = sess
    return sess


def slugify(text: str, max_len: int = 32) -> str:
    value = re.sub(r"[^a-z0-9]+", "_", (text or "general").lower()).strip("_")
    return (value[:max_len].strip("_")) or "general"


def stable_id(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]
    return f"{slugify(prefix, 16)}_{digest}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_whitespace(text: str) -> str:
    text = re.sub(r"\r\n?", "\n", str(text or ""))
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_latex(text: str) -> str:
    """Wrap isolated unicode math expressions into inline $...$ LaTeX."""
    text = clean_whitespace(text)
    if not text:
        return ""

    # Already has LaTeX delimiters: leave mostly intact
    has_latex = "$" in text or r"\(" in text or r"\[" in text

    # Convert inline \(...\) -> $...$ and \[...\] -> $...$ for consistency
    text = re.sub(r"\\\((.+?)\\\)", lambda m: f"${m.group(1).strip()}$", text, flags=re.S)
    text = re.sub(r"\\\[(.+?)\\\]", lambda m: f"${m.group(1).strip()}$", text, flags=re.S)

    if has_latex:
        return text

    # Convert simple unicode symbols inside math tokens
    def replace_symbols(match: re.Match[str]) -> str:
        token = match.group(0)
        converted = "".join(MATH_SYMBOL_MAP.get(ch, ch) for ch in token)
        return f"${converted}$" if converted != token else token

    math_chars = "".join(re.escape(k) for k in MATH_SYMBOL_MAP)
    pattern = re.compile(rf"[A-Za-z0-9_]*[{math_chars}][A-Za-z0-9_{math_chars}\^/\-\+=\(\)]*")
    return pattern.sub(replace_symbols, text)


def normalize_subject(raw: str, exam: str) -> str:
    s = clean_whitespace(raw).lower()
    if not s:
        return "General"
    mapping = {
        "phy": "Physics",
        "physics": "Physics",
        "chem": "Chemistry",
        "chemistry": "Chemistry",
        "math": "Mathematics",
        "maths": "Mathematics",
        "mathematics": "Mathematics",
        "bio": "Biology",
        "biology": "Biology",
        "botany": "Biology",
        "zoology": "Biology",
        "sci": "Science",
        "science": "Science",
        "social": "Social Science",
        "english": "English",
        "computer": "Computer Science",
        "informatics": "Informatics Practices",
        "economics": "Economics",
        "account": "Accountancy",
        "business": "Business Studies",
    }
    for key, val in mapping.items():
        if key in s:
            return val
    return s.title() if len(s) <= 40 else ("Science" if exam.startswith("cbse") else "General")


def _strip_footer_and_garbage(text: str) -> str:
    """Remove Kruti Dev Hindi gibberish, CBSE page-turn footers (P.T.O., paper codes) & symbol boxes."""
    if not text:
        return ""
    s = str(text).replace("\r\n", "\n").replace("\r", "\n")
    s = KRUTI_DEV_RE.sub(" ", s)
    s = FOOTER_JUNK_RE.sub(" ", s)
    s = re.sub(r"^\s*[1-6]\s*$", "", s, flags=re.M)
    s = re.sub(r"([A-Za-z])\s*\n\s*→\s*\n?", r"$\vec{\1}$ ", s)
    s = re.sub(r"[□\ufffd]+(?=\s*\d)", "°", s)
    s = re.sub(r"[□\ufffd]+(?=\s*[A-Z]{2,3})", "∠", s)
    s = re.sub(r"√\{([^{}]+)\}", r"$\\sqrt{\1}$", s)
    s = re.sub(r"([A-Za-z]_\d)(on|at|in|of|is|to|by|for|and)\b", r"\1 \2", s, flags=re.I)
    # Strip lines dominated by missing-glyph boxes (> 5% or 3+ in a row)
    clean_lines: list[str] = []
    for ln in s.split("\n"):
        if GLYPH_BOX_RUN_RE.search(ln):
            continue
        if len(ln) >= 6:
            bad = sum(1 for ch in ln if ch in "■□\ufffd")
            if (bad / len(ln)) > 0.05:
                continue
        clean_lines.append(ln)
    s = "\n".join(clean_lines)
    # Reflow broken PDF mid-sentence line wraps (keep (a), (b), (i), (ii), OR)
    s = re.sub(r"([^\n.?!:;])\n(?![ \t]*(?:\([a-zivx]+\)|\d+[.)]|OR\b))", r"\1 ", s, flags=re.I)
    return clean_whitespace(s)


def _is_clean_question(rec: QuestionRecord) -> bool:
    """Hard v2.3.1 quality gate applied to every record before clustering/packaging."""
    txt = rec.question_text or ""
    subj = (rec.subject or "").lower()
    if len(txt.strip()) < 10:
        return False
    # 1. Strict English-only (except explicit Hindi subject)
    if "hindi" not in subj and DEVANAGARI_RE.search(txt):
        return False
    # 2. Missing-glyph box purge
    if GLYPH_BOX_RUN_RE.search(txt):
        return False
    bad_cnt = sum(1 for ch in txt if ch in "■□\ufffd")
    if (bad_cnt / max(len(txt), 1)) > 0.05:
        return False
    # 3. Multi-page merged dump purge
    if len(txt) > MAX_QUESTION_LEN:
        return False
    if SECTION_HEADER_RE.search(txt) or "questions number" in txt.lower():
        return False
    if len(MULTI_Q_NUM_RE.findall(txt)) >= 4:
        return False
    # 4. Dead [IMAGE] placeholder with no bundled image
    if "[IMAGE]" in txt.upper() and not rec.image_url:
        return False
    return True


def _is_qr_or_margin_junk(pil_img: Image.Image, img_rect: Any | None, page_h: float) -> bool:
    """Block QR codes, barcodes, logos, and page-margin header/footer images."""
    w, h = pil_img.size
    if w < MIN_IMAGE_DIM or h < MIN_IMAGE_DIM:
        return True
    # Margin check: top 10% or bottom 12% of page
    if img_rect is not None and page_h > 0:
        if img_rect.y0 < page_h * 0.10 or img_rect.y1 > page_h * 0.88:
            return True
    # Square QR code detector (OpenCV if present, else high-frequency B&W pixel density heuristic)
    ratio = w / float(max(h, 1))
    if 0.85 <= ratio <= 1.15:
        try:
            gray = pil_img.convert("L")
            if max(gray.size) > 512:
                gray = gray.copy()
                gray.thumbnail((512, 512))
            arr = np.asarray(gray)
            try:
                import cv2  # type: ignore
                found, _ = cv2.QRCodeDetector().detect(arr)
                if found:
                    return True
            except Exception:
                pass
            bw_frac = float(np.mean((arr < 55) | (arr > 205)))
            if bw_frac > 0.82:
                binary = (arr < 128).astype(np.int8)
                row_trans = float(np.mean(np.abs(np.diff(binary, axis=1))))
                col_trans = float(np.mean(np.abs(np.diff(binary, axis=0))))
                if row_trans > 0.10 and col_trans > 0.10:
                    return True
        except Exception:
            pass
    return False


def normalize_chapter(raw: str, subject: str = "") -> str:
    """Strip 'Chapter X:' prefixes and map known aliases strictly to canonical NCERT/NTA chapters."""
    s = clean_whitespace(raw)
    s = CHAPTER_PREFIX_RE.sub("", s).strip()
    if not s or GENERIC_CHAPTER_RE.match(s):
        return "General"
    low = re.sub(r"[^a-z0-9, ]+", " ", s.lower()).strip()
    low = re.sub(r"\s+", " ", low)
    if low in CANONICAL_CHAPTER_ALIASES:
        canon_subj, canon_ch = CANONICAL_CHAPTER_ALIASES[low]
        # Respect strict subject locking when caller specified subject
        if not subject or subject == canon_subj or subject == "General":
            return canon_ch
    return s[:120]


def extract_year(value: Any, fallback: int = 0) -> int:
    if isinstance(value, int) and 1990 <= value <= 2035:
        return value
    m = re.search(r"\b(199\d|20[0-3]\d)\b", str(value or ""))
    return int(m.group(1)) if m else fallback


def parse_options(raw: Any) -> dict[str, str]:
    if not raw:
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            key = str(k).strip().upper().rstrip(").:")
            val = normalize_latex(v.get("text", "") if isinstance(v, dict) else str(v))
            if key and val:
                out[key] = val
    elif isinstance(raw, list):
        labels = ["A", "B", "C", "D", "E", "F"]
        for i, item in enumerate(raw):
            label = labels[i] if i < len(labels) else str(i + 1)
            val = normalize_latex(item.get("text", "") if isinstance(item, dict) else str(item))
            if val:
                out[label] = val
    return out


def parse_solution_steps(question_id: str, solution_text: str, total_marks: int = 0) -> list[MarkingStep]:
    text = normalize_latex(solution_text)
    if not text:
        return []
    # Split on explicit step markers or double newlines
    parts = re.split(r"(?:\n\s*(?:Step\s*\d+[:.)\-]?|\d+[.)])\s*|\n{2,})", text)
    parts = [p.strip() for p in parts if p and len(p.strip()) >= 8]
    if not parts:
        parts = [text]
    per_step = round(total_marks / len(parts), 2) if total_marks > 0 else 0.0
    return [
        MarkingStep(
            question_id=question_id,
            step_number=idx + 1,
            step_text=chunk,
            marks_allocated=per_step,
        )
        for idx, chunk in enumerate(parts)
    ]


# ---------------------------------------------------------------------------
# Lightweight CPU OCR (RapidOCR / ONNX Runtime)
# ---------------------------------------------------------------------------

_OCR_ENGINE: Any = None
_OCR_TRIED = False


def get_ocr_engine() -> Any:
    """Lazy-init RapidOCR on CPU so image-only NEET / scanned PDF questions get text."""
    global _OCR_ENGINE, _OCR_TRIED
    if _OCR_TRIED:
        return _OCR_ENGINE
    _OCR_TRIED = True
    try:
        from rapidocr_onnxruntime import RapidOCR
        _OCR_ENGINE = RapidOCR()
        log.info("Initialized RapidOCR (ONNX Runtime CPU) for image-only question recovery")
    except Exception as exc:
        log.warning("RapidOCR unavailable (%s) — continuing without OCR fallback", exc)
        _OCR_ENGINE = None
    return _OCR_ENGINE


def run_ocr_on_image(img: Image.Image) -> str:
    """Extract readable text from a PIL image using RapidOCR CPU inference."""
    engine = get_ocr_engine()
    if engine is None:
        return ""
    try:
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        if max(rgb.width, rgb.height) > 1600:
            rgb = rgb.copy()
            rgb.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        arr = np.asarray(rgb)
        result, _ = engine(arr)
        if not result:
            return ""
        lines: list[str] = []
        for entry in result:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                txt = str(entry[1]).strip()
                conf = float(entry[2]) if len(entry) >= 3 and entry[2] is not None else 1.0
                if txt and conf >= 0.45:
                    lines.append(txt)
        return normalize_latex("\n".join(lines))
    except Exception as exc:
        log.debug("OCR failed on image: %s", exc)
        return ""


def parse_mcq_from_ocr(text: str) -> tuple[str, dict[str, str]]:
    """Best-effort split of OCR text into question stem and (A)/(B)/(C)/(D) options."""
    opt_re = re.compile(
        r"(?:^|\n|\s)\(?\s*([A-Da-d1-4])\s*[\).:]\s+(.*?)(?=(?:(?:\n|\s)\(?\s*[A-Da-d1-4]\s*[\).:]\s+)|$)",
        flags=re.S,
    )
    matches = list(opt_re.finditer(text))
    if len(matches) < 3:
        return text, {}
    num_map = {"1": "A", "2": "B", "3": "C", "4": "D"}
    labels = {num_map.get(m.group(1).upper(), m.group(1).upper()) for m in matches}
    if not {"A", "B", "C"}.issubset(labels):
        return text, {}
    stem = text[:matches[0].start()].strip()
    if len(stem) < 12:
        return text, {}
    opts: dict[str, str] = {}
    for m in matches:
        lbl = num_map.get(m.group(1).upper(), m.group(1).upper())
        val = clean_whitespace(m.group(2))
        if lbl in {"A", "B", "C", "D"} and val:
            opts[lbl] = val
    return stem, opts


def save_image_as_webp(img: Image.Image, dest_path: Path) -> bool:
    """Resize if oversized and save as compressed WebP."""
    try:
        if img.width < MIN_IMAGE_DIM or img.height < MIN_IMAGE_DIM:
            return False
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        if max(img.width, img.height) > MAX_IMAGE_DIM:
            img.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM), Image.Resampling.LANCZOS)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(dest_path, format="WEBP", quality=WEBP_QUALITY, method=4)
        return True
    except Exception as exc:
        log.debug("Failed saving WebP %s: %s", dest_path, exc)
        return False


def git_shallow_clone(repo_url: str, target_dir: Path) -> bool:
    if target_dir.exists():
        log.info("Using existing clone at %s", target_dir)
        return True
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    log.info("Cloning %s ...", repo_url)
    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", repo_url, str(target_dir)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=300,
        )
        return True
    except Exception as exc:
        log.warning("Could not clone %s: %s", repo_url, exc)
        return False


# ---------------------------------------------------------------------------
# Source 1: HostServer001/jee_mains_pyqs_data_base
# ---------------------------------------------------------------------------

class _LenientStub:
    """Stub object for unpickling custom Question/Chapter classes without external deps."""
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.__dict__["_args"] = args
        if kwargs:
            self.__dict__.update(kwargs)

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, dict):
            self.__dict__.update(state)
        elif isinstance(state, tuple) and len(state) == 2 and isinstance(state[0], dict):
            self.__dict__.update(state[0])
            if isinstance(state[1], dict):
                self.__dict__.update(state[1])


class _LenientUnpickler(pickle.Unpickler):
    """Safely unpickles DataBaseChapters caches even when original modules/deps are absent."""
    def find_class(self, module: str, name: str) -> Any:
        try:
            return super().find_class(module, name)
        except Exception:
            return type(name, (_LenientStub,), {"__module__": module})


def _strip_html_if_needed(text: str) -> str:
    if "<" in text and ">" in text:
        soup = BeautifulSoup(text, "lxml")
        return soup.get_text(" ", strip=True)
    return text


def _iter_objects(obj: Any, path_hint: str = "", depth: int = 0) -> Iterable[tuple[dict[str, Any], str]]:
    """Recursively yield question-like dicts from arbitrary JSON/pickle/object trees."""
    if depth > 14:
        return
    if isinstance(obj, dict):
        keys_lower = {str(k).lower() for k in obj.keys()}
        q_keys = {
            "question", "question_text", "question_html", "text", "content",
            "prompt", "body", "title", "q", "ques", "statement", "description", "html",
        }
        matched_key = next((k for k in obj if str(k).lower() in q_keys), None)
        if matched_key is not None:
            raw_v = obj[matched_key]
            if isinstance(raw_v, dict):
                raw_v = raw_v.get("text") or raw_v.get("en") or raw_v.get("html") or ""
            if isinstance(raw_v, str) and len(_strip_html_if_needed(raw_v).strip()) >= 12:
                # Ensure it's not merely a chapter title dict wrapping a list of questions
                child_lists = any(
                    isinstance(v, list) and v and isinstance(v[0], (dict, object))
                    for k, v in obj.items()
                    if str(k).lower() in {"questions", "pyqs", "items", "data", "problems"}
                )
                if not child_lists:
                    yield obj, path_hint
                    return
        for k, v in obj.items():
            yield from _iter_objects(v, f"{path_hint}/{k}", depth + 1)
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            yield from _iter_objects(item, path_hint, depth + 1)
    elif hasattr(obj, "__dict__"):
        d = {k: v for k, v in vars(obj).items() if not str(k).startswith("__")}
        yield from _iter_objects(d, f"{path_hint}/{obj.__class__.__name__}", depth + 1)


def _extract_flat_options(lower_map: dict[str, Any]) -> dict[str, str]:
    """Handle both nested options/choices AND flat keys (option_a..d, opt1..4, a..d)."""
    opts = parse_options(lower_map.get("options") or lower_map.get("choices") or lower_map.get("opts"))
    if opts:
        return opts
    candidates = [
        ("A", ("option_a", "opta", "optiona", "option1", "opt1", "option_1", "a", "choice_a")),
        ("B", ("option_b", "optb", "optionb", "option2", "opt2", "option_2", "b", "choice_b")),
        ("C", ("option_c", "optc", "optionc", "option3", "opt3", "option_3", "c", "choice_c")),
        ("D", ("option_d", "optd", "optiond", "option4", "opt4", "option_4", "d", "choice_d")),
    ]
    out: dict[str, str] = {}
    for letter, aliases in candidates:
        for alias in aliases:
            val = lower_map.get(alias)
            if val is not None:
                s = _strip_html_if_needed(_safe_str(val)).strip()
                if s:
                    out[letter] = normalize_latex(s)
                    break
    return out if len(out) >= 2 else {}


def _record_from_generic_dict(item: dict[str, Any], exam: str, source_tag: str, hint: str) -> QuestionRecord | None:
    lower_map = {str(k).lower(): v for k, v in item.items()}

    qtext = ""
    for key in ("question_text", "question", "question_html", "statement", "content", "prompt", "body", "text", "ques", "q", "description", "html"):
        val = lower_map.get(key)
        if isinstance(val, dict):
            val = val.get("text") or val.get("en") or val.get("html") or ""
        if isinstance(val, str):
            cleaned = _strip_html_if_needed(val)
            if len(cleaned.strip()) >= 10:
                qtext = normalize_latex(cleaned)
                break
    if not qtext:
        return None

    subject_raw = (
        lower_map.get("subject")
        or lower_map.get("subject_name")
        or hint
    )
    chapter_raw = (
        lower_map.get("chapter")
        or lower_map.get("chapter_name")
        or lower_map.get("topic")
        or (Path(hint).parent.name if "/" in hint else "General")
    )
    year = extract_year(
        lower_map.get("year")
        or lower_map.get("exam_year")
        or lower_map.get("paper")
        or lower_map.get("shift")
        or lower_map.get("date")
        or hint,
        fallback=0,
    )
    opts = _extract_flat_options(lower_map)
    if not opts:
        stem, inline_opts = _parse_mcq_from_prompt(qtext)
        if inline_opts:
            qtext = stem
            opts = inline_opts

    ans_raw = (
        lower_map.get("correct_answer")
        or lower_map.get("correctoption")
        or lower_map.get("correct_option")
        or lower_map.get("answer")
        or lower_map.get("ans")
        or lower_map.get("correct")
        or ""
    )
    correct_answer = _safe_str(ans_raw).strip()
    correct_opt = _normalize_option_letter(correct_answer)

    # All JEE Main/NEET entries default to MCQ with options when available
    qtype_raw = _safe_str(lower_map.get("type") or lower_map.get("question_type")).upper()
    qtype = "MCQ" if (opts or exam in {"jee_main", "neet_ug"} and "INT" not in qtype_raw and "NUM" not in qtype_raw) else (qtype_raw or "INTEGER")
    marks_raw = lower_map.get("marks")
    marks = int(marks_raw) if isinstance(marks_raw, (int, float)) and marks_raw > 0 else 4

    qid_raw = _safe_str(lower_map.get("id") or lower_map.get("question_id"))
    qid = stable_id(source_tag, exam, qid_raw, year, qtext)

    sol_raw = lower_map.get("solution") or lower_map.get("explanation") or ""
    if isinstance(sol_raw, dict):
        sol_raw = sol_raw.get("text") or sol_raw.get("en") or sol_raw.get("html") or ""
    sol_text = _strip_html_if_needed(_safe_str(sol_raw)).strip()
    marking_steps = parse_solution_steps(qid, sol_text, marks) if sol_text else []

    subject = normalize_subject(_safe_str(subject_raw), exam)
    chapter = normalize_chapter(_safe_str(chapter_raw))
    if chapter == "General":
        chapter = _infer_chapter_from_text(qtext, subject, "General")

    return QuestionRecord(
        id=qid,
        exam=exam,
        subject=subject,
        chapter=chapter,
        question_text=qtext,
        image_url="",
        options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
        correct_answer=correct_opt or correct_answer,
        correct_option=correct_opt,
        explanation=sol_text,
        answer_key=correct_answer or correct_opt,
        year=year,
        marks=marks,
        qtype=qtype,
        marking_steps=marking_steps,
    )


def load_hostserver_jee_main() -> list[QuestionRecord]:
    repo_dir = REPOS_DIR / "jee_mains_pyqs_data_base"
    if not git_shallow_clone("https://github.com/HostServer001/jee_mains_pyqs_data_base.git", repo_dir):
        return []

    all_files = [p for p in sorted(repo_dir.rglob("*")) if ".git" not in p.parts and p.is_file()]
    log.info("HostServer001 repo scanned: %d total files", len(all_files))
    records: list[QuestionRecord] = []

    # 1. Recursive traversal over ALL structured data files (JSON / JSONL / JS / CSV / TSV / SQLite)
    for file_path in all_files:
        suffix = file_path.suffix.lower()
        rel_hint = str(file_path.relative_to(repo_dir)).replace("\\", "/")

        try:
            if suffix == ".json":
                data = json.loads(file_path.read_text(encoding="utf-8", errors="ignore"))
                for item, h in _iter_objects(data, rel_hint):
                    rec = _record_from_generic_dict(item, "jee_main", "hs_jee", h)
                    if rec:
                        records.append(rec)
            elif suffix == ".jsonl":
                with file_path.open("r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        obj = json.loads(line)
                        for item, h in _iter_objects(obj, rel_hint):
                            rec = _record_from_generic_dict(item, "jee_main", "hs_jee", h)
                            if rec:
                                records.append(rec)
            elif suffix in {".csv", ".tsv"}:
                delim = "\t" if suffix == ".tsv" else ","
                with file_path.open("r", encoding="utf-8", errors="ignore") as f:
                    for row in csv.DictReader(f, delimiter=delim):
                        rec = _record_from_generic_dict(row, "jee_main", "hs_jee", rel_hint)
                        if rec:
                            records.append(rec)
            elif suffix in {".db", ".sqlite", ".sqlite3"}:
                conn = sqlite3.connect(f"file:{file_path}?mode=ro", uri=True)
                conn.row_factory = sqlite3.Row
                tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                for tbl in tables:
                    try:
                        for row in conn.execute(f'SELECT * FROM "{tbl}"').fetchall():
                            rec = _record_from_generic_dict(dict(row), "jee_main", "hs_jee", f"{rel_hint}/{tbl}")
                            if rec:
                                records.append(rec)
                    except sqlite3.Error:
                        continue
                conn.close()
        except Exception as exc:
            log.debug("Skipping %s in HostServer001 repo: %s", rel_hint, exc)

    # 2. Lenient pickle cache loader (handles DataBaseChapters / .pkl / extensionless caches without missing-dep failures)
    if not records:
        for pkl_path in all_files:
            name_low = pkl_path.name.lower()
            if "embed" in name_low or pkl_path.suffix.lower() in {".py", ".md", ".txt", ".css", ".js", ".png", ".jpg", ".svg", ".toml", ".yml", ".yaml"}:
                continue
            if pkl_path.suffix.lower() in {".pkl", ".pickle", ".cache", ".bin", ""} or "database" in name_low or "chapter" in name_low:
                try:
                    with pkl_path.open("rb") as f:
                        data = _LenientUnpickler(f).load()
                    for item, h in _iter_objects(data, pkl_path.name):
                        rec = _record_from_generic_dict(item, "jee_main", "hs_jee", h)
                        if rec:
                            records.append(rec)
                except Exception as exc:
                    log.debug("Lenient unpickle skip %s: %s", pkl_path.name, exc)

    # 3. Safe AST extraction from .py data files (NO importlib / NO executing repo code!)
    if not records:
        for py_path in all_files:
            if py_path.suffix.lower() != ".py":
                continue
            rel_hint = str(py_path.relative_to(repo_dir)).replace("\\", "/")
            try:
                src = py_path.read_text(encoding="utf-8", errors="ignore")
                if len(src) < 40:
                    continue
                tree = ast.parse(src, filename=rel_hint)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Dict, ast.List, ast.Tuple)):
                        # Only attempt literal_eval on top-level assignments / sizable literals
                        if isinstance(node, ast.List) and len(node.elts) < 1:
                            continue
                        try:
                            val = ast.literal_eval(node)
                        except (ValueError, SyntaxError, MemoryError, RecursionError):
                            continue
                        if isinstance(val, (dict, list, tuple)):
                            for item, h in _iter_objects(val, rel_hint):
                                rec = _record_from_generic_dict(item, "jee_main", "hs_jee", h)
                                if rec:
                                    records.append(rec)
            except Exception as exc:
                log.debug("AST skip %s in HostServer001 repo: %s", rel_hint, exc)

    # 4. Also log scanned filenames if still empty so CI logs show exact repo layout
    if not records:
        sample_names = [str(p.relative_to(repo_dir)).replace("\\", "/") for p in all_files[:35]]
        log.info("HostServer001 file sample (0 parsed): %s", sample_names)

    # 4. Also inspect zipped/compressed archives inside the repo if still empty
    if not records:
        for zpath in all_files:
            if zpath.suffix.lower() == ".zip":
                try:
                    with zipfile.ZipFile(zpath, "r") as zf:
                        for member in zf.namelist():
                            if member.lower().endswith(".json"):
                                payload = json.loads(zf.read(member).decode("utf-8", errors="ignore"))
                                for item, h in _iter_objects(payload, f"{zpath.name}/{member}"):
                                    rec = _record_from_generic_dict(item, "jee_main", "hs_jee", h)
                                    if rec:
                                        records.append(rec)
                except Exception as exc:
                    log.debug("ZIP skip %s: %s", zpath.name, exc)

    log.info("Source [HostServer001/jee_mains_pyqs_data_base] -> %d JEE Main questions", len(records))
    return records


# ---------------------------------------------------------------------------
# Source 2: Samkarya/online-exam-questions
# ---------------------------------------------------------------------------

def _classify_samkarya_exam(label: str, rel_path: str) -> str | None:
    combined = f"{label} {rel_path}".lower()
    if "neet" in combined:
        return "neet_ug"
    if "jee" in combined:
        return "jee_main"
    if "cbse" in combined and ("10" in combined or "class x" in combined):
        return "cbse_10"
    if "cbse" in combined and ("12" in combined or "class xii" in combined):
        return "cbse_12"
    return None


def load_samkarya_questions() -> list[QuestionRecord]:
    repo_dir = REPOS_DIR / "online-exam-questions"
    if not git_shallow_clone("https://github.com/Samkarya/online-exam-questions.git", repo_dir):
        return []

    candidate_files: list[tuple[str, str, Path]] = []  # (exam, label, path)
    seen_paths: set[Path] = set()

    config_path = repo_dir / "config.json"
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8", errors="ignore"))

            def walk_config(node: Any, ctx: str = "") -> None:
                if isinstance(node, dict):
                    path_val = node.get("path") or node.get("file") or node.get("url")
                    label = str(node.get("name") or node.get("title") or ctx)
                    if isinstance(path_val, str) and path_val.endswith(".json"):
                        full = (repo_dir / path_val.lstrip("/")).resolve()
                        exam = _classify_samkarya_exam(label, path_val)
                        if exam and full.exists() and full not in seen_paths:
                            seen_paths.add(full)
                            candidate_files.append((exam, label, full))
                    else:
                        for k, v in node.items():
                            if isinstance(v, str) and v.endswith(".json"):
                                full = (repo_dir / v.lstrip("/")).resolve()
                                exam = _classify_samkarya_exam(f"{ctx} {k}", v)
                                if exam and full.exists() and full not in seen_paths:
                                    seen_paths.add(full)
                                    candidate_files.append((exam, f"{ctx} {k}", full))
                            else:
                                walk_config(v, f"{ctx} {k}")
                elif isinstance(node, list):
                    for item in node:
                        walk_config(item, ctx)

            walk_config(config)
        except Exception as exc:
            log.warning("Could not parse Samkarya config.json: %s", exc)

    # Fallback scan for any JEE/NEET/CBSE json files missed by config
    for json_path in sorted(repo_dir.rglob("*.json")):
        if ".git" in json_path.parts or json_path.name == "config.json":
            continue
        resolved = json_path.resolve()
        if resolved in seen_paths:
            continue
        rel = str(json_path.relative_to(repo_dir))
        exam = _classify_samkarya_exam(json_path.stem, rel)
        if exam:
            seen_paths.add(resolved)
            candidate_files.append((exam, rel, resolved))

    records: list[QuestionRecord] = []
    for exam, label, path in candidate_files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        except Exception as exc:
            log.debug("Failed reading %s: %s", path, exc)
            continue

        year_hint = extract_year(label, extract_year(str(path), 0))
        items = payload if isinstance(payload, list) else payload.get("questions", [])
        if not isinstance(items, list):
            continue

        for item in items:
            if not isinstance(item, dict):
                continue
            qtext = normalize_latex(item.get("question") or item.get("question_text") or "")
            if len(qtext) < 8:
                continue
            opts = parse_options(item.get("options"))
            ans = item.get("correctOption") or item.get("correct_option") or item.get("correct_answer") or ""
            ans_str = str(ans).strip().upper() if isinstance(ans, str) else json.dumps(ans, ensure_ascii=False)
            subject = normalize_subject(str(item.get("subject") or ""), exam)
            chapter = normalize_chapter(str(item.get("topic") or item.get("chapter") or "General"))
            year = extract_year(item.get("year"), fallback=year_hint)
            marks = 4 if exam in {"jee_main", "neet_ug"} else 1
            qid = stable_id("samkarya", exam, label, item.get("id", ""), qtext[:100])
            sol_text = str(item.get("solution") or "")
            marking_steps = parse_solution_steps(qid, sol_text, marks)

            records.append(
                QuestionRecord(
                    id=qid,
                    exam=exam,
                    subject=subject,
                    chapter=chapter,
                    question_text=qtext,
                    image_url="",
                    options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                    correct_answer=ans_str,
                    year=year,
                    marks=marks,
                    qtype="MCQ" if opts else "SUBJECTIVE",
                    marking_steps=marking_steps,
                )
            )

    log.info("Source [Samkarya/online-exam-questions] -> %d questions across %d files", len(records), len(candidate_files))
    return records


# ---------------------------------------------------------------------------
# Source 3: Hugging Face Reja1/jee-neet-benchmark (+ RapidOCR text recovery)
#           & Kshitij-PES/NEET_Dataset (full open NEET PYQs)
# ---------------------------------------------------------------------------

def _safe_str(val: Any) -> str:
    """Safely coerce mixed-type dataset fields (None, list, dict, int, float) to strings."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, (list, dict)):
        try:
            return json.dumps(val, ensure_ascii=False)
        except Exception:
            return str(val)
    return str(val)


def _normalize_option_letter(raw: Any) -> str:
    """Extract canonical single MCQ option letter (A/B/C/D) when present."""
    txt = _safe_str(raw).strip().upper()
    if not txt:
        return ""
    num_map = {"1": "A", "2": "B", "3": "C", "4": "D"}
    if txt in num_map:
        return num_map[txt]
    if txt in {"A", "B", "C", "D"}:
        return txt
    m = re.match(r"^\(?([A-D1-4])\)?[\).:\s\-]?$", txt)
    if m:
        ch = m.group(1)
        return num_map.get(ch, ch)
    m2 = re.search(r"\b(?:OPTION|ANSWER|ANS)?\s*[\(:]?\s*([A-D])\s*[\):.]?\b", txt)
    return m2.group(1) if m2 else ""


def _parse_mcq_from_prompt(text: str) -> tuple[str, dict[str, str]]:
    """Extract (A)/(B)/(C)/(D) options embedded inside conversational prompt text."""
    return parse_mcq_from_ocr(text)


def _record_hf_image_as_webp(repo_id: str, rel_img_path: str, exam: str, tag: str) -> str:
    """Download an image referenced inside a Hugging Face dataset repo and convert to compressed WebP."""
    if not rel_img_path or not isinstance(rel_img_path, str):
        return ""
    try:
        from huggingface_hub import hf_hub_download
        local_img = hf_hub_download(repo_id=repo_id, repo_type="dataset", filename=rel_img_path.lstrip("/"))
        qid = stable_id(tag, exam, repo_id, rel_img_path)
        out_path = MEDIA_DIR / exam / f"{qid}.webp"
        if out_path.exists():
            return f"images/{qid}.webp"
        with Image.open(local_img) as pil_img:
            if save_image_as_webp(pil_img, out_path):
                return f"images/{qid}.webp"
    except Exception as exc:
        log.debug("[HF-IMG] Could not fetch %s/%s: %s", repo_id, rel_img_path, exc)
    return ""


def _iter_hf_repo_rows(repo_id: str, config_hint: str = "") -> Iterable[tuple[str, dict[str, Any]]]:
    """
    Download and parse raw .parquet / .jsonl / .json data files from a Hugging Face
    dataset repo via HfApi + hf_hub_download (bypasses datasets.load_dataset feature bugs).
    """
    import pyarrow.parquet as pq
    from huggingface_hub import HfApi, hf_hub_download

    api = HfApi()
    files = api.list_repo_files(repo_id, repo_type="dataset")
    data_files = [
        f for f in files
        if f.lower().endswith((".parquet", ".jsonl", ".json"))
        and not f.lower().endswith(("dataset_infos.json", "config.json", "readme.md"))
        and (not config_hint or config_hint.lower() in f.lower())
    ]
    log.info("[HF-RAW] %s matched %d data file(s)%s", repo_id, len(data_files), f" for '{config_hint}'" if config_hint else "")
    for rel_file in data_files:
        try:
            local_path = hf_hub_download(repo_id=repo_id, repo_type="dataset", filename=rel_file)
            low = rel_file.lower()
            if low.endswith(".parquet"):
                table = pq.read_table(local_path)
                for row in table.to_pylist():
                    if isinstance(row, dict):
                        yield rel_file, row
            elif low.endswith(".jsonl"):
                with open(local_path, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            yield rel_file, obj
            elif low.endswith(".json"):
                with open(local_path, "r", encoding="utf-8", errors="ignore") as f:
                    payload = json.load(f)
                rows = payload if isinstance(payload, list) else (
                    payload.get("data") or payload.get("questions") or payload.get("train") or []
                    if isinstance(payload, dict) else []
                )
                if isinstance(rows, list):
                    for obj in rows:
                        if isinstance(obj, dict):
                            yield rel_file, obj
        except Exception as exc:
            log.warning("[HF-RAW] Skipping %s/%s: %s", repo_id, rel_file, exc)


def load_hf_eqourse_jee_main() -> list[QuestionRecord]:
    """
    [HF-JEE] Ingest the public CC-BY-4.0 jee-main-questions mirror:
    tries soughed/jee-main-questions first, falls back to Hahho1/jee-main-questions.
    Handles all 3 configs (physics, chemistry, mathematics) via load_dataset OR raw
    HfApi/pyarrow/jsonl download fallback if load_dataset fails.
    """
    candidate_repos = ("soughed/jee-main-questions", "Hahho1/jee-main-questions")
    try:
        from datasets import load_dataset
    except Exception:
        load_dataset = None  # type: ignore[assignment]

    def _parse_row(repo_id: str, cfg: str, split_name: str, idx: int, row: dict[str, Any]) -> QuestionRecord | None:
        qtext = normalize_latex(_safe_str(row.get("question") or row.get("question_text")))
        if len(qtext) < 10:
            return None

        opts = _extract_flat_options({str(k).lower(): v for k, v in row.items()})
        if not opts:
            raw_opts = row.get("options")
            if isinstance(raw_opts, list) and raw_opts:
                opts = parse_options(raw_opts)

        raw_ans = _safe_str(row.get("answer") or row.get("correct_answer")).strip()
        qtype_raw = _safe_str(row.get("question_type")).lower()
        is_numerical = "num" in qtype_raw or "int" in qtype_raw or not opts
        correct_opt = "" if is_numerical else _normalize_option_letter(raw_ans)
        qtype = "INTEGER" if is_numerical else "MCQ"

        subject = normalize_subject(_safe_str(row.get("subject")) or cfg, "jee_main")
        topic = _safe_str(row.get("topic"))
        subtopic = _safe_str(row.get("subtopic"))
        difficulty = _safe_str(row.get("difficulty"))
        source_paper = _safe_str(row.get("source_paper"))
        year = extract_year(source_paper or _safe_str(row.get("year")), fallback=0)
        chapter = normalize_chapter(topic or subtopic or _infer_chapter_from_text(qtext, subject, "General"))

        sol_text = normalize_latex(_safe_str(row.get("solution") or row.get("explanation")))
        meta_tags = [t for t in (
            f"Subtopic: {subtopic}" if subtopic else "",
            f"Difficulty: {difficulty}" if difficulty else "",
            f"Source: {source_paper}" if source_paper else "",
        ) if t]
        if meta_tags:
            sol_text = f"{sol_text}\n({' | '.join(meta_tags)})".strip() if sol_text else f"({' | '.join(meta_tags)})"

        qid = stable_id("hf_jeemain_mirror", cfg, split_name, source_paper, idx, qtext[:120])
        marking_steps = parse_solution_steps(qid, sol_text, 4) if sol_text else []

        image_rel = ""
        q_imgs = row.get("question_images")
        if isinstance(q_imgs, str) and q_imgs.strip():
            q_imgs = [q_imgs.strip()]
        if isinstance(q_imgs, list) and q_imgs:
            first_img = q_imgs[0]
            if isinstance(first_img, Image.Image):
                out_p = MEDIA_DIR / "jee_main" / f"{qid}.webp"
                if save_image_as_webp(first_img, out_p):
                    image_rel = f"images/{qid}.webp"
            elif isinstance(first_img, str):
                cand_list = [first_img] if "/" in first_img else [f"{cfg}/{first_img}", f"images/{first_img}", f"{cfg}/images/{first_img}"]
                for cand in cand_list:
                    image_rel = _record_hf_image_as_webp(repo_id, cand, "jee_main", "jeem_q")
                    if image_rel:
                        break

        if not image_rel:
            s_imgs = row.get("solution_images")
            if isinstance(s_imgs, str) and s_imgs.strip():
                s_imgs = [s_imgs.strip()]
            if isinstance(s_imgs, list) and s_imgs:
                first_s = s_imgs[0]
                if isinstance(first_s, str):
                    for cand_s in ([first_s] if "/" in first_s else [f"{cfg}/{first_s}", f"images/{first_s}", f"{cfg}/images/{first_s}"]):
                        image_rel = _record_hf_image_as_webp(repo_id, cand_s, "jee_main", "jeem_s")
                        if image_rel:
                            break

        return QuestionRecord(
            id=qid,
            exam="jee_main",
            subject=subject,
            chapter=chapter,
            question_text=qtext,
            image_url=image_rel,
            options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
            correct_answer=correct_opt or raw_ans,
            correct_option=correct_opt,
            explanation=clean_whitespace(sol_text),
            answer_key=raw_ans or correct_opt,
            year=year,
            marks=4,
            qtype=qtype,
            marking_steps=marking_steps,
        )

    for repo_id in candidate_repos:
        records: list[QuestionRecord] = []
        img_ok = 0
        ms_ok = 0
        for cfg in ("physics", "chemistry", "mathematics"):
            cfg_count = 0
            loaded_via_ds = False
            if load_dataset is not None:
                try:
                    log.info("[HF-JEE] Loading %s config='%s' ...", repo_id, cfg)
                    ds_dict = load_dataset(repo_id, cfg)
                    loaded_via_ds = True
                    for split_name in ds_dict.keys():
                        for idx, row in enumerate(ds_dict[split_name]):
                            if not isinstance(row, dict):
                                continue
                            rec = _parse_row(repo_id, cfg, split_name, idx, row)
                            if rec:
                                records.append(rec)
                                cfg_count += 1
                                if rec.marking_steps:
                                    ms_ok += 1
                                if rec.image_url:
                                    img_ok += 1
                except Exception as exc:
                    log.warning("[HF-JEE] load_dataset failed for %s (%s): %s — trying raw HF files", repo_id, cfg, exc)
            if not loaded_via_ds or cfg_count == 0:
                try:
                    for idx, (rel_file, row) in enumerate(_iter_hf_repo_rows(repo_id, cfg)):
                        rec = _parse_row(repo_id, cfg, rel_file, idx, row)
                        if rec:
                            records.append(rec)
                            cfg_count += 1
                            if rec.marking_steps:
                                ms_ok += 1
                            if rec.image_url:
                                img_ok += 1
                except Exception as exc:
                    log.warning("[HF-JEE] Raw fallback failed for %s (%s): %s", repo_id, cfg, exc)
            log.info("[HF-JEE] %s (%s) -> %d questions", repo_id, cfg, cfg_count)

        if records:
            log.info("[HF-JEE] Source [%s] total -> %d questions (%d with solutions/marking steps, %d WebP images)", repo_id, len(records), ms_ok, img_ok)
            return records
        log.warning("[HF-JEE] Mirror %s yielded 0 rows — trying fallback mirror", repo_id)

    return []


def load_hf_abc8264_jee_chem() -> list[QuestionRecord]:
    """[HF-JEE] Ingest historical AIEEE & JEE Main Chemistry PYQs (back to 2003) with COT solutions."""
    repo_id = "Abc8264/Jee-Chemistry-dataset-with-COT"
    try:
        from datasets import load_dataset
    except Exception as exc:
        log.warning("[HF-JEE] datasets library unavailable for %s: %s", repo_id, exc)
        return []

    log.info("[HF-JEE] Loading %s ...", repo_id)
    try:
        ds_dict = load_dataset(repo_id)
    except Exception as exc:
        log.warning("[HF-JEE] Failed loading %s: %s", repo_id, exc)
        return []

    records: list[QuestionRecord] = []
    for split_name, ds in ds_dict.items():
        for idx, row in enumerate(ds):
            if not isinstance(row, dict):
                continue
            lm = {str(k).lower(): v for k, v in row.items()}
            qtext = normalize_latex(_safe_str(lm.get("question") or lm.get("question_text") or lm.get("problem") or lm.get("prompt")))
            if len(qtext) < 12:
                continue
            opts = _extract_flat_options(lm)
            if not opts:
                stem, extracted = _parse_mcq_from_prompt(qtext)
                if extracted:
                    qtext = stem
                    opts = extracted
            ans_str = _safe_str(lm.get("answer") or lm.get("correct_answer") or lm.get("correct_option")).strip()
            correct_opt = _normalize_option_letter(ans_str)
            cot = normalize_latex(_safe_str(lm.get("cot") or lm.get("solution") or lm.get("explanation") or lm.get("reasoning") or lm.get("chain_of_thought")))
            year = extract_year(_safe_str(lm.get("year") or lm.get("paper") or lm.get("source") or lm.get("exam_year") or qtext), fallback=0)
            chapter = normalize_chapter(_safe_str(lm.get("chapter") or lm.get("topic") or _infer_chapter_from_text(qtext, "Chemistry", "General")))
            qid = stable_id("hf_abc_chem", split_name, year, idx, qtext[:120])
            marking_steps = parse_solution_steps(qid, cot, 4) if cot else []

            records.append(
                QuestionRecord(
                    id=qid,
                    exam="jee_main",
                    subject="Chemistry",
                    chapter=chapter,
                    question_text=qtext,
                    image_url="",
                    options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                    correct_answer=correct_opt or ans_str,
                    correct_option=correct_opt,
                    explanation=clean_whitespace(cot),
                    answer_key=ans_str or correct_opt,
                    year=year,
                    marks=4,
                    qtype="MCQ" if opts else "INTEGER",
                    marking_steps=marking_steps,
                )
            )

    log.info("[HF-JEE] Source [%s] -> %d Chemistry PYQs", repo_id, len(records))
    return records


def load_hf_pw_jee_2025_math() -> list[QuestionRecord]:
    """[HF-JEE] Ingest PhysicsWallahAI/JEE-Main-2025-Math (jan/apr configs) clean LaTeX PYQs."""
    repo_id = "PhysicsWallahAI/JEE-Main-2025-Math"
    try:
        from datasets import get_dataset_config_names, load_dataset
    except Exception as exc:
        log.warning("[HF-JEE] datasets library unavailable for %s: %s", repo_id, exc)
        return []

    records: list[QuestionRecord] = []
    try:
        configs = get_dataset_config_names(repo_id) or ["default"]
    except Exception:
        configs = ["jan", "apr", "default"]

    for cfg in configs:
        try:
            log.info("[HF-JEE] Loading %s config='%s' ...", repo_id, cfg)
            ds_dict = load_dataset(repo_id) if cfg == "default" else load_dataset(repo_id, cfg)
        except Exception as exc:
            log.warning("[HF-JEE] Skipping %s (%s): %s", repo_id, cfg, exc)
            continue
        for split_name, ds in ds_dict.items():
            for idx, row in enumerate(ds):
                if not isinstance(row, dict):
                    continue
                lm = {str(k).lower(): v for k, v in row.items()}
                qtext = normalize_latex(_safe_str(lm.get("question") or lm.get("problem") or lm.get("question_text")))
                if len(qtext) < 10:
                    continue
                opts = _extract_flat_options(lm)
                if not opts:
                    stem, extracted = _parse_mcq_from_prompt(qtext)
                    if extracted:
                        qtext = stem
                        opts = extracted
                ans_str = _safe_str(lm.get("answer") or lm.get("correct_answer") or lm.get("final_answer")).strip()
                correct_opt = _normalize_option_letter(ans_str) if opts else ""
                sol = normalize_latex(_safe_str(lm.get("solution") or lm.get("explanation")))
                chapter = normalize_chapter(_safe_str(lm.get("chapter") or lm.get("topic") or "General"))
                qid = stable_id("hf_pw_math25", cfg, split_name, idx, qtext[:120])
                records.append(
                    QuestionRecord(
                        id=qid,
                        exam="jee_main",
                        subject="Mathematics",
                        chapter=chapter,
                        question_text=qtext,
                        image_url="",
                        options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                        correct_answer=correct_opt or ans_str,
                        correct_option=correct_opt,
                        explanation=clean_whitespace(sol),
                        answer_key=ans_str or correct_opt,
                        year=2025,
                        marks=4,
                        qtype="MCQ" if opts else "INTEGER",
                        marking_steps=parse_solution_steps(qid, sol, 4) if sol else [],
                    )
                )

    log.info("[HF-JEE] Source [%s] -> %d 2025 Math questions", repo_id, len(records))
    return records


def load_hf_ck0607_jee_2025() -> list[QuestionRecord]:
    """[HF-JEE] Ingest CK0607/2025-Jee-Mains-Question clean LaTeX 2025 shift questions."""
    repo_id = "CK0607/2025-Jee-Mains-Question"
    try:
        from datasets import get_dataset_config_names, load_dataset
    except Exception as exc:
        log.warning("[HF-JEE] datasets library unavailable for %s: %s", repo_id, exc)
        return []

    records: list[QuestionRecord] = []
    logged_keys = False
    try:
        configs = get_dataset_config_names(repo_id) or ["default"]
    except Exception:
        configs = ["default"]

    for cfg in configs:
        try:
            log.info("[HF-JEE] Loading %s config='%s' ...", repo_id, cfg)
            ds_dict = load_dataset(repo_id) if cfg == "default" else load_dataset(repo_id, cfg)
        except Exception as exc:
            log.warning("[HF-JEE] Skipping %s (%s): %s", repo_id, cfg, exc)
            continue
        for split_name, ds in ds_dict.items():
            for idx, row in enumerate(ds):
                if not isinstance(row, dict):
                    continue
                if not logged_keys:
                    log.info("[HF-JEE] CK0607 row keys: %s", list(row.keys()))
                    logged_keys = True
                lm = {str(k).lower().strip(): v for k, v in row.items()}

                qtext = ""
                for qk in (
                    "question", "problem", "question_text", "text", "ques", "q",
                    "prompt", "statement", "question_latex", "content", "input", "body",
                ):
                    val = _safe_str(lm.get(qk)).strip()
                    if len(val) >= 8:
                        qtext = normalize_latex(val)
                        break
                # Fallback: pick longest informative non-answer/non-solution field if keys are non-standard
                if not qtext:
                    skip_sub = ("solution", "explanation", "answer", "option", "choice", "id", "url", "image", "meta")
                    cands = [
                        (len(_safe_str(v).strip()), _safe_str(v).strip())
                        for k, v in lm.items()
                        if isinstance(v, str) and not any(s in k for s in skip_sub) and len(v.strip()) >= 12
                    ]
                    if cands:
                        cands.sort(reverse=True)
                        qtext = normalize_latex(cands[0][1])
                if len(qtext) < 8:
                    continue

                opts = _extract_flat_options(lm)
                if not opts:
                    for ok in ("choices", "options_list", "answer_choices"):
                        parsed_o = parse_options(lm.get(ok))
                        if parsed_o:
                            opts = parsed_o
                            break
                if not opts:
                    stem, extracted = _parse_mcq_from_prompt(qtext)
                    if extracted:
                        qtext = stem
                        opts = extracted

                ans_str = ""
                for ak in ("answer", "correct_answer", "correct_option", "final_answer", "ans", "key", "correct", "solution_key"):
                    v = _safe_str(lm.get(ak)).strip()
                    if v:
                        ans_str = v
                        break
                correct_opt = _normalize_option_letter(ans_str) if opts else ""

                subj_raw = _safe_str(lm.get("subject") or lm.get("section") or lm.get("category") or cfg)
                subject = normalize_subject(subj_raw, "jee_main")
                if subject == "General":
                    subject = "Mathematics"
                sol = normalize_latex(_safe_str(lm.get("solution") or lm.get("explanation") or lm.get("reasoning") or lm.get("output")))
                chapter = normalize_chapter(_safe_str(lm.get("chapter") or lm.get("topic") or lm.get("subtopic") or _infer_chapter_from_text(qtext, subject, "General")))
                year = extract_year(_safe_str(lm.get("year") or lm.get("shift") or lm.get("paper") or lm.get("date")), fallback=2025)
                qid = stable_id("hf_ck0607_25", cfg, split_name, idx, qtext[:120])
                records.append(
                    QuestionRecord(
                        id=qid,
                        exam="jee_main",
                        subject=subject,
                        chapter=chapter,
                        question_text=qtext,
                        image_url="",
                        options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                        correct_answer=correct_opt or ans_str,
                        correct_option=correct_opt,
                        explanation=clean_whitespace(sol),
                        answer_key=ans_str or correct_opt,
                        year=year,
                        marks=4,
                        qtype="MCQ" if opts else "INTEGER",
                        marking_steps=parse_solution_steps(qid, sol, 4) if sol else [],
                    )
                )

    log.info("[HF-JEE] Source [%s] -> %d 2025 shift questions", repo_id, len(records))
    return records


def load_hf_neet_dataset() -> list[QuestionRecord]:
    """
    [HF-NEET] Ingest all available NEET UG PYQs from Kshitij-PES/NEET_Dataset using
    hf_hub_download(filename="dataset.json") + json.load(...) to avoid Arrow schema errors.
    """
    repo_id = "Kshitij-PES/NEET_Dataset"
    if repo_id.lower() in FORBIDDEN_NEET_REPOS:
        return []
    try:
        from huggingface_hub import hf_hub_download
    except Exception as exc:
        log.warning("[HF-NEET] huggingface_hub unavailable for %s: %s", repo_id, exc)
        return []

    log.info("[HF-NEET] Downloading %s/dataset.json via hf_hub_download ...", repo_id)
    try:
        local_path = hf_hub_download(
            repo_id=repo_id,
            repo_type="dataset",
            filename="dataset.json",
        )
        with open(local_path, "r", encoding="utf-8", errors="ignore") as f:
            payload = json.load(f)
    except Exception as exc:
        log.warning("[HF-NEET] Failed loading %s: %s", repo_id, exc)
        return []

    rows = payload if isinstance(payload, list) else (
        payload.get("data") or payload.get("questions") or payload.get("train") or list(payload.values())
        if isinstance(payload, dict) else []
    )
    if not isinstance(rows, list):
        return []

    records: list[QuestionRecord] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        qtext = normalize_latex(_safe_str(row.get("question")))
        statements = row.get("statements")
        if isinstance(statements, list) and statements:
            stmt_txt = "\n".join(clean_whitespace(_safe_str(s)) for s in statements if _safe_str(s).strip())
            if stmt_txt and stmt_txt not in qtext:
                qtext = f"{qtext}\n{stmt_txt}".strip()
        if len(qtext) < 12:
            continue

        opts = parse_options(row.get("options"))
        ans_raw = row.get("correct_answer_key") or row.get("correct_answer") or row.get("answer") or ""
        ans_str = _safe_str(ans_raw).strip()
        correct_opt = _normalize_option_letter(ans_str)
        subject = normalize_subject(_safe_str(row.get("subject")), "neet_ug")
        chapter = normalize_chapter(_safe_str(row.get("topic") or row.get("chapter") or "General"))
        year = extract_year(_safe_str(row.get("year") or row.get("question_id") or row.get("entry_id")), fallback=0)
        raw_id = _safe_str(row.get("question_id") or row.get("entry_id"))
        qid = stable_id("hf_neet", raw_id, year, qtext)

        explanation = clean_whitespace(_safe_str(row.get("brief_explanation") or row.get("explanation") or row.get("output")))
        marking_steps = parse_solution_steps(qid, explanation, 4) if explanation else []
        is_mcq = bool(opts) or _safe_str(row.get("type")).upper().startswith("MCQ")

        records.append(
            QuestionRecord(
                id=qid,
                exam="neet_ug",
                subject=subject,
                chapter=chapter,
                question_text=qtext,
                image_url="",
                options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                correct_answer=correct_opt or ans_str,
                correct_option=correct_opt,
                explanation=explanation,
                answer_key=ans_str or correct_opt,
                year=year,
                marks=4,
                qtype="MCQ" if is_mcq else "MCQ",
                marking_steps=marking_steps,
            )
        )

    log.info("[HF-NEET] Source [Kshitij-PES/NEET_Dataset (dataset.json)] -> %d NEET UG questions", len(records))
    return records


def load_hf_catchshubham_neet() -> list[QuestionRecord]:
    """
    [HF-NEET] Bypass datasets.load_dataset() completely (avoids Feature type 'Json' error).
    Uses HfApi().list_repo_files + hf_hub_download + pyarrow.parquet / json / jsonl.
    Parses both flat columns and chat-message format ([system, user, assistant] + metadata dict).
    """
    repo_id = "catchshubham/neet-dataset"
    if repo_id.lower() in FORBIDDEN_NEET_REPOS:
        return []

    log.info("[HF-NEET] Fetching raw parquet/jsonl/json files for %s via HfApi ...", repo_id)
    records: list[QuestionRecord] = []
    logged_keys = False
    try:
        for idx, (rel_file, row) in enumerate(_iter_hf_repo_rows(repo_id)):
            if not logged_keys:
                log.info("[HF-NEET] catchshubham row keys: %s", list(row.keys()))
                logged_keys = True

            meta = row.get("metadata")
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except Exception:
                    meta = {}
            if not isinstance(meta, dict):
                meta = {}
            lm = {str(k).lower(): v for k, v in row.items()}
            mm = {str(k).lower(): v for k, v in meta.items()}

            qtext = ""
            explanation = ""
            msgs = row.get("messages") or row.get("conversations")
            if isinstance(msgs, str):
                try:
                    msgs = json.loads(msgs)
                except Exception:
                    msgs = None
            if isinstance(msgs, list):
                for m in msgs:
                    if not isinstance(m, dict):
                        continue
                    role = _safe_str(m.get("role") or m.get("from")).lower()
                    content = _safe_str(m.get("content") or m.get("value")).strip()
                    if role in {"user", "human"} and not qtext:
                        qtext = content
                    elif role in {"assistant", "gpt", "model"} and not explanation:
                        explanation = content

            if not qtext:
                qtext = _safe_str(lm.get("question") or mm.get("question") or lm.get("prompt") or lm.get("instruction") or lm.get("input"))
            if not explanation:
                explanation = _safe_str(lm.get("explanation") or mm.get("explanation") or lm.get("solution") or mm.get("solution") or lm.get("response") or lm.get("output"))

            qtext = normalize_latex(qtext)
            if len(qtext) < 12:
                continue

            opts = _extract_flat_options(lm) or _extract_flat_options(mm)
            if not opts:
                opts = parse_options(lm.get("options") or mm.get("options") or lm.get("choices") or mm.get("choices"))
            if not opts:
                stem, extracted_opts = _parse_mcq_from_prompt(qtext)
                if extracted_opts:
                    qtext = stem
                    opts = extracted_opts

            ans_raw = (
                lm.get("correct_answer") or mm.get("correct_answer")
                or lm.get("correct_option") or mm.get("correct_option")
                or lm.get("answer") or mm.get("answer") or ""
            )
            ans_str = _safe_str(ans_raw).strip()
            correct_opt = _normalize_option_letter(ans_str)
            if not correct_opt and explanation:
                m_ans = re.search(r"(?:correct answer|answer|correct option)\s*(?:is|:)\s*\(?([A-D])\)?\b", explanation, flags=re.I)
                if m_ans:
                    correct_opt = m_ans.group(1).upper()

            subject = normalize_subject(_safe_str(lm.get("subject") or mm.get("subject")), "neet_ug")
            ch_raw = lm.get("chapter") or mm.get("chapter") or lm.get("topic") or mm.get("topic")
            if isinstance(ch_raw, list) and ch_raw:
                ch_raw = ch_raw[0]
            chapter = normalize_chapter(_safe_str(ch_raw or "General"))
            if chapter == "General":
                chapter = _infer_chapter_from_text(qtext, subject, "General")
            year = extract_year(_safe_str(lm.get("year") or mm.get("year") or qtext), fallback=0)
            qid = stable_id("hf_catchshubham", rel_file, idx, year, qtext[:120])
            marking_steps = parse_solution_steps(qid, explanation, 4) if explanation else []

            records.append(
                QuestionRecord(
                    id=qid,
                    exam="neet_ug",
                    subject=subject,
                    chapter=chapter,
                    question_text=qtext,
                    image_url="",
                    options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                    correct_answer=correct_opt or ans_str,
                    correct_option=correct_opt,
                    explanation=clean_whitespace(explanation),
                    answer_key=ans_str or correct_opt,
                    year=year,
                    marks=4,
                    qtype="MCQ",
                    marking_steps=marking_steps,
                )
            )
    except Exception as exc:
        log.warning("[HF-NEET] Failed loading %s via raw parquet/json: %s", repo_id, exc)

    log.info("[HF-NEET] Source [catchshubham/neet-dataset (raw parquet/json)] -> %d NEET UG questions", len(records))
    return records


def load_hf_joyboseroy_neet() -> list[QuestionRecord]:
    """[HF-NEET] Ingest 2016–2024 tagged NEET PYQs from joyboseroy/neet-skill-tags-2016-2024."""
    try:
        from datasets import load_dataset
    except Exception as exc:
        log.warning("[HF-NEET] datasets library unavailable for joyboseroy/neet-skill-tags-2016-2024: %s", exc)
        return []

    log.info("[HF-NEET] Loading Hugging Face dataset joyboseroy/neet-skill-tags-2016-2024 ...")
    try:
        ds_dict = load_dataset("joyboseroy/neet-skill-tags-2016-2024")
    except Exception as exc:
        log.warning("Failed loading joyboseroy/neet-skill-tags-2016-2024: %s", exc)
        return []

    records: list[QuestionRecord] = []
    for split_name, ds in ds_dict.items():
        for row in ds:
            if not isinstance(row, dict):
                continue
            qtext = normalize_latex(_safe_str(row.get("question")))
            if len(qtext) < 12:
                continue
            opts = parse_options(row.get("options"))
            if not opts:
                stem, extracted_opts = _parse_mcq_from_prompt(qtext)
                if extracted_opts:
                    qtext = stem
                    opts = extracted_opts
            ans_str = _safe_str(row.get("correct_answer") or row.get("answer")).strip()
            correct_opt = _normalize_option_letter(ans_str)
            subject = normalize_subject(_safe_str(row.get("subject")), "neet_ug")
            chapter = normalize_chapter(_safe_str(row.get("chapter") or row.get("topic") or "General"))
            year = extract_year(_safe_str(row.get("year")), fallback=0)
            evidence = clean_whitespace(_safe_str(row.get("skill_evidence")))
            ncert_ref = clean_whitespace(_safe_str(row.get("ncert_reference")))
            difficulty = clean_whitespace(_safe_str(row.get("difficulty")))
            explanation = " | ".join(p for p in (
                evidence,
                f"NCERT: {ncert_ref}" if ncert_ref else "",
                f"Difficulty: {difficulty}" if difficulty else "",
            ) if p)
            qid = stable_id("hf_joyboseroy", split_name, year, qtext)

            records.append(
                QuestionRecord(
                    id=qid,
                    exam="neet_ug",
                    subject=subject,
                    chapter=chapter,
                    question_text=qtext,
                    image_url="",
                    options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                    correct_answer=correct_opt or ans_str,
                    correct_option=correct_opt,
                    explanation=explanation,
                    answer_key=ans_str or correct_opt,
                    year=year,
                    marks=4,
                    qtype="MCQ",
                    marking_steps=parse_solution_steps(qid, explanation, 4) if explanation else [],
                )
            )

    log.info("Source [HuggingFace joyboseroy/neet-skill-tags-2016-2024] -> %d NEET UG questions", len(records))
    return records


def load_hf_nalanda_bench(target_exam: str | None = None) -> list[QuestionRecord]:
    """
    Ingest JEE/NEET benchmark MCQs from Nalandadata/NalandaJEENEETBench ONLY when
    HF_TOKEN is set (prevents gated-dataset error spam in unauthenticated CI runs).
    """
    if not os.getenv("HF_TOKEN"):
        log.info("[HF-NALANDA] Skipping gated NalandaJEENEETBench (HF_TOKEN not set)")
        return []
    try:
        from datasets import load_dataset
    except Exception as exc:
        log.warning("[HF-NALANDA] datasets library unavailable: %s", exc)
        return []

    ds_dict = None
    used_repo = ""
    for repo in ("Nalandadata/NalandaJEENEETBench", "Nalandadata/NalandaJEENEETBench-sample"):
        try:
            log.info("[HF-NALANDA] Trying Hugging Face dataset %s ...", repo)
            ds_dict = load_dataset(repo)
            used_repo = repo
            break
        except Exception as exc:
            log.info("[HF-NALANDA] Could not access %s (%s) — trying fallback if available", repo, exc)
    if ds_dict is None:
        return []

    records: list[QuestionRecord] = []
    allowed_splits = {"benchmark", "train_sample"}
    for split_name, ds in ds_dict.items():
        if target_exam == "neet_ug" and allowed_splits.intersection(ds_dict.keys()) and split_name not in allowed_splits:
            continue
        for row in ds:
            if not isinstance(row, dict):
                continue
            origin = _safe_str(row.get("exam_source") or row.get("exam") or row.get("subject")).lower()
            raw_subj = _safe_str(row.get("subject"))
            norm_subj = normalize_subject(raw_subj, "neet_ug" if ("neet" in origin or "bio" in origin) else "jee_main")
            if "neet" in origin or "bio" in origin or "botany" in raw_subj.lower() or "zoology" in raw_subj.lower():
                exam = "neet_ug"
            else:
                exam = "jee_main"
            if target_exam and exam != target_exam:
                continue
            if exam == "neet_ug" and norm_subj not in {"Physics", "Chemistry", "Biology"}:
                continue
            qtext = normalize_latex(_safe_str(row.get("question") or row.get("text")))
            if len(qtext) < 12:
                continue
            opts = parse_options(row.get("options") or row.get("choices"))
            ans_str = _safe_str(row.get("answer") or row.get("solution_key") or row.get("correct_option")).strip()
            correct_opt = _normalize_option_letter(ans_str)
            explanation = clean_whitespace(_safe_str(row.get("solution") or row.get("explanation")))
            subject = norm_subj
            chapter = normalize_chapter(_safe_str(row.get("chapter") or row.get("topic") or _infer_chapter_from_text(qtext, subject, "General")))
            year = extract_year(_safe_str(row.get("year") or row.get("exam_source")), fallback=0)
            qid = stable_id("hf_nalanda", exam, row.get("id") or row.get("question_id") or "", year, qtext)

            records.append(
                QuestionRecord(
                    id=qid,
                    exam=exam,
                    subject=subject,
                    chapter=chapter,
                    question_text=qtext,
                    image_url="",
                    options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                    correct_answer=correct_opt or ans_str,
                    correct_option=correct_opt,
                    explanation=explanation,
                    answer_key=ans_str or correct_opt,
                    year=year,
                    marks=4,
                    qtype="MCQ",
                    marking_steps=parse_solution_steps(qid, explanation, 4) if explanation else [],
                )
            )

    log.info("Source [%s] -> %d JEE/NEET MCQ questions", used_repo, len(records))
    return records


def _infer_chapter_from_text(text: str, subject: str, fallback: str) -> str:
    """High-precision multi-word phrase fallback classifier locked strictly to the question's subject."""
    low = text.lower()
    phrase_map: dict[str, list[tuple[str, tuple[str, ...]]]] = {
        "Physics": [
            ("Electrostatics", ("coulomb's law", "electric dipole", "gauss's law", "electric flux", "parallel plate capacitor", "dielectric constant")),
            ("Current Electricity", ("kirchhoff", "wheatstone bridge", "meter bridge", "ohm's law", "drift velocity", "potentiometer", "resistor")),
            ("Magnetism & Moving Charges", ("biot-savart", "ampere's law", "lorentz force", "cyclotron", "solenoid", "moving coil galvanometer")),
            ("EMI & Alternating Current", ("faraday's law", "lenz's law", "self inductance", "mutual inductance", "lcr circuit", "power factor", "transformer")),
            ("Ray Optics & Optical Instruments", ("snell's law", "total internal reflection", "convex lens", "concave mirror", "focal length", "prism", "refraction")),
            ("Wave Optics", ("young's double slit", "huygens", "fringe width", "single slit diffraction", "brewster", "polarization")),
            ("Modern Physics", ("photoelectric effect", "work function", "de broglie", "bohr model", "binding energy", "half-life", "radioactive decay")),
            ("Semiconductors & Logic Gates", ("zener diode", "p-n junction", "logic gate", "nand gate", "nor gate", "full wave rectifier", "transistor")),
            ("Thermodynamics & KTG", ("carnot engine", "adiabatic process", "isothermal process", "ideal gas", "rms speed", "first law of thermodynamics")),
            ("Laws of Motion", ("free body diagram", "coefficient of friction", "banked road", "newton's second law", "centripetal force")),
            ("Rotational Motion", ("moment of inertia", "parallel axis theorem", "angular momentum", "pure rolling", "radius of gyration")),
            ("Gravitation", ("kepler's law", "escape velocity", "orbital velocity", "gravitational potential", "geostationary satellite")),
            ("Oscillations & Waves", ("simple harmonic motion", "simple pendulum", "standing wave", "organ pipe", "doppler effect", "beat frequency")),
        ],
        "Chemistry": [
            ("Chemical Bonding & Molecular Structure", ("hybridization", "vsepr", "molecular orbital", "bond order", "hydrogen bonding", "dipole moment")),
            ("Equilibrium", ("le chatelier", "buffer solution", "solubility product", "ksp", "henderson", "equilibrium constant")),
            ("Chemical Thermodynamics", ("hess's law", "gibbs free energy", "standard enthalpy", "born-haber", "spontaneous reaction")),
            ("Electrochemistry", ("nernst equation", "kohlrausch", "molar conductance", "galvanic cell", "salt bridge", "electrode potential")),
            ("Chemical Kinetics", ("first order reaction", "rate constant", "activation energy", "arrhenius equation", "zero order reaction")),
            ("Solutions", ("raoult's law", "osmotic pressure", "van't hoff", "boiling point elevation", "freezing point depression", "azeotrope")),
            ("Coordination Compounds", ("crystal field", "coordination number", "werner's theory", "spectrochemical series", "chelate")),
            ("d- & f-Block Elements", ("lanthanoid contraction", "potassium permanganate", "potassium dichromate", "actinoid")),
            ("p-Block Elements", ("interhalogen", "noble gas", "xenon fluoride", "disproportionation")),
            ("Carbonyl Compounds", ("aldol condensation", "cannizzaro", "tollens reagent", "fehling's solution", "nucleophilic addition")),
            ("Haloalkanes & Haloarenes", ("sn1", "sn2", "markovnikov", "grignard reagent", "zaitsev", "wurtz reaction")),
            ("Alcohols, Phenols & Ethers", ("reimer-tiemann", "kolbe's reaction", "lucas test", "williamson synthesis")),
            ("Amines", ("gabriel phthalimide", "hoffmann bromamide", "carbylamine", "diazonium salt", "hinsberg")),
            ("Biomolecules", ("mutarotation", "zwitterion", "peptide bond", "glycosidic linkage", "denaturation of protein")),
        ],
        "Mathematics": [
            ("Limits, Continuity & Differentiability", ("l'hospital", "mean value theorem", "rolle's theorem", "differentiability", "implicit function")),
            ("Integral Calculus", ("definite integral", "indefinite integral", "integration by parts", "partial fraction", "area under the curve")),
            ("Differential Equations", ("integrating factor", "differential equation", "variable separable", "homogeneous differential")),
            ("Matrices & Determinants", ("adjoint of a matrix", "inverse matrix", "cramer's rule", "skew-symmetric", "determinant")),
            ("Vectors & 3D Geometry", ("scalar triple product", "direction cosine", "skew lines", "shortest distance", "cross product")),
            ("Probability & Statistics", ("bayes' theorem", "conditional probability", "binomial distribution", "standard deviation", "random variable")),
            ("Complex Numbers & Quadratic Equations", ("de moivre", "argand plane", "cube roots of unity", "discriminant")),
            ("Sequences & Series", ("arithmetic progression", "geometric progression", "harmonic progression", "am-gm inequality")),
            ("Permutations & Combinations", ("circular permutation", "derangement", "number of ways")),
            ("Binomial Theorem", ("binomial coefficient", "independent term", "binomial expansion")),
            ("Coordinate Geometry", ("focal chord", "directrix", "eccentricity", "tangent to the circle", "conic section")),
            ("Trigonometry", ("inverse trigonometric", "general solution", "trigonometric identity")),
        ],
        "Biology": [
            ("Animal Kingdom", ("porifera", "cnidaria", "platyhelminthes", "arthropoda", "mollusca", "echinodermata", "notochord")),
            ("Plant Kingdom", ("bryophyte", "pteridophyte", "gymnosperm", "angiosperm", "alternation of generations")),
            ("Biological Classification", ("archaebacteria", "cyanobacteria", "mycoplasma", "basidiomycetes", "viroid", "prion")),
            ("Cell Biology", ("mitochondria", "golgi apparatus", "endoplasmic reticulum", "lysosome", "fluid mosaic")),
            ("Cell Cycle & Division", ("crossing over", "synapsis", "pachytene", "metaphase plate", "meiosis", "mitosis")),
            ("Principles of Inheritance", ("independent assortment", "pedigree analysis", "haemophilia", "down syndrome", "pleiotropy")),
            ("Molecular Basis of Inheritance", ("dna replication", "lac operon", "transcription", "translation", "genetic code")),
            ("Human Reproduction", ("spermatogenesis", "oogenesis", "menstrual cycle", "corpus luteum", "blastocyst")),
            ("Reproductive Health", ("amniocentesis", "vasectomy", "tubectomy", "intra uterine device", "ivf")),
            ("Photosynthesis", ("calvin cycle", "rubisco", "photosystem ii", "kranz anatomy", "photorespiration")),
            ("Respiration in Plants", ("glycolysis", "krebs cycle", "oxidative phosphorylation", "respiratory quotient")),
            ("Biotechnology", ("restriction enzyme", "gel electrophoresis", "recombinant dna", "bt toxin", "agrobacterium")),
            ("Ecology & Ecosystems", ("trophic level", "ecological pyramid", "food web", "keystone species")),
            ("Biodiversity & Conservation", ("biodiversity hotspot", "ex situ conservation", "in situ conservation", "red data book")),
        ],
    }
    for chapter_name, phrases in phrase_map.get(subject, []):
        if any(p in low for p in phrases):
            return chapter_name
    return fallback


def load_hf_jee_neet_benchmark(target_exam: str | None = None) -> list[QuestionRecord]:
    try:
        from datasets import load_dataset
    except Exception as exc:
        log.warning("[HF-REJA1] datasets library unavailable: %s", exc)
        return []

    log.info("[HF-REJA1] Loading Reja1/jee-neet-benchmark (target=%s) ...", target_exam or "all")
    try:
        ds_dict = load_dataset("Reja1/jee-neet-benchmark")
    except Exception as exc:
        log.warning("[HF-REJA1] Failed loading Reja1/jee-neet-benchmark: %s", exc)
        return []

    records: list[QuestionRecord] = []
    img_count = 0
    ocr_success = 0

    for split_name, ds in ds_dict.items():
        for row in ds:
            exam_name = str(row.get("exam_name") or "").upper()
            if "NEET" in exam_name:
                exam = "neet_ug"
            elif "JEE_MAIN" in exam_name or ("JEE" in exam_name and "ADVANCED" not in exam_name):
                exam = "jee_main"
            elif "JEE" in exam_name:
                exam = "jee_main"
            else:
                continue
            if target_exam and exam != target_exam:
                continue

            raw_qid = str(row.get("question_id") or "")
            year = extract_year(row.get("exam_year"), 0)
            subject = normalize_subject(str(row.get("subject") or ""), exam)
            qtype = str(row.get("question_type") or "MCQ_SINGLE_CORRECT").upper()
            paper_id = str(row.get("paper_id") or split_name)
            if "ADVANCED" in exam_name and not qtype.startswith("ADV_"):
                qtype = f"ADV_{qtype}"

            ans_raw = row.get("correct_answer")
            if isinstance(ans_raw, str):
                try:
                    parsed = json.loads(ans_raw)
                    correct_answer = json.dumps(parsed, ensure_ascii=False)
                except json.JSONDecodeError:
                    correct_answer = ans_raw.strip()
            else:
                correct_answer = json.dumps(ans_raw, ensure_ascii=False) if ans_raw is not None else ""

            qid = stable_id("hf_reja1", exam, raw_qid or paper_id, year, subject)

            image_rel = ""
            ocr_text = ""
            img_obj = row.get("image")
            if img_obj is not None and isinstance(img_obj, Image.Image):
                out_path = MEDIA_DIR / exam / f"{qid}.webp"
                if save_image_as_webp(img_obj, out_path):
                    image_rel = f"images/{qid}.webp"
                    img_count += 1
                extracted = run_ocr_on_image(img_obj)
                if extracted and len(extracted) >= 15:
                    ocr_text = extracted
                    ocr_success += 1

            opts: dict[str, str] = {}
            if ocr_text:
                prompt_text, opts = parse_mcq_from_ocr(ocr_text)
                chapter = _infer_chapter_from_text(ocr_text, subject, f"{subject} ({paper_id})" if paper_id else subject)
            else:
                prompt_text = (
                    f"[{exam_name.replace('_', ' ')} {year or ''}] {subject} — "
                    f"Paper {paper_id}, Question {raw_qid} ({qtype.replace('_', ' ')}). "
                    f"See attached diagram image."
                ).strip()
                chapter = normalize_chapter(f"{subject} ({paper_id})" if paper_id else subject)

            records.append(
                QuestionRecord(
                    id=qid,
                    exam=exam,
                    subject=subject,
                    chapter=normalize_chapter(chapter),
                    question_text=clean_whitespace(prompt_text),
                    image_url=image_rel,
                    options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                    correct_answer=correct_answer,
                    year=year,
                    marks=4,
                    qtype=qtype,
                )
            )

    log.info(
        "Source [HuggingFace Reja1/jee-neet-benchmark] -> %d questions (%d WebP images, %d OCR-recovered)",
        len(records),
        img_count,
        ocr_success,
    )
    return records


# ---------------------------------------------------------------------------
# Source 4 & 5: Official CBSE & NTA PDF download + PyMuPDF extraction
# ---------------------------------------------------------------------------

def download_pdf(
    session: requests.Session,
    url: str,
    dest: Path,
    timeout: tuple[int, int] = CBSE_REQUEST_TIMEOUT,
    max_bytes: int = CBSE_PDF_MAX_BYTES,
    stream_deadline_sec: float = CBSE_STREAM_DEADLINE_SEC,
) -> Path | None:
    if dest.exists() and 1024 < dest.stat().st_size <= max_bytes:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + stream_deadline_sec
    try:
        with session.get(url, timeout=timeout, stream=True) as resp:
            if resp.status_code != 200:
                log.debug("HTTP %d for %s", resp.status_code, url)
                return None
            ctype = resp.headers.get("Content-Type", "").lower()
            if "pdf" not in ctype and not url.lower().endswith(".pdf"):
                return None
            clen = resp.headers.get("Content-Length")
            if clen and clen.isdigit() and int(clen) > max_bytes:
                log.info("Skipping huge PDF (>%d MB): %s", max_bytes // (1024 * 1024), url)
                return None
            total_written = 0
            with dest.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if time.monotonic() > deadline:
                        log.info("Timeout guard skipped slow PDF (>%.0fs): %s", stream_deadline_sec, url)
                        raise TimeoutError("PDF download exceeded wall-clock cap")
                    if chunk:
                        total_written += len(chunk)
                        if total_written > max_bytes:
                            log.info("Skipping oversized streaming PDF (>%d MB): %s", max_bytes // (1024 * 1024), url)
                            raise ValueError("PDF exceeded byte cap")
                        f.write(chunk)
        if dest.stat().st_size < 2048:
            dest.unlink(missing_ok=True)
            return None
        return dest
    except Exception as exc:
        log.debug("PDF download failed/skipped (%s): %s", url, exc)
        dest.unlink(missing_ok=True)
        return None


def extract_pdf_questions_and_media(
    pdf_path: Path,
    exam: str,
    subject: str,
    year: int,
    is_marking_scheme: bool = False,
    paper_kind: str = "SQP",
) -> tuple[list[QuestionRecord], dict[int, list[MarkingStep]]]:
    """
    v2.3.1 strict PDF extractor:
    - Drops Devanagari/Hindi pages (unless subject == 'Hindi').
    - Rejects QR codes, top-10%/bottom-12% margin logos, and repeated image hashes across pages.
    - Attaches an image ONLY when question text matches FIGURE_REF_RE AND the image's
      vertical center lies strictly inside that question's [y0, y1] bounding box on the same page
      with 1-to-1 exclusive ownership (ambiguous images are dropped!).
    - Truncates option parsing strictly before the next question marker / P.T.O. / SECTION header.
    """
    questions: list[QuestionRecord] = []
    ms_by_qnum: dict[int, list[MarkingStep]] = {}
    q_split_re = re.compile(r"(?m)^(?:Q\.?\s*(\d{1,3})\s*[.):\-]|(\d{1,3})\s*[.)]\s+(?=[A-Z($]))")
    opt_re = re.compile(
        r"(?:^|\n|\s)\(?\s*([A-Da-d])\s*[\).]\s+(.*?)(?=(?:\s+\(?\s*[A-Da-d]\s*[\).]\s+)|$)",
        flags=re.S,
    )
    marks_re = re.compile(r"[\[(]\s*(\d+)\s*(?:marks?|m)?\s*[\])]\s*$", flags=re.I)

    try:
        if not pdf_path.exists() or pdf_path.stat().st_size > CBSE_PDF_MAX_BYTES:
            log.info("Skipping oversized/missing PDF (>15 MB): %s", pdf_path.name)
            return questions, ms_by_qnum
        doc = fitz.open(pdf_path)
    except Exception as exc:
        log.warning("PyMuPDF failed opening %s: %s", pdf_path.name, exc)
        return questions, ms_by_qnum

    # Pass 1: count image SHA-256 occurrences across pages so repeated headers/QR/logos get purged
    hash_page_counts: Counter[str] = Counter()
    raw_page_imgs: dict[int, list[tuple[str, bytes, Any]]] = defaultdict(list)
    page_texts: list[tuple[int, str, float, list[tuple[float, str]]]] = []
    parse_deadline = time.monotonic() + CBSE_PDF_PARSE_TIMEOUT_SEC
    try:
        for page_idx, page in enumerate(doc):
            if time.monotonic() > parse_deadline:
                break
            try:
                page_h = float(page.rect.height or 842.0)
                page_text = (page.get_text("text") or "").strip()
                # Strict English-only page drop (unless subject is Hindi)
                if "hindi" not in subject.lower() and DEVANAGARI_RE.search(page_text):
                    continue
                if len(page_text) < 40 and page.get_images(full=False) and time.monotonic() < parse_deadline:
                    try:
                        pix = page.get_pixmap(dpi=150, colorspace=fitz.csRGB)
                        with Image.open(io.BytesIO(pix.tobytes("png"))) as scan_img:
                            ocr_txt = run_ocr_on_image(scan_img)
                            if ocr_txt and ("hindi" in subject.lower() or not DEVANAGARI_RE.search(ocr_txt)):
                                page_text = ocr_txt
                    except Exception:
                        pass

                # Collect (y0, block_text) for exact vertical bounding-box ownership
                y_blocks: list[tuple[float, str]] = []
                for b in page.get_text("blocks"):
                    if len(b) >= 5 and isinstance(b[4], str) and b[4].strip():
                        y_blocks.append((float(b[1]), b[4].strip()))
                page_texts.append((page_idx, page_text, page_h, y_blocks))

                if is_marking_scheme:
                    continue

                seen_on_page: set[str] = set()
                for img_info in page.get_images(full=True):
                    if time.monotonic() > parse_deadline:
                        break
                    xref = img_info[0]
                    rects = page.get_image_rects(xref)
                    if not rects:
                        continue
                    rect = rects[0]
                    try:
                        extracted = doc.extract_image(xref)
                        raw_bytes = extracted.get("image")
                        if not raw_bytes:
                            continue
                        ih = hashlib.sha256(raw_bytes).hexdigest()
                        if ih not in seen_on_page:
                            hash_page_counts[ih] += 1
                            seen_on_page.add(ih)
                        raw_page_imgs[page_idx].append((ih, raw_bytes, rect))
                    except Exception:
                        continue
            except Exception as exc:
                log.debug("Skipping corrupted page %d in %s: %s", page_idx, pdf_path.name, exc)
    except Exception as exc:
        log.warning("Corrupted/zlib error while reading %s: %s", pdf_path.name, exc)
    finally:
        try:
            doc.close()
        except Exception:
            pass

    # Materialize ONLY unique, non-margin, non-QR images with vertical center y-coords
    page_valid_imgs: dict[int, list[tuple[float, str, str]]] = defaultdict(list)  # (cy, img_hash, rel_path)
    for page_idx, _, page_h, _ in page_texts:
        for img_idx, (ih, raw_bytes, rect) in enumerate(raw_page_imgs.get(page_idx, [])):
            # Drop any image whose hash appeared on > 1 page (watermarks/logos/QR)
            if hash_page_counts[ih] > 1:
                continue
            try:
                with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                    if _is_qr_or_margin_junk(pil_img, rect, page_h):
                        continue
                    img_id = stable_id(f"{exam}_img", pdf_path.stem, page_idx, img_idx, ih[:10])
                    out_path = MEDIA_DIR / exam / f"{img_id}.webp"
                    if save_image_as_webp(pil_img, out_path):
                        cy = float(rect.y0 + rect.y1) * 0.5
                        page_valid_imgs[page_idx].append((cy, ih, f"images/{img_id}.webp"))
            except Exception:
                continue

    # Pass 2: Parse single questions per page strictly within [q_y0, q_y1] vertical bands
    claimed_hashes: set[str] = set()
    for page_idx, page_text, page_h, y_blocks in page_texts:
        matches = list(q_split_re.finditer(page_text))
        if not matches:
            continue

        # Precompute y0 for each question match using block positions
        q_y0s: list[float] = []
        for match in matches:
            snippet = match.group(0).strip()[:18]
            found_y = -1.0
            for by0, btxt in y_blocks:
                if snippet in btxt:
                    found_y = by0
                    break
            q_y0s.append(found_y)

        for i, match in enumerate(matches):
            qnum_str = match.group(1) or match.group(2)
            if not qnum_str:
                continue
            qnum = int(qnum_str)
            if qnum < 1 or qnum > 250:
                continue

            start = match.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(page_text)
            block = page_text[start:end]

            # Cut strictly at any SECTION header or P.T.O. footer to avoid merged dumps / stolen options
            sec_hit = SECTION_HEADER_RE.search(block)
            if sec_hit:
                block = block[:sec_hit.start()]
            pto_hit = re.search(r"\bP\.?\s*T\.?\s*O\.?\b", block, flags=re.I)
            if pto_hit:
                block = block[:pto_hit.start()]

            block = _strip_footer_and_garbage(normalize_latex(block))
            if len(block) < 18 or len(block) > MAX_QUESTION_LEN:
                continue
            if "hindi" not in subject.lower() and DEVANAGARI_RE.search(block):
                continue

            marks = 1
            m_marks = marks_re.search(block)
            if m_marks:
                try:
                    val = int(m_marks.group(1))
                    if 1 <= val <= 10:
                        marks = val
                except ValueError:
                    pass
                block = block[:m_marks.start()].strip()

            if is_marking_scheme:
                steps = parse_solution_steps(f"qnum_{qnum}", block, marks)
                if steps:
                    ms_by_qnum[qnum] = steps
                continue

            # Parse MCQ options strictly inside this single truncated question block
            opts: dict[str, str] = {}
            opt_matches = list(opt_re.finditer(block))
            if len(opt_matches) >= 3:
                labels_found = {m.group(1).upper() for m in opt_matches}
                if {"A", "B", "C"}.issubset(labels_found):
                    first_opt_pos = opt_matches[0].start()
                    stem = block[:first_opt_pos].strip()
                    if len(stem) >= 12:
                        for om in opt_matches:
                            ov = _strip_footer_and_garbage(om.group(2))
                            if ov:
                                opts[om.group(1).upper()] = ov
                        block = stem

            # Strict diagram ownership: ONLY attach if text references figure/diagram AND vertical center lies in [y0, y1]
            img_rel = ""
            if FIGURE_REF_RE.search(block):
                y0 = q_y0s[i]
                y1 = q_y0s[i + 1] if (i + 1 < len(q_y0s) and q_y0s[i + 1] > y0) else (page_h * 0.88)
                if y0 >= 0:
                    candidates = [
                        (cy, ih, rel)
                        for cy, ih, rel in page_valid_imgs.get(page_idx, [])
                        if ih not in claimed_hashes and y0 <= cy <= y1
                    ]
                    if len(candidates) == 1:
                        _, chosen_h, chosen_rel = candidates[0]
                        claimed_hashes.add(chosen_h)
                        img_rel = chosen_rel

            if "[IMAGE]" in block.upper() and not img_rel:
                continue

            qid = stable_id(f"{exam}_pdf", pdf_path.stem, year, qnum, block)
            qtype = "MCQ" if opts else ("SA" if marks <= 3 else "LA")
            if paper_kind and paper_kind != "SQP":
                qtype = f"{paper_kind}_{qtype}"

            chapter = _infer_chapter_from_text(block, subject, "General")
            rec = QuestionRecord(
                id=qid,
                exam=exam,
                subject=subject,
                chapter=chapter,
                question_text=block,
                image_url=img_rel,
                options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                correct_answer="",
                year=year,
                marks=marks,
                qtype=qtype,
            )
            if _is_clean_question(rec):
                questions.append(rec)

    return questions, ms_by_qnum


def _match_cbse_subject(raw_label: str) -> str | None:
    low = clean_whitespace(raw_label).lower()
    for key, canonical in CBSE_ALLOWED_SUBJECTS.items():
        if key in low:
            return canonical
    return None


def _detect_cbse_exam(text: str) -> str | None:
    low = text.lower()
    if any(k in low for k in ("class xii", "class-xii", "class 12", "xii_", "xii-", "/xii", "12th", "senior school")):
        return "cbse_12"
    if any(k in low for k in ("class x", "class-x", "class 10", "x_", "x-", "/x", "10th", "secondary")):
        return "cbse_10"
    return None


def _download_archive_pdfs(session: requests.Session, url: str, dest_dir: Path) -> list[Path]:
    """Download a PDF or extract PDFs inside a CBSE .zip archive (15s timeout, 15 MB PDF cap)."""
    low = url.lower()
    fname = Path(urlparse(url).path).name or "archive.bin"
    if low.endswith(".pdf"):
        p = download_pdf(session, url, dest_dir / fname, timeout=CBSE_REQUEST_TIMEOUT)
        return [p] if p else []
    if low.endswith(".zip"):
        zip_path = dest_dir / fname
        if not (zip_path.exists() and zip_path.stat().st_size > 1024):
            dest_dir.mkdir(parents=True, exist_ok=True)
            deadline = time.monotonic() + CBSE_STREAM_DEADLINE_SEC
            max_zip_bytes = CBSE_PDF_MAX_BYTES * 3  # allow multi-paper ZIPs while skipping giant blobs
            try:
                with session.get(url, timeout=CBSE_REQUEST_TIMEOUT, stream=True) as resp:
                    if resp.status_code != 200:
                        return []
                    clen = resp.headers.get("Content-Length")
                    if clen and clen.isdigit() and int(clen) > max_zip_bytes:
                        log.info("Skipping huge ZIP (>45 MB): %s", url)
                        return []
                    written = 0
                    with zip_path.open("wb") as f:
                        for chunk in resp.iter_content(chunk_size=65536):
                            if time.monotonic() > deadline:
                                log.info("Timeout guard skipped slow ZIP (>15s): %s", url)
                                raise TimeoutError("ZIP download exceeded 15s wall-clock cap")
                            if chunk:
                                written += len(chunk)
                                if written > max_zip_bytes:
                                    raise ValueError("ZIP exceeded cap")
                                f.write(chunk)
            except Exception as exc:
                log.debug("ZIP download failed/skipped (%s): %s", url, exc)
                zip_path.unlink(missing_ok=True)
                return []
        out_pdfs: list[Path] = []
        extract_dir = dest_dir / zip_path.stem
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                for member in zf.namelist():
                    if not member.lower().endswith(".pdf"):
                        continue
                    info = zf.getinfo(member)
                    if info.file_size > CBSE_PDF_MAX_BYTES:
                        log.info("Skipping oversized PDF inside ZIP (>15 MB): %s", member)
                        continue
                    safe_name = Path(member).name
                    if not safe_name:
                        continue
                    target = extract_dir / safe_name
                    if not target.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(member) as src, target.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
                    if 2048 <= target.stat().st_size <= CBSE_PDF_MAX_BYTES:
                        out_pdfs.append(target)
        except Exception as exc:
            log.debug("ZIP extract failed (%s): %s", zip_path.name, exc)
        return out_pdfs
    return []


def _discover_cbse_sqp_pages(session: requests.Session) -> dict[str, list[tuple[int, str]]]:
    """Combine static 2015–2026 list with any extra year links discovered on sqp_class.html."""
    discovered: dict[str, dict[str, int]] = {"cbse_10": {}, "cbse_12": {}}
    for exam, items in CBSE_SQP_PAGES.items():
        for yr, url in items:
            discovered[exam][url] = yr

    try:
        resp = session.get(CBSE_SQP_INDEX_URL, timeout=CBSE_REQUEST_TIMEOUT)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "lxml")
            for a_tag in soup.find_all("a", href=True):
                href = urljoin(CBSE_SQP_INDEX_URL, a_tag["href"].strip())
                label = f"{a_tag.get_text(' ', strip=True)} {href}"
                if "sqp_class" not in href.lower() or href.lower() == CBSE_SQP_INDEX_URL.lower():
                    continue
                yr = extract_year(label, 0)
                if yr and not (CBSE_MIN_YEAR <= yr <= CBSE_MAX_YEAR):
                    continue
                if "classxii" in href.lower() or "class xii" in label.lower():
                    discovered["cbse_12"][href] = yr or 0
                elif "classx" in href.lower() or "class x" in label.lower():
                    discovered["cbse_10"][href] = yr or 0
    except Exception as exc:
        log.warning("Could not fetch CBSE SQP master index %s: %s", CBSE_SQP_INDEX_URL, exc)

    return {
        exam: sorted([(yr, u) for u, yr in urls.items()], key=lambda t: t[0], reverse=True)
        for exam, urls in discovered.items()
    }


def _collect_cbse_archive_tasks(session: requests.Session, index_url: str, min_year: int) -> list[tuple[str, str, str, int, str]]:
    """Collect (href, exam, subject, year, kind) tasks from a cbse.gov.in archive page."""
    tasks: list[tuple[str, str, str, int, str]] = []
    seen_urls: set[str] = set()
    resp = session.get(index_url, timeout=CBSE_REQUEST_TIMEOUT)
    if resp.status_code != 200:
        return tasks
    soup = BeautifulSoup(resp.text, "lxml")
    for a_tag in soup.find_all("a", href=True):
        href = urljoin(index_url, a_tag["href"].strip())
        if href in seen_urls or not (href.lower().endswith(".pdf") or href.lower().endswith(".zip")):
            continue
        row_text = a_tag.find_parent("tr").get_text(" ", strip=True) if a_tag.find_parent("tr") else ""
        prev_h = a_tag.find_previous(["h1", "h2", "h3", "h4", "strong"])
        heading_ctx = prev_h.get_text(" ", strip=True) if prev_h else ""
        ctx = f"{heading_ctx} {row_text} {a_tag.get_text(' ', strip=True)} {href}"
        year = extract_year(ctx, 0)
        if not (min_year <= year <= CBSE_MAX_YEAR):
            continue
        exam = _detect_cbse_exam(ctx)
        subject = _match_cbse_subject(ctx)
        if not exam or not subject:
            continue
        seen_urls.add(href)
        kind = "COMP" if any(k in ctx.lower() for k in ("compt", "compartment", "supplementary")) else "MAIN"
        tasks.append((href, exam, subject, year, kind))
    return tasks


def _download_worker(item: tuple[str, str, str, int, str], folder_tag: str) -> tuple[tuple[str, str, str, int, str], list[Path]]:
    """Thread-safe worker downloading a single CBSE archive PDF/ZIP with 15s HTTP timeout."""
    href, exam, subject, year, kind = item
    local_sess = make_http_session(retries=1, backoff=0.3)
    try:
        pdfs = _download_archive_pdfs(local_sess, href, PDF_DIR / f"{exam}_{folder_tag}_{year}_{kind.lower()}")
        return item, pdfs
    except Exception:
        return item, []
    finally:
        local_sess.close()


def _scrape_cbse_board_archive(session: requests.Session) -> tuple[list[QuestionRecord], dict[tuple[str, str, int, str], dict[int, list[MarkingStep]]]]:
    """
    Scrape Main & Compartment board question papers and official marking schemes
    from cbse.gov.in (2019–2026) with concurrent downloads (6 workers, 15s timeout),
    hard time budgets (20m MS / 25m QP), and progress logs every 10 PDFs.
    """
    records: list[QuestionRecord] = []
    ms_index: dict[tuple[str, str, int, str], dict[int, list[MarkingStep]]] = {}

    # --- Phase 1: CBSE Marking Schemes (hard 20-minute wall-clock budget) ---
    ms_start = time.monotonic()
    ms_deadline = ms_start + CBSE_MS_TIME_BUDGET_SEC
    ms_pdfs_done = 0
    try:
        log.info("Scanning CBSE Board Marking Schemes archive (2019–2026, budget 20m): %s", CBSE_BOARD_MS_URL)
        ms_tasks = _collect_cbse_archive_tasks(session, CBSE_BOARD_MS_URL, CBSE_BOARD_MIN_YEAR)
        log.info("[CBSE MS] Found %d archive links (2019–2026) — downloading with %d workers", len(ms_tasks), CBSE_DOWNLOAD_WORKERS)
        pool = ThreadPoolExecutor(max_workers=CBSE_DOWNLOAD_WORKERS)
        try:
            futs = [pool.submit(_download_worker, t, "board_ms") for t in ms_tasks]
            for fut in as_completed(futs):
                if time.monotonic() >= ms_deadline:
                    log.warning("[CBSE MS] 20-minute time budget reached after %d PDFs — proceeding cleanly!", ms_pdfs_done)
                    pool.shutdown(wait=False, cancel_futures=True)
                    break
                try:
                    (_, exam, subject, year, kind), pdfs = fut.result()
                except Exception:
                    continue
                for pdf_path in pdfs:
                    if time.monotonic() >= ms_deadline:
                        break
                    _, ms_map = extract_pdf_questions_and_media(
                        pdf_path, exam, subject, year, is_marking_scheme=True, paper_kind=kind
                    )
                    if ms_map:
                        ms_index[(exam, subject, year, kind)] = ms_map
                    ms_pdfs_done += 1
                    if ms_pdfs_done % 10 == 0:
                        elapsed_m = (time.monotonic() - ms_start) / 60.0
                        log.info("[CBSE MS] Processed %d PDFs (%d MS sets) in %.1fm / 20.0m", ms_pdfs_done, len(ms_index), elapsed_m)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    except Exception as exc:
        log.warning("CBSE Board Marking Scheme scan stopped safely: %s", exc)

    # --- Phase 2: CBSE Board Question Papers (hard 25-minute wall-clock budget) ---
    qp_start = time.monotonic()
    qp_deadline = qp_start + CBSE_QP_TIME_BUDGET_SEC
    qp_pdfs_done = 0
    try:
        log.info("Scanning CBSE Board Question Papers archive (2019–2026, budget 25m): %s", CBSE_BOARD_QP_URL)
        qp_tasks = _collect_cbse_archive_tasks(session, CBSE_BOARD_QP_URL, CBSE_BOARD_MIN_YEAR)
        log.info("[CBSE QP] Found %d archive links (2019–2026) — downloading with %d workers", len(qp_tasks), CBSE_DOWNLOAD_WORKERS)
        pool = ThreadPoolExecutor(max_workers=CBSE_DOWNLOAD_WORKERS)
        try:
            futs = [pool.submit(_download_worker, t, "board_qp") for t in qp_tasks]
            for fut in as_completed(futs):
                if time.monotonic() >= qp_deadline:
                    log.warning("[CBSE QP] 25-minute time budget reached after %d PDFs (%d questions kept) — proceeding to SQLite build!", qp_pdfs_done, len(records))
                    pool.shutdown(wait=False, cancel_futures=True)
                    break
                try:
                    (_, exam, subject, year, kind), pdfs = fut.result()
                except Exception:
                    continue
                ms_map = ms_index.get((exam, subject, year, kind), {})
                for pdf_path in pdfs:
                    if time.monotonic() >= qp_deadline:
                        break
                    qs, _ = extract_pdf_questions_and_media(
                        pdf_path, exam, subject, year, is_marking_scheme=False, paper_kind=kind
                    )
                    for idx, q in enumerate(qs, start=1):
                        if idx in ms_map:
                            q.marking_steps = [
                                MarkingStep(
                                    question_id=q.id,
                                    step_number=s.step_number,
                                    step_text=s.step_text,
                                    marks_allocated=s.marks_allocated,
                                )
                                for s in ms_map[idx]
                            ]
                    records.extend(qs)
                    qp_pdfs_done += 1
                    if qp_pdfs_done % 10 == 0:
                        elapsed_m = (time.monotonic() - qp_start) / 60.0
                        log.info("[CBSE QP] Processed %d PDFs (%d questions extracted) in %.1fm / 25.0m", qp_pdfs_done, len(records), elapsed_m)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    except Exception as exc:
        log.warning("CBSE Board Question Paper scan stopped safely: %s", exc)

    log.info("Source [Official CBSE Board Main/Compartment 2019–2026] -> %d questions (%d QP PDFs, %d MS PDFs, %d MS sets)", len(records), qp_pdfs_done, ms_pdfs_done, len(ms_index))
    return records, ms_index


def scrape_cbse_pdfs(session: requests.Session) -> list[QuestionRecord]:
    # Dedicated low-retry session with strict 10s connect / 18s read / 20s stream guard
    cbse_session = make_http_session(retries=1, backoff=0.5)
    all_records: list[QuestionRecord] = []
    sqp_pages = _discover_cbse_sqp_pages(cbse_session)

    for exam, pages in sqp_pages.items():
        downloaded_count = 0
        seen_sqp_urls: set[str] = set()
        for year, page_url in pages:
            log.info("Checking CBSE %s SQP index (%s): %s", exam, year or "?", page_url)
            try:
                resp = cbse_session.get(page_url, timeout=CBSE_REQUEST_TIMEOUT)
                if resp.status_code != 200:
                    log.debug("CBSE page returned HTTP %d: %s", resp.status_code, page_url)
                    continue
            except Exception as exc:
                log.warning("Could not fetch CBSE page %s: %s", page_url, exc)
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            for row in soup.find_all("tr"):
                cells = row.find_all("td")
                if len(cells) < 2:
                    continue
                subject = _match_cbse_subject(cells[0].get_text(" ", strip=True))
                if not subject:
                    continue

                sqp_url = ""
                ms_url = ""
                for a_tag in row.find_all("a", href=True):
                    href = urljoin(page_url, a_tag["href"].strip())
                    text_low = a_tag.get_text(" ", strip=True).lower()
                    if not href.lower().endswith(".pdf"):
                        continue
                    if "ms" in text_low or "marking" in text_low or "ms." in href.lower() or "-ms" in href.lower() or "_ms" in href.lower():
                        ms_url = href
                    elif "sqp" in text_low or "sample" in text_low or "sqp" in href.lower():
                        sqp_url = href

                if not sqp_url or sqp_url in seen_sqp_urls:
                    continue
                seen_sqp_urls.add(sqp_url)

                eff_year = year or extract_year(f"{page_url} {sqp_url}", 0)
                sqp_name = Path(urlparse(sqp_url).path).name or f"{exam}_{subject}_{eff_year}_sqp.pdf"
                sqp_path = download_pdf(cbse_session, sqp_url, PDF_DIR / exam / f"{eff_year}_{sqp_name}", timeout=CBSE_REQUEST_TIMEOUT)
                if not sqp_path:
                    continue
                downloaded_count += 1

                qs, _ = extract_pdf_questions_and_media(
                    sqp_path, exam, subject, eff_year, is_marking_scheme=False, paper_kind="SQP"
                )

                ms_map: dict[int, list[MarkingStep]] = {}
                if ms_url:
                    ms_name = Path(urlparse(ms_url).path).name or f"{exam}_{subject}_{eff_year}_ms.pdf"
                    ms_path = download_pdf(cbse_session, ms_url, PDF_DIR / exam / f"{eff_year}_{ms_name}", timeout=CBSE_REQUEST_TIMEOUT)
                    if ms_path:
                        _, ms_map = extract_pdf_questions_and_media(
                            ms_path, exam, subject, eff_year, is_marking_scheme=True, paper_kind="SQP"
                        )

                for idx, q in enumerate(qs, start=1):
                    if idx in ms_map:
                        q.marking_steps = [
                            MarkingStep(
                                question_id=q.id,
                                step_number=s.step_number,
                                step_text=s.step_text,
                                marks_allocated=s.marks_allocated,
                            )
                            for s in ms_map[idx]
                        ]
                all_records.extend(qs)

        log.info(
            "Source [Official CBSE %s SQP PDFs 2015-2026] -> %d questions (%d PDFs)",
            exam,
            sum(1 for r in all_records if r.exam == exam),
            downloaded_count,
        )

    board_qs, _ = _scrape_cbse_board_archive(cbse_session)
    all_records.extend(board_qs)

    return all_records


def _extract_nta_answer_key_map(pdf_path: Path) -> dict[str, str]:
    """
    Parse official NTA Final Answer Key PDFs mapping NTA Question ID ->
    Correct Option ID (or Section B numerical value).
    """
    key_map: dict[str, str] = {}
    if not pdf_path.exists() or pdf_path.stat().st_size > NTA_PDF_MAX_BYTES:
        return key_map
    deadline = time.monotonic() + NTA_PDF_PARSE_TIMEOUT_SEC
    try:
        doc = fitz.open(pdf_path)
    except Exception:
        return key_map
    try:
        pair_re = re.compile(r"\b(\d{9,12})\s+([\d\.\-]{1,12}|DROP|CANCELLED|BONUS)\b", flags=re.I)
        for page in doc:
            if time.monotonic() > deadline:
                break
            txt = page.get_text("text") or ""
            for m in pair_re.finditer(txt):
                qid, ans = m.group(1), m.group(2).strip()
                if qid not in key_map and ans:
                    key_map[qid] = ans
    except Exception:
        pass
    finally:
        try:
            doc.close()
        except Exception:
            pass
    return key_map


def _crop_nta_question_webp(
    page: fitz.Page,
    clip_rect: fitz.Rect,
    exam: str,
    stem_id: str,
) -> str:
    """
    Auto-crop a question bounding box containing embedded graphics, vector drawings,
    or dense math/chemistry notation to a crisp 165 DPI WebP for Fokused's Zoomable Lightbox.
    """
    try:
        rect = clip_rect & page.rect
        if rect.is_empty or rect.width < 60 or rect.height < 30:
            return ""
        pix = page.get_pixmap(clip=rect, dpi=NTA_CROP_DPI, colorspace=fitz.csRGB, alpha=False)
        with Image.open(io.BytesIO(pix.tobytes("png"))) as img:
            out_path = MEDIA_DIR / exam / f"{stem_id}.webp"
            if save_image_as_webp(img, out_path):
                return f"images/{stem_id}.webp"
    except Exception:
        pass
    return ""


def _parse_shift_key(text: str, year_fallback: int = 0) -> tuple[int, str, str, str]:
    """Normalize NTA PDF title/URL into (year, session, date, shift) for QP <-> Answer Key pairing."""
    low = clean_whitespace(text).lower()
    yr = extract_year(low, year_fallback)
    sess = "s2" if ("session 2" in low or "session-2" in low or "apr" in low or "phase 2" in low) else ("s1" if ("session 1" in low or "session-1" in low or "jan" in low or "feb" in low or "phase 1" in low) else "")
    m_date = re.search(r"(\d{1,2})\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|\b(\d{1,2}[.\-/]\d{1,2}[.\-/]\d{2,4})\b", low)
    dt = m_date.group(0).replace(" ", "") if m_date else ""
    shift = "shift2" if ("shift 2" in low or "shift-2" in low or "evening" in low or "s2" in low or "afternoon" in low) else ("shift1" if ("shift 1" in low or "shift-1" in low or "morning" in low or "s1" in low) else "")
    return (yr, sess, dt, shift)


def _extract_nta_pdf_with_crops(
    pdf_path: Path,
    exam: str,
    year: int,
    answer_key_map: dict[str, str],
) -> list[QuestionRecord]:
    """
    Extract NTA Question Paper PDFs (JEE Main Paper 1 & NEET UG English):
    - Parses Question ID, Option 1-4 ID, and Section B numerical answers
    - Matches answers against the shift's Final Answer Key PDF
    - Auto-crops diagram / vector / dense-math bounding boxes to 165 DPI WebP
    """
    records: list[QuestionRecord] = []
    if not pdf_path.exists() or pdf_path.stat().st_size > NTA_PDF_MAX_BYTES:
        return records
    try:
        doc = fitz.open(pdf_path)
    except Exception as exc:
        log.debug("[NTA] PyMuPDF failed opening %s: %s", pdf_path.name, exc)
        return records

    deadline = time.monotonic() + NTA_PDF_PARSE_TIMEOUT_SEC
    heavy_math_re = re.compile(r"[∫∑∏√∞≈≠≤≥±∂∇αβγδεθλμπρστωΩ→⇒⇔]|\\frac|\\int|\\sum")
    q_id_re = re.compile(r"Question\s*ID\s*[:\-]?\s*(\d{8,12})", flags=re.I)
    opt_id_re = re.compile(r"Option\s*([1-4])\s*ID\s*[:\-]?\s*(\d{8,12})", flags=re.I)

    try:
        for page_idx, page in enumerate(doc):
            if time.monotonic() > deadline:
                log.info("[NTA] Parse timeout (%ss) on %s — keeping %d questions", NTA_PDF_PARSE_TIMEOUT_SEC, pdf_path.name, len(records))
                break
            page_text = page.get_text("text") or ""
            if len(page_text.strip()) < 20 and page.get_images(full=False):
                try:
                    pix = page.get_pixmap(dpi=150, colorspace=fitz.csRGB)
                    with Image.open(io.BytesIO(pix.tobytes("png"))) as scan_img:
                        ocr_txt = run_ocr_on_image(scan_img)
                        if len(ocr_txt) > len(page_text):
                            page_text = ocr_txt
                except Exception:
                    pass

            has_drawings = len(page.get_drawings()) >= 3
            has_images = bool(page.get_images(full=False))
            blocks = [b for b in page.get_text("blocks") if len(b) >= 5 and isinstance(b[4], str) and b[4].strip()]
            # Split NTA official response/question sheet blocks by Question ID markers when available
            qid_matches = list(q_id_re.finditer(page_text))
            if qid_matches:
                for m_idx, qm in enumerate(qid_matches):
                    nta_qid = qm.group(1)
                    start = qm.start()
                    end = qid_matches[m_idx + 1].start() if m_idx + 1 < len(qid_matches) else len(page_text)
                    chunk = page_text[start:end]
                    opt_id_map: dict[str, str] = {}
                    for om in opt_id_re.finditer(chunk):
                        num = om.group(1)
                        letter = {"1": "A", "2": "B", "3": "C", "4": "D"}.get(num, num)
                        opt_id_map[letter] = om.group(2)

                    stem_text = normalize_latex(chunk)
                    if len(stem_text) < 16:
                        continue
                    stem, opts = parse_mcq_from_ocr(stem_text)
                    ans_val = answer_key_map.get(nta_qid, "")
                    correct_opt = ""
                    if ans_val:
                        for let, oid in opt_id_map.items():
                            if oid == ans_val:
                                correct_opt = let
                                break
                        if not correct_opt:
                            correct_opt = _normalize_option_letter(ans_val) if opts else ""

                    # Locate bounding rect around this Question ID for diagram/heavy-math auto-crop
                    img_rel = ""
                    if has_images or has_drawings or len(heavy_math_re.findall(stem_text)) >= 3:
                        hits = page.search_for(nta_qid)
                        if hits:
                            y0 = max(20.0, hits[0].y0 - 20.0)
                            next_y = page.rect.height - 20.0
                            if m_idx + 1 < len(qid_matches):
                                nh = page.search_for(qid_matches[m_idx + 1].group(1))
                                if nh and nh[0].y0 > y0 + 40:
                                    next_y = min(next_y, nh[0].y0 - 6.0)
                            clip = fitz.Rect(20.0, y0, page.rect.width - 20.0, next_y)
                            cid = stable_id(f"nta_crop_{exam}", pdf_path.stem, page_idx, nta_qid)
                            img_rel = _crop_nta_question_webp(page, clip, exam, cid)

                    subj = normalize_subject(
                        "Biology" if (exam == "neet_ug" and any(k in stem_text.lower() for k in ("dna", "rna", "cell", "plant", "hormone", "enzyme", "gene", "ecology", "species", "mitosis")))
                        else ("Chemistry" if any(k in stem_text.lower() for k in ("molar", "reaction", "bond", "orbital", "acid", "alkane", "benzene", "enthalpy", "ph "))
                        else ("Mathematics" if (exam == "jee_main" and any(k in stem_text.lower() for k in ("matrix", "integral", "derivative", "circle", "parabola", "probability", "vector")))
                        else "Physics")),
                        exam,
                    )
                    chapter = _infer_chapter_from_text(stem_text, subj, "General")
                    qid = stable_id(f"nta_{exam}", pdf_path.stem, year, nta_qid)
                    qtype = "MCQ" if (opts or opt_id_map) else "INTEGER"
                    records.append(
                        QuestionRecord(
                            id=qid,
                            exam=exam,
                            subject=subj,
                            chapter=chapter,
                            question_text=stem if opts else stem_text,
                            image_url=img_rel,
                            options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                            correct_answer=correct_opt or ans_val,
                            correct_option=correct_opt,
                            answer_key=ans_val or correct_opt,
                            year=year,
                            marks=4,
                            qtype=qtype,
                        )
                    )
            else:
                # Fallback block-based extraction for non-ID official booklets
                qs, _ = extract_pdf_questions_and_media(
                    pdf_path, exam=exam, subject="Physics", year=year, is_marking_scheme=False, paper_kind="NTA"
                )
                records.extend(qs)
                break
    except Exception as exc:
        log.debug("[NTA] Parse error on %s: %s", pdf_path.name, exc)
    finally:
        try:
            doc.close()
        except Exception:
            pass
    return records


def scrape_nta_downloads_portal(target_exams: set[str]) -> list[QuestionRecord]:
    """
    Updated official NTA downloads portal fetcher (https://nta.gov.in/downloads/).
    Filters strictly to:
      - JEE Main: Paper 1 (B.E./B.Tech ONLY — skips B.Arch/B.Planning), English ONLY, 2019–2026
      - NEET UG: English ONLY, through 2026
    Pairs Question Paper PDFs with Final Answer Key PDFs by (year, session, date, shift),
    uses ThreadPoolExecutor(max_workers=6) with thread-local sessions, (8,15) timeouts,
    25 MB PDF cap, 25s parse deadline, and a hard 45-minute total time budget per pack.
    """
    records: list[QuestionRecord] = []
    portal_urls = [
        NTA_PORTAL_URL,
        "https://nta.gov.in/downloads",
        "https://jeemain.nta.nic.in/",
        "https://neet.nta.nic.in/",
    ]
    sess = get_thread_session(retries=2, backoff=0.6)
    qp_links: dict[str, list[tuple[str, str, int]]] = {"jee_main": [], "neet_ug": []}
    ak_links: dict[str, list[tuple[str, str, int]]] = {"jee_main": [], "neet_ug": []}
    seen_urls: set[str] = set()

    for purl in portal_urls:
        try:
            resp = sess.get(purl, timeout=NTA_REQUEST_TIMEOUT)
            if resp.status_code != 200:
                log.info("[NTA] %s returned HTTP %d", purl, resp.status_code)
                continue
        except Exception as exc:
            log.info("[NTA] %s unreachable (%s) — continuing", purl, exc)
            continue

        soup = BeautifulSoup(resp.text, "lxml")
        for a_tag in soup.find_all("a", href=True):
            href = urljoin(purl, a_tag["href"].strip())
            if href in seen_urls or not href.lower().endswith(".pdf"):
                continue
            row_ctx = a_tag.find_parent("tr").get_text(" ", strip=True) if a_tag.find_parent("tr") else ""
            ctx = clean_whitespace(f"{row_ctx} {a_tag.get_text(' ', strip=True)} {href}")
            low = ctx.lower()

            # Language guardrail: English ONLY
            if any(lang in low for lang in ("hindi", "gujarati", "bengali", "tamil", "telugu", "marathi", "odia", "kannada", "malayalam", "punjabi", "urdu", "assamese")):
                continue
            # Skip non-paper documents
            if any(skip in low for skip in ("admit", "bulletin", "syllabus", "schedule", "result", "press", "notice", "brochure")):
                continue

            exam = ""
            if "jee" in low and ("main" in low or "paper 1" in low or "b.e" in low or "b.tech" in low or "jeemain" in low):
                # Paper 1 B.E./B.Tech ONLY — skip B.Arch / B.Planning / Paper 2
                if any(p2 in low for p2 in ("b.arch", "b.plan", "paper 2", "paper-2", "paper ii", "architecture", "planning")):
                    continue
                exam = "jee_main"
            elif "neet" in low:
                exam = "neet_ug"
            if not exam or exam not in target_exams:
                continue

            yr = extract_year(low, 0)
            if yr and not (NTA_MIN_YEAR <= yr <= NTA_MAX_YEAR):
                continue

            seen_urls.add(href)
            if "answer key" in low or "final key" in low or "answerkey" in low or "anskey" in low:
                ak_links[exam].append((href, ctx, yr))
            elif "question" in low or "paper" in low or "booklet" in low or "pyq" in low:
                qp_links[exam].append((href, ctx, yr))

    for exam in ("jee_main", "neet_ug"):
        if exam not in target_exams:
            continue
        stage_start = time.monotonic()
        stage_deadline = stage_start + NTA_TIME_BUDGET_SEC
        log.info("[NTA:%s] Discovered %d QP PDFs & %d Answer Key PDFs (budget 45m)", exam, len(qp_links[exam]), len(ak_links[exam]))
        if not qp_links[exam]:
            continue

        def _dl_nta(item: tuple[str, str, int], tag: str) -> tuple[tuple[str, str, int], Path | None]:
            url_i, _, yr_i = item
            ls = get_thread_session(retries=1, backoff=0.3)
            fname = Path(urlparse(url_i).path).name or f"{tag}_{stable_id(url_i)}.pdf"
            p = download_pdf(
                ls, url_i, PDF_DIR / f"nta_{exam}_{tag}" / f"{yr_i}_{fname}",
                timeout=NTA_REQUEST_TIMEOUT,
                max_bytes=NTA_PDF_MAX_BYTES,
                stream_deadline_sec=NTA_STREAM_DEADLINE_SEC,
            )
            return item, p

        # Download & parse Answer Keys first to build shift lookup map
        ak_by_shift: dict[tuple[int, str, str, str], dict[str, str]] = {}
        with ThreadPoolExecutor(max_workers=NTA_DOWNLOAD_WORKERS) as pool:
            futs = [pool.submit(_dl_nta, it, "ak") for it in ak_links[exam]]
            for fut in as_completed(futs):
                if time.monotonic() >= stage_deadline:
                    log.warning("[NTA:%s] 45-minute budget reached during Answer Keys — exiting cleanly", exam)
                    break
                try:
                    (_, ctx, yr), p = fut.result()
                except Exception:
                    continue
                if p:
                    skey = _parse_shift_key(ctx, yr)
                    ak_map = _extract_nta_answer_key_map(p)
                    if ak_map:
                        ak_by_shift[skey] = ak_map

        # Download & parse Question Papers paired with matched shift Answer Keys
        done_cnt = 0
        with ThreadPoolExecutor(max_workers=NTA_DOWNLOAD_WORKERS) as pool:
            futs = [pool.submit(_dl_nta, it, "qp") for it in qp_links[exam]]
            for fut in as_completed(futs):
                if time.monotonic() >= stage_deadline:
                    log.warning("[NTA:%s] 45-minute budget reached after %d QPs — keeping extracted questions!", exam, done_cnt)
                    break
                try:
                    (_, ctx, yr), p = fut.result()
                except Exception:
                    continue
                if not p:
                    continue
                skey = _parse_shift_key(ctx, yr)
                ak_map = ak_by_shift.get(skey, {})
                extracted = _extract_nta_pdf_with_crops(p, exam, yr, ak_map)
                records.extend(extracted)
                done_cnt += 1
                if done_cnt % 10 == 0:
                    log.info("[NTA:%s] Processed %d QPs (%d questions) in %.1fm / 45.0m", exam, done_cnt, len(records), (time.monotonic() - stage_start) / 60.0)

    log.info("[NTA] Total extracted from official portal -> %d questions", len(records))
    return records


# ---------------------------------------------------------------------------
# Deduplication & Semantic Clustering
# ---------------------------------------------------------------------------

def _record_richness_score(rec: QuestionRecord) -> int:
    """Rank duplicate candidates so Smart Deduplication keeps the richest record."""
    return (
        min(len(rec.marking_steps), 6) * 4
        + (3 if rec.explanation else 0)
        + (4 if (rec.correct_option or rec.correct_answer) else 0)
        + (3 if rec.options_json else 0)
        + (3 if rec.image_url else 0)
        + (2 if rec.chapter and rec.chapter != "General" else 0)
        + (1 if "$" in rec.question_text else 0)
        + (1 if rec.year > 0 else 0)
    )


def deduplicate_questions(records: list[QuestionRecord]) -> list[QuestionRecord]:
    """
    Smart deduplication (keep richest record + merge missing metadata across duplicates).
    Prioritizes worked solutions/marking schemes, verified answer keys, NCERT/chapter tags,
    and clean LaTeX/WebP diagrams while preserving repeats across different known years.
    """
    best_by_sig: dict[str, QuestionRecord] = {}
    for rec in records:
        norm_text = re.sub(r"\W+", "", rec.question_text.lower())
        if len(norm_text) < 10 and not rec.image_url:
            continue
        text_hash = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()
        sig = f"{rec.exam}|{rec.year if rec.year > 0 else 'any'}|{text_hash}"
        prev = best_by_sig.get(sig)
        if prev is None:
            best_by_sig[sig] = rec
            continue
        winner, donor = (rec, prev) if _record_richness_score(rec) > _record_richness_score(prev) else (prev, rec)
        # Merge missing high-value fields from the duplicate donor into the winning record
        if not winner.options_json and donor.options_json:
            winner.options_json = donor.options_json
        if not winner.correct_option and donor.correct_option:
            winner.correct_option = donor.correct_option
        if not winner.correct_answer and donor.correct_answer:
            winner.correct_answer = donor.correct_answer
        if not winner.answer_key and donor.answer_key:
            winner.answer_key = donor.answer_key
        if not winner.explanation and donor.explanation:
            winner.explanation = donor.explanation
        elif donor.explanation and "NCERT:" in donor.explanation and "NCERT:" not in winner.explanation:
            winner.explanation = f"{winner.explanation}\n{donor.explanation}".strip()
        if not winner.marking_steps and donor.marking_steps:
            winner.marking_steps = [
                MarkingStep(
                    question_id=winner.id,
                    step_number=s.step_number,
                    step_text=s.step_text,
                    marks_allocated=s.marks_allocated,
                )
                for s in donor.marking_steps
            ]
        if not winner.image_url and donor.image_url:
            winner.image_url = donor.image_url
        if (not winner.chapter or winner.chapter == "General") and donor.chapter and donor.chapter != "General":
            winner.chapter = donor.chapter
        if winner.year == 0 and donor.year > 0:
            winner.year = donor.year
        best_by_sig[sig] = winner
    return list(best_by_sig.values())


class UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.rank[ra] < self.rank[rb]:
            self.parent[ra] = rb
        elif self.rank[ra] > self.rank[rb]:
            self.parent[rb] = ra
        else:
            self.parent[rb] = ra
            self.rank[ra] += 1


def derive_concept_name(texts: list[str], fallback_chapter: str) -> str:
    """Derive a concise readable concept label from a cluster of question texts."""
    cleaned_words: list[str] = []
    for txt in texts[:15]:
        no_latex = re.sub(r"\$[^$]*\$", " ", txt)
        no_tags = re.sub(r"\[[^\]]*\]", " ", no_latex)
        tokens = re.findall(r"[A-Za-z]{3,}", no_tags.lower())
        cleaned_words.extend(t for t in tokens if t not in STOPWORDS)
    if not cleaned_words:
        return fallback_chapter
    top = [word.title() for word, _ in Counter(cleaned_words).most_common(4)]
    return " · ".join(top) if top else fallback_chapter


def load_hf_jeebench() -> list[QuestionRecord]:
    """[HF-JEE] Ingest open non-gated daman1209arora/jeebench Physics/Math/Chemistry problems."""
    repo_id = "daman1209arora/jeebench"
    try:
        from datasets import load_dataset
    except Exception:
        return []
    records: list[QuestionRecord] = []
    try:
        log.info("[HF-JEE] Loading %s ...", repo_id)
        ds_dict = load_dataset(repo_id)
        for split_name, ds in ds_dict.items():
            for idx, row in enumerate(ds):
                if not isinstance(row, dict):
                    continue
                lm = {str(k).lower(): v for k, v in row.items()}
                qtext = _strip_footer_and_garbage(normalize_latex(_safe_str(lm.get("question") or lm.get("problem"))))
                if len(qtext) < 12:
                    continue
                subj_raw = _safe_str(lm.get("subject"))
                subject = normalize_subject(subj_raw, "jee_main")
                if subject not in {"Physics", "Chemistry", "Mathematics"}:
                    continue
                opts = _extract_flat_options(lm)
                if not opts:
                    stem, parsed_o = _parse_mcq_from_prompt(qtext)
                    if parsed_o:
                        qtext = stem
                        opts = parsed_o
                ans = _safe_str(lm.get("gold") or lm.get("answer") or lm.get("correct_answer")).strip()
                correct_opt = _normalize_option_letter(ans) if opts else ""
                year = extract_year(_safe_str(lm.get("year") or lm.get("source")), fallback=0)
                chapter = normalize_chapter(_infer_chapter_from_text(qtext, subject, "General"), subject)
                qid = stable_id("hf_jeebench", split_name, idx, qtext[:100])
                rec = QuestionRecord(
                    id=qid,
                    exam="jee_main",
                    subject=subject,
                    chapter=chapter,
                    question_text=qtext,
                    options_json=json.dumps(opts, ensure_ascii=False) if opts else "",
                    correct_answer=correct_opt or ans,
                    correct_option=correct_opt,
                    answer_key=ans or correct_opt,
                    year=year,
                    marks=4,
                    qtype="PRACTICE_MCQ" if opts else "PRACTICE_INTEGER",
                )
                if _is_clean_question(rec):
                    records.append(rec)
    except Exception as exc:
        log.warning("[HF-JEE] Failed loading %s: %s", repo_id, exc)
    log.info("[HF-JEE] Source [%s] -> %d practice/benchmark questions", repo_id, len(records))
    return records


def _classify_generic_chapters_with_embeddings(
    model: Any,
    records: list[QuestionRecord],
) -> int:
    """
    Use BAAI/bge-small-en-v1.5 cosine similarity ONLY on records whose chapter is
    still missing/generic ('General', 'Biology (test)', 'Mathematics (2)', etc.).
    Strictly subject-locked, requires top_score >= 0.48 and margin >= 0.04,
    otherwise places in 'Miscellaneous (<Subject>)'.
    """
    fixed = 0
    by_subj: dict[str, list[QuestionRecord]] = defaultdict(list)
    for r in records:
        if not r.chapter or GENERIC_CHAPTER_RE.match(r.chapter.strip()):
            by_subj[r.subject].append(r)

    for subject, items in by_subj.items():
        canon_map = CANONICAL_CHAPTER_CONCEPTS.get(subject)
        if not canon_map:
            for r in items:
                r.chapter = f"Miscellaneous ({subject})"
                fixed += 1
            continue
        if subject not in _CHAPTER_EMBED_CACHE:
            names = list(canon_map.keys())
            descs = [f"{name}: {canon_map[name]}" for name in names]
            embs = model.encode(
                descs,
                batch_size=32,
                normalize_embeddings=True,
                show_progress_bar=False,
                convert_to_numpy=True,
            ).astype(np.float32, copy=False)
            _CHAPTER_EMBED_CACHE[subject] = (names, embs)
        names, ref_embs = _CHAPTER_EMBED_CACHE[subject]

        q_texts = [r.question_text[:512] for r in items]
        q_embs = model.encode(
            q_texts,
            batch_size=EMBED_BATCH_SIZE,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        ).astype(np.float32, copy=False)
        sims = q_embs @ ref_embs.T
        for row_idx, r in enumerate(items):
            scores = sims[row_idx]
            order = np.argsort(scores)[::-1]
            top_score = float(scores[order[0]])
            second_score = float(scores[order[1]]) if len(order) > 1 else 0.0
            is_cbse = r.exam.startswith("cbse")
            min_score = 0.42 if is_cbse else 0.48
            min_margin = 0.02 if is_cbse else 0.04
            if top_score >= min_score and (top_score - second_score) >= min_margin:
                r.chapter = names[int(order[0])]
            else:
                r.chapter = f"Miscellaneous ({subject})"
            fixed += 1
    return fixed


def cluster_and_analyze(records_by_exam: dict[str, list[QuestionRecord]]) -> dict[str, list[ConceptAnalytics]]:
    """
    Embed questions per (exam, subject, chapter) using BAAI/bge-small-en-v1.5
    and cluster semantically similar questions with cosine similarity > 0.82.
    """
    from sentence_transformers import SentenceTransformer

    total_q = sum(len(v) for v in records_by_exam.values())
    if total_q == 0:
        return {exam: [] for exam in PACK_META}

    log.info("Loading embedding model %s on CPU ...", EMBEDDING_MODEL)
    model = SentenceTransformer(EMBEDDING_MODEL, device="cpu")

    analytics_by_exam: dict[str, list[ConceptAnalytics]] = {}

    for exam, records in records_by_exam.items():
        if not records:
            analytics_by_exam[exam] = []
            continue

        # Run strict subject-locked embedding classification on generic/dump chapters BEFORE clustering!
        reclassified = _classify_generic_chapters_with_embeddings(model, records)
        if reclassified:
            log.info("  -> %s: classified %d generic-chapter records (confidence margin >= 0.04)", exam, reclassified)

        all_exam_years = sorted({r.year for r in records if r.year > 0})
        year_span = max(len(all_exam_years), 1)

        groups: dict[tuple[str, str], list[int]] = defaultdict(list)
        for idx, rec in enumerate(records):
            groups[(rec.subject, rec.chapter)].append(idx)

        log.info("Clustering %s: %d questions across %d (subject, chapter) groups", exam, len(records), len(groups))
        analytics_list: list[ConceptAnalytics] = []

        for (subject, chapter), indices in groups.items():
            n = len(indices)
            if n == 1:
                rec = records[indices[0]]
                cid = stable_id(f"{exam}_c", subject, chapter, rec.id)
                years = [rec.year] if rec.year > 0 else []
                cname = derive_concept_name([rec.question_text], chapter)
                years_json = json.dumps(years)
                prob = round(min(1.0, len(years) / year_span), 4) if years else 0.0

                rec.concept_cluster_id = cid
                rec.concept_name = cname
                rec.repeat_count = 1
                rec.years_asked = years_json

                analytics_list.append(
                    ConceptAnalytics(
                        concept_cluster_id=cid,
                        subject=subject,
                        chapter=chapter,
                        concept_name=cname,
                        total_repeats=1,
                        years_list=years_json,
                        repetition_probability=prob,
                    )
                )
                continue

            # Embed normalized question texts for this chapter
            texts = [records[i].question_text[:512] for i in indices]
            embeddings = model.encode(
                texts,
                batch_size=EMBED_BATCH_SIZE,
                normalize_embeddings=True,
                show_progress_bar=False,
                convert_to_numpy=True,
            ).astype(np.float32, copy=False)

            # Chunked cosine similarity matrix multiplication (bounded RAM)
            uf = UnionFind(n)
            for start in range(0, n, SIM_CHUNK_SIZE):
                end = min(start + SIM_CHUNK_SIZE, n)
                # Compute similarity against [start:n] to only check upper triangle
                sim_block = embeddings[start:end] @ embeddings[start:n].T
                rows, cols = np.where(sim_block > SIMILARITY_THRESHOLD)
                for r_off, c_off in zip(rows.tolist(), cols.tolist()):
                    i_local = start + r_off
                    j_local = start + c_off
                    if j_local > i_local:
                        uf.union(i_local, j_local)

            clusters: dict[int, list[int]] = defaultdict(list)
            for local_idx in range(n):
                clusters[uf.find(local_idx)].append(indices[local_idx])

            for member_indices in clusters.values():
                members = [records[i] for i in member_indices]
                member_years = sorted({m.year for m in members if m.year > 0})
                years_json = json.dumps(member_years)
                total_repeats = len(members)
                concept_name = derive_concept_name([m.question_text for m in members], chapter)

                seed_ids = sorted(m.id for m in members)
                cluster_id = stable_id(f"{exam}_c", subject, chapter, seed_ids[0])

                # Probability reflects recurrence ratio across distinct observed exam years
                distinct_year_ratio = (len(member_years) / year_span) if member_years else (1.0 / year_span)
                rep_prob = round(min(1.0, distinct_year_ratio), 4)

                for m in members:
                    m.concept_cluster_id = cluster_id
                    m.concept_name = concept_name
                    m.repeat_count = total_repeats
                    m.years_asked = years_json

                analytics_list.append(
                    ConceptAnalytics(
                        concept_cluster_id=cluster_id,
                        subject=subject,
                        chapter=chapter,
                        concept_name=concept_name,
                        total_repeats=total_repeats,
                        years_list=years_json,
                        repetition_probability=rep_prob,
                    )
                )

        analytics_by_exam[exam] = analytics_list
        multi_clusters = sum(1 for a in analytics_list if a.total_repeats > 1)
        log.info("  -> %s: %d concept clusters (%d with repeats > 1)", exam, len(analytics_list), multi_clusters)

    return analytics_by_exam


# ---------------------------------------------------------------------------
# SQLite Packaging & Manifest Generation
# ---------------------------------------------------------------------------

def build_pack_zip(
    exam: str,
    records: list[QuestionRecord],
    analytics: list[ConceptAnalytics],
) -> dict[str, Any]:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    db_path = BUILD_DIR / f"{exam}.db"
    if db_path.exists():
        db_path.unlink()

    # Global pack-wide duplicate PDF image hash purge (guarantees Dup PDF Img == 0 across Sets 1/2/3!)
    pdf_hash_by_rec: dict[str, str] = {}
    pdf_hash_counts: Counter[str] = Counter()
    for r in records:
        if not r.image_url:
            continue
        name_low = Path(r.image_url).name.lower()
        if not (("_img_" in name_low) or name_low.startswith("nta_crop_")):
            continue
        local_img = MEDIA_DIR / exam / Path(r.image_url).name
        if local_img.exists():
            ih = sha256_file(local_img)
            pdf_hash_by_rec[r.id] = ih
            pdf_hash_counts[ih] += 1
    dup_hashes = {h for h, cnt in pdf_hash_counts.items() if cnt > 1}
    if dup_hashes:
        stripped_cnt = 0
        for r in records:
            if pdf_hash_by_rec.get(r.id) in dup_hashes:
                r.image_url = ""
                if "[IMAGE]" in r.question_text.upper():
                    r.question_text = re.sub(r"\[IMAGE\]", "", r.question_text, flags=re.I).strip()
                stripped_cnt += 1
        log.info("[%s] Global PDF image dedupe stripped %d attachment(s) across %d duplicate hash(es)", exam, stripped_cnt, len(dup_hashes))

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)

        conn.executemany(
            """
            INSERT OR REPLACE INTO questions (
                id, exam, subject, chapter, question_text, image_url,
                options_json, correct_answer, correct_option, explanation, answer_key,
                year, marks, type, question_type,
                concept_name, concept_cluster_id, repeat_count, years_asked
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    r.correct_option or _normalize_option_letter(r.correct_answer),
                    r.explanation or (" ".join(s.step_text for s in r.marking_steps)[:2000] if r.marking_steps else ""),
                    r.answer_key or r.correct_answer,
                    r.year,
                    r.marks,
                    r.qtype if r.qtype.upper().startswith("PRACTICE") else ("MCQ" if (r.exam in {"jee_main", "neet_ug"} or bool(r.options_json)) else r.qtype),
                    "MCQ" if bool(r.options_json) else r.qtype,
                    r.concept_name,
                    r.concept_cluster_id,
                    r.repeat_count,
                    r.years_asked,
                )
                for r in records
            ],
        )

        ms_rows = [
            (s.question_id, s.step_number, s.step_text, s.marks_allocated)
            for r in records
            for s in r.marking_steps
        ]
        if ms_rows:
            conn.executemany(
                """
                INSERT INTO marking_schemes (
                    question_id, step_number, step_text, marks_allocated
                ) VALUES (?, ?, ?, ?)
                """,
                ms_rows,
            )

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

    filename = PACK_META[exam]["filename"]
    zip_path = ROOT_DIR / filename
    if zip_path.exists():
        zip_path.unlink()

    image_count = 0
    referenced_images = sorted({r.image_url for r in records if r.image_url})

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(db_path, arcname=f"{exam}.db")
        for img_rel in referenced_images:
            local_img = MEDIA_DIR / exam / Path(img_rel).name
            if local_img.exists():
                zf.write(local_img, arcname=img_rel)
                image_count += 1

    size_bytes = zip_path.stat().st_size
    checksum = sha256_file(zip_path)
    download_url = f"{RELEASE_BASE_URL}/{filename}"

    log.info(
        "Packaged %s: %d questions, %d marking steps, %d clusters, %d WebP images -> %.2f MB",
        filename,
        len(records),
        len(ms_rows),
        len(analytics),
        image_count,
        size_bytes / (1024 * 1024),
    )

    return {
        "id": exam,
        "name": PACK_META[exam]["name"],
        "filename": filename,
        "download_url": download_url,
        "size_bytes": size_bytes,
        "sha256": checksum,
        "schema_version": SCHEMA_VERSION,
        "question_count": len(records),
        "marking_scheme_count": len(ms_rows),
        "concept_cluster_count": len(analytics),
        "image_count": image_count,
    }


def write_manifest(packs: list[dict[str, Any]]) -> Path:
    manifest = {
        "version": VERSION,
        "last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repository": f"https://github.com/{REPO_OWNER}/{REPO_NAME}",
        "embedding_model": EMBEDDING_MODEL,
        "similarity_threshold": SIMILARITY_THRESHOLD,
        "packs": packs,
    }
    manifest_path = ROOT_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log.info("Generated %s", manifest_path)
    return manifest_path


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def write_pack_meta(meta: dict[str, Any]) -> Path:
    meta_path = ROOT_DIR / f"{meta['id']}.meta.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log.info("Generated %s", meta_path)
    return meta_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Fokused Offline SQLite PYQ Builder (schema v2)")
    parser.add_argument(
        "--pack",
        choices=["all", "cbse_10", "cbse_12", "jee_main", "neet_ug"],
        default="all",
        help="Build a single exam pack (with <pack>.meta.json) or all packs.",
    )
    args = parser.parse_args()
    selected_packs = list(PACK_META.keys()) if args.pack == "all" else [args.pack]
    selected_set = set(selected_packs)

    log.info("=== Fokused PYQ Builder (%s) | packs=%s ===", VERSION, ",".join(selected_packs))
    for d in (WORK_DIR, REPOS_DIR, PDF_DIR, MEDIA_DIR, BUILD_DIR):
        d.mkdir(parents=True, exist_ok=True)

    session = make_http_session()
    collected: list[QuestionRecord] = []

    # --- JEE Main pipeline (target: 10,000+ PYQs + tagged Practice boost) ---
    if "jee_main" in selected_set:
        collected.extend(load_hf_eqourse_jee_main())
        collected.extend(load_hf_abc8264_jee_chem())
        collected.extend(load_hf_pw_jee_2025_math())
        collected.extend(load_hf_ck0607_jee_2025())
        collected.extend(load_hf_jeebench())
        collected.extend(load_hostserver_jee_main())
        collected.extend(load_hf_nalanda_bench(target_exam="jee_main"))
        collected.extend(load_hf_jee_neet_benchmark(target_exam="jee_main"))

    # --- NEET UG pipeline (target: 6,000+ authentic PYQs; MedMCQA/synthetic excluded) ---
    if "neet_ug" in selected_set:
        collected.extend(load_hf_jee_neet_benchmark(target_exam="neet_ug"))
        collected.extend(load_hf_catchshubham_neet())
        collected.extend(load_hf_neet_dataset())
        collected.extend(load_hf_joyboseroy_neet())
        collected.extend(load_hf_nalanda_bench(target_exam="neet_ug"))

    # Shared Samkarya GitHub source (filtered to selected packs)
    sam_all = load_samkarya_questions()
    collected.extend([r for r in sam_all if r.exam in selected_set])

    # Official CBSE PDFs (only when building cbse_10 or cbse_12)
    if selected_set.intersection({"cbse_10", "cbse_12"}):
        cbse_all = scrape_cbse_pdfs(session)
        collected.extend([r for r in cbse_all if r.exam in selected_set])

    # Updated official NTA downloads portal (only when building jee_main or neet_ug)
    nta_targets = selected_set.intersection({"jee_main", "neet_ug"})
    if nta_targets:
        collected.extend(scrape_nta_downloads_portal(nta_targets))

    # Final v2.3.1 text sanitize + strict quality purge before deduplication & clustering
    cleaned_collected: list[QuestionRecord] = []
    purged_cnt = 0
    for rec in collected:
        if rec.exam not in selected_set:
            continue
        rec.question_text = _strip_footer_and_garbage(rec.question_text)
        if rec.options_json:
            try:
                om = json.loads(rec.options_json)
                if isinstance(om, dict):
                    om = {k: _strip_footer_and_garbage(str(v)) for k, v in om.items() if _strip_footer_and_garbage(str(v))}
                    rec.options_json = json.dumps(om, ensure_ascii=False) if om else ""
            except Exception:
                pass
        rec.chapter = normalize_chapter(rec.chapter, rec.subject)
        if _is_clean_question(rec):
            cleaned_collected.append(rec)
        else:
            purged_cnt += 1
    log.info("v2.3.1 purge removed %d corrupted/Hindi/glyph/dump records (%d clean kept)", purged_cnt, len(cleaned_collected))

    # Deduplicate (keep richest record) & partition strictly to selected packs
    unique = deduplicate_questions(cleaned_collected)
    log.info("Total clean: %d | After smart deduplication: %d", len(cleaned_collected), len(unique))

    records_by_exam: dict[str, list[QuestionRecord]] = {exam: [] for exam in selected_packs}
    for rec in unique:
        if rec.exam in records_by_exam:
            records_by_exam[rec.exam].append(rec)

    for exam, items in records_by_exam.items():
        if not items:
            log.warning("Exam pack '%s' has 0 questions — emitting empty schema-compliant database.", exam)

    # Semantic clustering & repetition analytics (per selected pack)
    analytics_by_exam = cluster_and_analyze(records_by_exam)

    # Build compressed SQLite database(s) + <pack>.meta.json
    packs_meta: list[dict[str, Any]] = []
    for exam in selected_packs:
        meta = build_pack_zip(exam, records_by_exam[exam], analytics_by_exam.get(exam, []))
        write_pack_meta(meta)
        packs_meta.append(meta)

    if args.pack == "all":
        write_manifest(packs_meta)

    # Clean up uncompressed intermediates
    shutil.rmtree(BUILD_DIR, ignore_errors=True)
    log.info("=== Build complete (%s) ===", ",".join(selected_packs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
