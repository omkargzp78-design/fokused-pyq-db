-- Offline SQLite Schema for Fokused PYQ Databases (v3.0.0 Clean-Room Release)
-- Shared across: cbse_10.db, cbse_12.db, jee_main.db, neet_ug.db
-- Schema Version: 2 (100% backwards-compatible with Fokused app)

PRAGMA journal_mode = DELETE;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS questions (
    id                 TEXT PRIMARY KEY,
    exam               TEXT,
    subject            TEXT,
    chapter            TEXT,
    question_text      TEXT,
    image_url          TEXT,
    options_json       TEXT,
    correct_answer     TEXT,
    correct_option     TEXT,
    explanation        TEXT,
    answer_key         TEXT,
    year               INT,
    marks              INT,
    type               TEXT,
    question_type      TEXT,
    concept_name       TEXT,
    concept_cluster_id TEXT,
    repeat_count       INT,
    years_asked        TEXT,
    source_type        TEXT DEFAULT 'pyq',
    difficulty         TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS marking_schemes (
    question_id     TEXT,
    step_number     INT,
    step_text       TEXT,
    marks_allocated REAL,
    FOREIGN KEY (question_id) REFERENCES questions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS concept_analytics (
    concept_cluster_id     TEXT PRIMARY KEY,
    subject                TEXT,
    chapter                TEXT,
    concept_name           TEXT,
    total_repeats          INT,
    years_list             TEXT,
    repetition_probability REAL
);

-- Indexes for fast offline mobile/desktop queries
CREATE INDEX IF NOT EXISTS idx_questions_subject_chapter
    ON questions (subject, chapter);

CREATE INDEX IF NOT EXISTS idx_questions_year
    ON questions (year);

CREATE INDEX IF NOT EXISTS idx_questions_cluster
    ON questions (concept_cluster_id);

CREATE INDEX IF NOT EXISTS idx_questions_repeat_count
    ON questions (repeat_count DESC);

CREATE INDEX IF NOT EXISTS idx_questions_source_type
    ON questions (source_type);

CREATE INDEX IF NOT EXISTS idx_marking_schemes_question
    ON marking_schemes (question_id, step_number);

CREATE INDEX IF NOT EXISTS idx_concept_analytics_subject_chapter
    ON concept_analytics (subject, chapter);

CREATE INDEX IF NOT EXISTS idx_concept_analytics_prob
    ON concept_analytics (repetition_probability DESC);
