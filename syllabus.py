"""
Shared canonical NCERT/NTA syllabus definitions and zero-tolerance purity checks
for Fokused PYQ Databases (v3.0.0 Clean-Room Release).

Pure Python stdlib only (no ML/network imports) so builder.py, clean_generator.py,
and qa_gate.py stay strictly synchronized across all CI jobs.
"""

from __future__ import annotations

import re
from typing import Iterable

# ---------------------------------------------------------------------------
# Pack Metadata
# ---------------------------------------------------------------------------

PACK_META: dict[str, dict[str, str]] = {
    "cbse_10": {
        "name": "CBSE Class 10 Clean-Room Pack",
        "filename": "cbse_10.db.zip",
    },
    "cbse_12": {
        "name": "CBSE Class 12 Clean-Room Pack",
        "filename": "cbse_12.db.zip",
    },
    "jee_main": {
        "name": "JEE Main Clean-Room Pack",
        "filename": "jee_main.db.zip",
    },
    "neet_ug": {
        "name": "NEET UG Clean-Room Pack",
        "filename": "neet_ug.db.zip",
    },
}

ALL_PACKS: tuple[str, ...] = ("cbse_10", "cbse_12", "jee_main", "neet_ug")

# ---------------------------------------------------------------------------
# Complete Current Official NCERT / NTA Canonical Syllabi (No Miscellaneous!)
# Map: pack -> subject -> {canonical_chapter_name: concept_keywords}
# ---------------------------------------------------------------------------

_NTA_PHYSICS: dict[str, str] = {
    "Units & Measurements": "dimensional analysis significant figures vernier caliper screw gauge error propagation SI units",
    "Kinematics": "motion in a straight line velocity acceleration projectile motion relative velocity graph equation of motion",
    "Laws of Motion": "newton laws friction free body diagram pulley tension banked road centripetal force impulse momentum conservation",
    "Work, Energy & Power": "work energy theorem kinetic energy potential energy conservative force spring elastic collision power vertical circle",
    "Rotational Motion": "moment of inertia parallel axis perpendicular axis torque angular momentum rolling center of mass radius of gyration",
    "Gravitation": "kepler law escape velocity orbital velocity gravitational potential satellite acceleration due to gravity",
    "Properties of Solids & Liquids": "young modulus bulk modulus stress strain hooke law bernoulli theorem viscosity surface tension capillarity stokes law",
    "Thermodynamics": "carnot engine adiabatic isothermal isobaric isochoric entropy internal energy first law second law heat engine",
    "Kinetic Theory of Gases": "ideal gas rms speed degrees of freedom equipartition mean free path molar specific heat pressure",
    "Oscillations & Waves": "simple harmonic motion pendulum spring mass standing wave organ pipe beats wave equation resonance",
    "Electrostatics": "coulomb law electric dipole gauss law electric flux capacitor dielectric parallel plate potential energy point charge",
    "Current Electricity": "kirchhoff rule wheatstone bridge meter bridge ohm law drift velocity resistivity internal resistance emf resistor network",
    "Magnetic Effects of Current & Magnetism": "biot savart law ampere law lorentz force solenoid moving coil galvanometer magnetic dipole susceptibility bar magnet",
    "Electromagnetic Induction & Alternating Currents": "faraday law lenz law self inductance mutual inductance motional emf lcr resonance impedance power factor transformer",
    "Electromagnetic Waves": "displacement current maxwell equation spectrum radio microwave infrared ultraviolet xray gamma intensity",
    "Ray Optics & Optical Instruments": "snell law refraction convex lens concave mirror focal length prism critical angle total internal reflection microscope telescope",
    "Wave Optics": "young double slit interference diffraction huygens principle fringe width polarization brewster law coherent sources",
    "Dual Nature of Matter & Radiation": "photoelectric effect work function threshold frequency de broglie wavelength einstein equation stopping potential",
    "Atoms & Nuclei": "bohr model hydrogen spectrum rydberg energy level nuclear binding energy mass defect fission fusion radius",
    "Electronic Devices": "pn junction diode zener diode rectifier forward reverse bias band gap intrinsic extrinsic logic gate nand nor xor",
}

_NTA_CHEMISTRY: dict[str, str] = {
    "Some Basic Concepts in Chemistry": "mole concept stoichiometry limiting reagent molarity molality empirical formula molecular formula atomic mass",
    "Atomic Structure": "bohr model quantum numbers orbital electronic configuration pauli hund aufbau heisenberg uncertainty de broglie",
    "Chemical Bonding & Molecular Structure": "hybridization vsepr molecular orbital theory bond order dipole moment hydrogen bonding sigma pi resonance",
    "Chemical Thermodynamics": "enthalpy change hess law gibbs free energy entropy spontaneous reaction calorimetry internal energy born haber",
    "Solutions": "raoult law ideal solution azeotrope osmotic pressure vant hoff factor boiling point elevation freezing point depression",
    "Equilibrium": "le chatelier principle buffer henderson solubility product ksp kp kc conjugate acid base ph degree of dissociation",
    "Redox Reactions & Electrochemistry": "oxidation number balancing redox nernst equation faraday electrolysis molar conductance kohlrausch law emf galvanic cell",
    "Chemical Kinetics": "rate constant order of reaction first order half life arrhenius activation energy molecularity zero order rate law",
    "Classification of Elements & Periodicity": "ionization enthalpy electron gain enthalpy electronegativity atomic radius periodic trends diagonal relationship",
    "p-Block Elements": "group 13 14 15 16 17 18 boron carbon nitrogen oxygen halogen noble gas inert pair effect anomalous property",
    "d- & f-Block Elements": "lanthanoid contraction actinoid oxidation state permanganate dichromate catalytic property magnetic moment colored ion",
    "Coordination Compounds": "crystal field theory ligand chelate coordination number werner isomerism spectrochemical series hybridization",
    "Purification & Characterisation of Organic Compounds": "distillation chromatography kjeldahl carius dumas qualitative quantitative estimation element detection",
    "Some Basic Principles of Organic Chemistry": "iupac nomenclature inductive effect resonance hyperconjugation carbocation carbanion free radical isomerism stereochemistry",
    "Hydrocarbons": "alkane alkene alkyne benzene aromaticity markovnikov ozonolysis electrophilic substitution friedel crafts conformation",
    "Organic Compounds Containing Halogens": "sn1 sn2 mechanism haloalkane haloarene elimination zaitsev chiral optical activity grignard aryl halide",
    "Organic Compounds Containing Oxygen": "alcohol phenol ether aldehyde ketone carboxylic acid aldol cannizzaro reimer tiemann kolbe tollens fehling lucas",
    "Organic Compounds Containing Nitrogen": "amine aniline diazonium salt gabriel phthalimide hoffmann bromamide carbylamine basicity hinsberg coupling",
    "Biomolecules": "carbohydrate glucose amino acid zwitterion peptide protein denaturation enzyme dna rna nucleotide vitamin",
    "Principles Related to Practical Chemistry": "salt analysis cation anion flame test titration permanganate Mohr salt qualitative organic functional group test",
}

_NTA_MATH: dict[str, str] = {
    "Sets, Relations & Functions": "set union intersection equivalence relation reflexive symmetric transitive domain range bijective inverse composition",
    "Complex Numbers & Quadratic Equations": "argand plane modulus argument conjugate cube root of unity discriminant vieta roots quadratic equation",
    "Matrices & Determinants": "matrix inverse adjoint determinant cramer rule symmetric skew symmetric rank system of linear equations",
    "Permutations & Combinations": "factorial permutation combination circular arrangement grouping distribution identical objects fundamental counting",
    "Binomial Theorem": "binomial coefficient general term middle term remainder divisibility independent term pascal triangle",
    "Sequence & Series": "arithmetic progression geometric progression arithmetic geometric mean telescoping sum sigma notation",
    "Limit, Continuity & Differentiability": "limit l hospital continuity differentiability chain rule derivative maxima minima monotonicity tangent normal",
    "Integral Calculus": "indefinite integral definite integral integration by parts partial fraction king property area under curve substitution",
    "Differential Equations": "ordinary differential equation order degree variable separable homogeneous linear integrating factor",
    "Coordinate Geometry": "straight line slope distance circle tangent chord parabola focus directrix ellipse eccentricity hyperbola",
    "Three Dimensional Geometry": "direction cosine direction ratio equation of line skew lines shortest distance angle between lines",
    "Vector Algebra": "dot product cross product scalar triple product unit vector projection collinear coplanar vector",
    "Statistics & Probability": "mean median mode variance standard deviation bayes theorem conditional probability independent events random variable",
    "Trigonometry": "trigonometric identity compound angle multiple angle inverse trigonometric function principal value height distance",
}

_NEET_BIOLOGY: dict[str, str] = {
    "The Living World": "taxonomy binomial nomenclature taxonomic hierarchy genus family order class phylum kingdom",
    "Biological Classification": "monera protista fungi plantae animalia virus viroid prion lichen archaebacteria cyanobacterium mycoplasma",
    "Plant Kingdom": "algae bryophyte pteridophyte gymnosperm angiosperm chlorophyceae phaeophyceae rhodophyceae sporophyte gametophyte",
    "Animal Kingdom": "porifera cnidaria ctenophora platyhelminthes aschelminthes annelida arthropoda mollusca echinodermata chordata mammalia",
    "Morphology of Flowering Plants": "root stem leaf inflorescence flower aestivation placentation fruit seed fabaceae solanaceae liliaceae",
    "Anatomy of Flowering Plants": "meristematic tissue parenchyma collenchyma sclerenchyma xylem phloem stomata vascular bundle dicot monocot",
    "Structural Organisation in Animals": "epithelial connective muscular neural tissue frog morphology anatomy organ system",
    "Cell: The Unit of Life": "prokaryotic eukaryotic mitochondria ribosome golgi endoplasmic reticulum lysosome chloroplast plasma membrane nucleus",
    "Biomolecules": "amino acid protein lipid nucleic acid polysaccharide enzyme michaelis inhibition cofactor active site",
    "Cell Cycle & Cell Division": "interphase mitosis meiosis prophase metaphase anaphase telophase crossing over synapsis pachytene cytokinesis",
    "Photosynthesis in Higher Plants": "calvin cycle rubisco photosystem photophosphorylation c3 c4 pathway kranz anatomy photorespiration light reaction",
    "Respiration in Plants": "glycolysis krebs cycle electron transport chain oxidative phosphorylation respiratory quotient fermentation atp",
    "Plant Growth & Development": "auxin gibberellin cytokinin ethylene abscisic acid sigmoid growth differentiation dedifferentiation",
    "Breathing & Exchange of Gases": "alveoli tidal volume vital capacity oxygen dissociation curve bohr effect carbon dioxide transport",
    "Body Fluids & Circulation": "blood plasma erythropoiesis ecg cardiac cycle heart double circulation blood group lymph",
    "Excretory Products & Elimination": "nephron glomerular filtration counter current mechanism adh renin angiotensin micturition urea",
    "Locomotion & Movement": "sarcomere actin myosin sliding filament skeletal joint synovial vertebra muscle contraction",
    "Neural Control & Coordination": "neuron synapse resting action potential depolarization cerebellum cerebrum hypothalamus reflex",
    "Chemical Coordination & Integration": "pituitary thyroid parathyroid adrenal pancreas insulin glucagon hormone receptor mechanism",
    "Sexual Reproduction in Flowering Plants": "microsporogenesis megasporogenesis pollination double fertilization endosperm embryo apomixis polyembryony",
    "Human Reproduction": "spermatogenesis oogenesis menstrual cycle ovulation fertilization implantation placenta corpus luteum blastocyst",
    "Reproductive Health": "contraception iud mtp ivf zift gift amniocentesis sexually transmitted infection sterilization",
    "Principles of Inheritance & Variation": "mendel monohybrid dihybrid linkage recombination pedigree haemophilia down syndrome pleiotropy codominance",
    "Molecular Basis of Inheritance": "dna replication transcription translation genetic code lac operon histone nucleosome polymerase central dogma",
    "Evolution": "hardy weinberg natural selection darwin speciation adaptive radiation homologous analogous fossil",
    "Human Health & Disease": "immunity antibody vaccine malaria typhoid dengue aids cancer drug addiction allergen",
    "Microbes in Human Welfare": "fermentation antibiotic sewage treatment biogas biofertilizer biocontrol lactobacillus penicillium",
    "Biotechnology: Principles & Processes": "restriction enzyme plasmid pcr gel electrophoresis recombinant dna vector selectable marker ligation",
    "Biotechnology & Its Applications": "bt cotton rna interference gene therapy genetically engineered insulin molecular diagnosis transgenic",
    "Organisms & Populations": "population density growth logistic exponential mutualism commensalism parasitism predation competition",
    "Ecosystem": "productivity decomposition energy flow trophic level ecological pyramid food web biomass",
    "Biodiversity & Conservation": "species richness hotspot endemic in situ ex situ biosphere reserve national park extinction",
}

CANONICAL_SYLLABUS: dict[str, dict[str, dict[str, str]]] = {
    "jee_main": {
        "Physics": _NTA_PHYSICS,
        "Chemistry": _NTA_CHEMISTRY,
        "Mathematics": _NTA_MATH,
    },
    "neet_ug": {
        "Physics": _NTA_PHYSICS,
        "Chemistry": _NTA_CHEMISTRY,
        "Biology": _NEET_BIOLOGY,
    },
    "cbse_12": {
        "Physics": {
            "Electric Charges & Fields": "coulomb law electric field dipole gauss law electric flux linear surface volume charge",
            "Electrostatic Potential & Capacitance": "equipotential surface dipole potential capacitor parallel plate dielectric energy stored",
            "Current Electricity": "drift velocity ohm law resistivity kirchhoff rule wheatstone bridge internal resistance emf cells",
            "Moving Charges & Magnetism": "biot savart law ampere circuital law lorentz force solenoid moving coil galvanometer",
            "Magnetism & Matter": "bar magnet magnetic dipole susceptibility diamagnetic paramagnetic ferromagnetic domain",
            "Electromagnetic Induction": "faraday law lenz law motional emf self inductance mutual inductance energy in inductor",
            "Alternating Current": "rms value reactance impedance lcr series resonance power factor transformer ac generator",
            "Electromagnetic Waves": "displacement current maxwell equation spectrum radio microwave infrared ultraviolet xray gamma",
            "Ray Optics & Optical Instruments": "mirror formula lens maker formula snell law total internal reflection prism compound microscope telescope",
            "Wave Optics": "huygens principle young double slit interference fringe width single slit diffraction coherent sources",
            "Dual Nature of Radiation & Matter": "photoelectric effect einstein equation work function stopping potential de broglie wavelength",
            "Atoms": "rutherford bohr model hydrogen spectrum energy levels rydberg ionization excitation",
            "Nuclei": "nuclear size density mass defect binding energy per nucleon fission fusion",
            "Semiconductor Electronics": "energy band intrinsic extrinsic pn junction diode forward reverse bias rectifier",
        },
        "Chemistry": {
            "Solutions": "raoult law henry law colligative property osmotic pressure vant hoff elevation boiling depression freezing",
            "Electrochemistry": "nernst equation kohlrausch law molar conductivity faraday electrolysis fuel cell corrosion emf",
            "Chemical Kinetics": "rate law order molecularity integrated rate equation first order half life arrhenius activation energy",
            "d- & f-Block Elements": "transition element oxidation state colored ion magnetic moment lanthanoid contraction kmno4 k2cr2o7",
            "Coordination Compounds": "werner theory iupac ligand isomerism valence bond crystal field theory spectrochemical series",
            "Haloalkanes & Haloarenes": "sn1 sn2 mechanism optical activity chirality elimination electrophilic substitution haloarene",
            "Alcohols, Phenols & Ethers": "lucas test dehydration phenol acidity kolbe reimer tiemann williamson synthesis ether cleavage",
            "Aldehydes, Ketones & Carboxylic Acids": "nucleophilic addition aldol cannizzaro tollens fehling decarboxylation hell volhard zelinsky",
            "Amines": "gabriel phthalimide hoffmann bromamide basicity hinsberg carbylamine diazonium coupling reaction",
            "Biomolecules": "glucose fructose glycosidic peptide bond protein structure denaturation dna rna vitamin enzyme",
        },
        "Mathematics": {
            "Relations & Functions": "reflexive symmetric transitive equivalence one one onto bijective composition",
            "Inverse Trigonometric Functions": "principal value branch domain range arcsin arccos arctan trigonometric identity",
            "Matrices": "matrix multiplication transpose symmetric skew symmetric elementary operation invertible matrix",
            "Determinants": "cofactor minor adjoint inverse area of triangle consistent inconsistent linear equations",
            "Continuity & Differentiability": "continuity differentiability chain rule implicit logarithmic parametric second order derivative",
            "Application of Derivatives": "rate of change increasing decreasing local maxima minima absolute extremum",
            "Integrals": "indefinite definite substitution partial fraction integration by parts fundamental theorem",
            "Application of Integrals": "area under curve parabola circle ellipse line bounded region",
            "Differential Equations": "order degree general particular solution variable separable homogeneous linear integrating factor",
            "Vector Algebra": "position vector direction cosine dot product cross product projection unit vector",
            "Three Dimensional Geometry": "direction ratio vector cartesian equation of line angle skew lines shortest distance",
            "Linear Programming": "feasible region bounded unbounded corner point objective function maximization minimization",
            "Probability": "conditional probability multiplication theorem independent events bayes theorem random variable mean",
        },
        "Biology": {
            k: _NEET_BIOLOGY[k]
            for k in (
                "Sexual Reproduction in Flowering Plants",
                "Human Reproduction",
                "Reproductive Health",
                "Principles of Inheritance & Variation",
                "Molecular Basis of Inheritance",
                "Evolution",
                "Human Health & Disease",
                "Microbes in Human Welfare",
                "Biotechnology: Principles & Processes",
                "Biotechnology & Its Applications",
                "Organisms & Populations",
                "Ecosystem",
                "Biodiversity & Conservation",
            )
        },
    },
    "cbse_10": {
        "Mathematics": {
            "Real Numbers": "fundamental theorem of arithmetic prime factorization hcf lcm irrational proof root 2 root 3",
            "Polynomials": "zeroes quadratic polynomial sum product relation coefficient parabola graph",
            "Pair of Linear Equations in Two Variables": "substitution elimination consistent inconsistent intersecting parallel coincident lines",
            "Quadratic Equations": "factorization quadratic formula discriminant nature of roots real equal distinct",
            "Arithmetic Progressions": "common difference nth term sum of first n terms arithmetic progression",
            "Triangles": "basic proportionality theorem thales similarity aaa sas sss criteria",
            "Coordinate Geometry": "distance formula section formula midpoint collinear triangle points",
            "Introduction to Trigonometry": "sin cos tan cosec sec cot trigonometric ratios identities standard angles",
            "Some Applications of Trigonometry": "angle of elevation depression height distance tower building shadow",
            "Circles": "tangent perpendicular radius point of contact equal tangents from external point",
            "Areas Related to Circles": "sector segment arc length minor major area circle",
            "Surface Areas & Volumes": "combination of solids cylinder cone sphere hemisphere cube cuboid surface area volume",
            "Statistics": "mean assumed mean step deviation median mode grouped data cumulative frequency",
            "Probability": "classical probability equally likely event coin dice card complementary event",
        },
        "Science": {
            "Chemical Reactions & Equations": "balanced equation combination decomposition displacement double displacement redox corrosion rancidity",
            "Acids, Bases & Salts": "ph scale indicator neutralization bleaching powder baking soda washing soda plaster of paris",
            "Metals & Non-Metals": "reactivity series ionic bond extraction roasting calcination thermit corrosion galvanization alloy",
            "Carbon & Its Compounds": "covalent bonding homologous series functional group ethanol ethanoic acid esterification saponification soap micelle",
            "Life Processes": "autotrophic heterotrophic photosynthesis respiration alveoli nephron excretion xylem phloem heart double circulation",
            "Control & Coordination": "neuron synapse reflex arc cerebrum cerebellum auxin gibberellin cytokinin hormone insulin adrenaline",
            "How do Organisms Reproduce?": "fission budding fragmentation spore regeneration vegetative propagation pollination fertilization placenta contraception",
            "Heredity": "mendel monohybrid dihybrid dominant recessive trait genotype phenotype sex determination",
            "Light — Reflection & Refraction": "concave convex mirror spherical lens mirror formula lens formula refractive index snell law magnification power",
            "The Human Eye & Colourful World": "myopia hypermetropia presbyopia prism dispersion atmospheric refraction scattering tyndall effect rainbow",
            "Electricity": "ohm law resistance resistivity series parallel joule heating electric power kilowatt hour circuit",
            "Magnetic Effects of Electric Current": "magnetic field line right hand thumb rule solenoid electromagnet fleming left hand fuse earthing",
            "Our Environment": "ecosystem food chain trophic level ten percent law biomagnification ozone biodegradable",
        },
        "Social Science": {
            "The Rise of Nationalism in Europe": "french revolution napoleon giuseppe mazzini unification germany italy romanticism",
            "Nationalism in India": "satyagraha non cooperation civil disobedience salt march gandhi khilafat jallianwala bagh",
            "The Making of a Global World": "silk route trade conquest great depression bretton woods indentured labour",
            "Print Culture & the Modern World": "gutenberg printing press vernacular press martin luther censorship reading mania",
            "Resources & Development": "alluvial black red laterite soil erosion conservation land utilization sustainable development",
            "Forest & Wildlife Resources": "biodiversity endangered project tiger reserved protected forest community conservation",
            "Water Resources": "multi purpose river project dam rainwater harvesting scarcity conservation",
            "Agriculture": "kharif rabi zaid rice wheat tea coffee millet plantation primitive subsistence",
            "Minerals & Energy Resources": "iron ore manganese bauxite coal petroleum natural gas solar wind nuclear",
            "Manufacturing Industries": "cotton textile jute iron steel aluminium chemical cement industrial pollution",
            "Power Sharing": "belgium sri lanka majoritarianism horizontal vertical coalition community government",
            "Federalism": "union list state list concurrent list decentralization panchayati raj linguistic states",
            "Gender, Religion & Caste": "feminist secularism communalism caste politics representation",
            "Political Parties": "national state party election commission multi party system coalition reform",
            "Outcomes of Democracy": "accountability legitimacy economic growth inequality accommodation diversity",
            "Development": "per capita income human development index bmi infant mortality sustainability",
            "Sectors of the Indian Economy": "primary secondary tertiary gdp organized unorganized public private mgnrega",
            "Money & Credit": "barter reserve bank collateral formal informal credit self help group",
            "Globalisation & the Indian Economy": "mnc foreign trade liberalization privatization wto outsourcing investment",
        },
    },
}

# Precomputed valid chapter lookup per pack
def valid_chapters_for_pack(pack: str) -> dict[str, set[str]]:
    subj_map = CANONICAL_SYLLABUS.get(pack, {})
    return {subj: set(chaps.keys()) for subj, chaps in subj_map.items()}


def all_canonical_chapter_names() -> set[str]:
    names: set[str] = set()
    for subj_map in CANONICAL_SYLLABUS.values():
        for chaps in subj_map.values():
            names.update(chaps.keys())
    return names


# ---------------------------------------------------------------------------
# Zero-Tolerance Purity Rules (Shared by builder.py, clean_generator.py, qa_gate.py)
# ---------------------------------------------------------------------------

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
BAD_GLYPH_RE = re.compile(r"[■\ufffd]")
PUA_RE = re.compile(r"[\uE000-\uF8FF]")
LEAKED_META_RE = re.compile(
    r"(?:(?i:\.docx\b|\bSource\s*:|\bP\.?\s*T\.?\s*O\.?\b)|\bMS-)"
)
DEAD_IMAGE_TAG_RE = re.compile(r"\[IMAGE\]", re.IGNORECASE)
UNPAIRED_FIGURE_REF_RE = re.compile(
    r"(?:\[IMAGE\]"
    r"|\b(?:in\s+the\s+given\s+(?:figure|diagram|graph|circuit|chart|image)"
    r"|shown\s+in\s+the\s+(?:given\s+|adjacent\s+|adjoining\s+|following\s+)?(?:figure|diagram|graph|circuit|fig\.?)"
    r"|refer\s+to\s+the\s+(?:given\s+|adjacent\s+)?(?:figure|diagram|fig\.?)"
    r"|as\s+shown\s+in\s+fig(?:ure)?\.?"
    r"|see\s+the\s+(?:given\s+|adjacent\s+)?(?:figure|diagram|graph|circuit)"
    r"|from\s+the\s+given\s+(?:figure|diagram|graph|circuit))\b)",
    re.IGNORECASE,
)
# Raw LaTeX commands that MUST NEVER appear outside math delimiters
RAW_LATEX_CMD_RE = re.compile(
    r"\\(?:frac|dfrac|tfrac|sqrt|int|iint|oint|sum|prod|lim|binom|vec|hat|bar|"
    r"overline|underline|matrix|pmatrix|bmatrix|cases|begin|end)(?![A-Za-z])"
)
VALID_MCQ_ANSWER_SET = frozenset({"A", "B", "C", "D"})
NUMERIC_ANSWER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$")

# Strip valid math spans before scanning prose for raw unwrapped LaTeX
_MATH_SPAN_RE = re.compile(
    r"(\$\$(?:\\.|[^$\\])*\$\$|\$(?:\\.|[^$\\])+\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\))"
)


def strip_math_spans(text: str) -> str:
    """Replace valid $...$, $$...$$, \\(...\\), \\[...\\] spans with spaces."""
    if not text:
        return ""
    return _MATH_SPAN_RE.sub(" ", text)


def has_unwrapped_latex(text: str) -> bool:
    """Return True if raw LaTeX commands appear outside math delimiters."""
    if not text or "\\" not in text:
        return False
    outside = strip_math_spans(text)
    return bool(RAW_LATEX_CMD_RE.search(outside))


def is_valid_mcq_answer(ans: str) -> bool:
    return (ans or "").strip().upper() in VALID_MCQ_ANSWER_SET


def is_valid_numeric_answer(ans: str) -> bool:
    cleaned = (ans or "").strip().replace(",", "")
    if not cleaned:
        return False
    if cleaned.lower() in {"see explanation", "none", "null", "n/a", "na"}:
        return False
    return bool(NUMERIC_ANSWER_RE.match(cleaned))


def is_numerical_type(qtype: str) -> bool:
    low = (qtype or "").upper()
    return any(tok in low for tok in ("NUMERICAL", "NAT", "INTEGER"))


def is_subjective_type(qtype: str) -> bool:
    low = (qtype or "").upper()
    return "SUBJECTIVE" in low or low in {"SA", "LA", "VSA"}


def check_text_purity(text: str, check_unpaired_figure: bool = False) -> list[str]:
    """
    Return a list of zero-tolerance purity violation codes found in `text`.
    Empty list == completely clean.
    """
    if not text:
        return []
    violations: list[str] = []
    if DEVANAGARI_RE.search(text):
        violations.append("devanagari")
    if BAD_GLYPH_RE.search(text):
        violations.append("bad_glyph")
    if PUA_RE.search(text):
        violations.append("pua_glyph")
    if has_unwrapped_latex(text):
        violations.append("unwrapped_latex")
    if LEAKED_META_RE.search(text):
        violations.append("leaked_meta")
    if check_unpaired_figure and UNPAIRED_FIGURE_REF_RE.search(text):
        violations.append("unpaired_figure")
    return violations


def check_fields_purity(fields: Iterable[str], check_unpaired_figure: bool = False) -> list[str]:
    found: list[str] = []
    for text in fields:
        for v in check_text_purity(text, check_unpaired_figure=check_unpaired_figure):
            if v not in found:
                found.append(v)
    return found


def is_barcode_image_array(gray_arr) -> bool:
    """
    Lightweight pure-NumPy 1D barcode detector on a 2D uint8 grayscale image array.
    Detects images dominated by uniform vertical black/white stripe patterns.
    """
    import numpy as np

    if gray_arr is None or gray_arr.ndim != 2:
        return False
    h, w = gray_arr.shape
    if h < 20 or w < 40:
        return False

    # 1D barcodes have very low vertical variation vs horizontal variation in a central band
    y0, y1 = int(h * 0.25), int(h * 0.75)
    band = gray_arr[y0:y1, :].astype(np.float32)
    if band.size == 0:
        return False

    # Check high contrast (mostly black or white pixels)
    bw_frac = float(np.mean((band < 60) | (band > 200)))
    if bw_frac < 0.78:
        return False

    gx = float(np.mean(np.abs(np.diff(band, axis=1))))
    gy = float(np.mean(np.abs(np.diff(band, axis=0))))
    if gy <= 0.0:
        return gx > 25.0

    # Many horizontal black-white transitions across rows AND almost zero vertical transitions
    binary = (band < 128).astype(np.int8)
    row_transitions = float(np.mean(np.sum(np.abs(np.diff(binary, axis=1)), axis=1)))
    return (gx / (gy + 1e-5) > 5.0) and (row_transitions >= 18.0) and (w / max(h, 1) >= 1.3)
