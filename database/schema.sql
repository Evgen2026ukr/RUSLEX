PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT OR IGNORE INTO schema_meta (key, value)
VALUES ('schema_version', '1');

CREATE TABLE IF NOT EXISTS languages (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('primary', 'support')),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
);

INSERT OR IGNORE INTO languages (code, name, role)
VALUES ('ru', 'Russian', 'primary');

INSERT OR IGNORE INTO languages (code, name, role)
VALUES ('en', 'English', 'support');

CREATE TABLE IF NOT EXISTS source_datasets (
    id INTEGER PRIMARY KEY,
    source_name TEXT NOT NULL,
    version TEXT,
    source_path TEXT,
    checksum TEXT,
    license TEXT,
    status TEXT NOT NULL DEFAULT 'registered',
    metadata_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS source_records (
    id INTEGER PRIMARY KEY,
    dataset_id INTEGER NOT NULL REFERENCES source_datasets(id),
    external_id TEXT,
    record_type TEXT NOT NULL,
    raw_text TEXT,
    raw_json TEXT,
    source_locator TEXT,
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS lexemes (
    id INTEGER PRIMARY KEY,
    language_code TEXT NOT NULL REFERENCES languages(code),
    lemma TEXT NOT NULL,
    normalized TEXT NOT NULL,
    unit_type TEXT NOT NULL DEFAULT 'word'
        CHECK (unit_type IN (
            'word', 'multiword', 'affix', 'letter',
            'abbreviation', 'interjection', 'symbol', 'unknown'
        )),
    homonym_no INTEGER,
    status TEXT NOT NULL DEFAULT 'review'
        CHECK (status IN ('review', 'active', 'retired')),
    is_user_modified INTEGER NOT NULL DEFAULT 0
        CHECK (is_user_modified IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS senses (
    id INTEGER PRIMARY KEY,
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    sense_no TEXT,
    part_of_speech TEXT,
    definition TEXT,
    definition_language TEXT REFERENCES languages(code),
    usage_label TEXT,
    domain_label TEXT,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'review'
        CHECK (status IN ('review', 'active', 'retired')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS word_forms (
    id INTEGER PRIMARY KEY,
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    form TEXT NOT NULL,
    normalized TEXT NOT NULL,
    form_type TEXT NOT NULL DEFAULT 'unknown',
    grammar_json TEXT,
    original_marker TEXT,
    status TEXT NOT NULL DEFAULT 'review'
        CHECK (status IN ('review', 'active', 'retired')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS lexical_relations (
    id INTEGER PRIMARY KEY,
    source_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    target_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    relation_type TEXT NOT NULL,
    context TEXT,
    confidence REAL,
    status TEXT NOT NULL DEFAULT 'review'
        CHECK (status IN ('review', 'active', 'rejected')),
    metadata_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS examples (
    id INTEGER PRIMARY KEY,
    lexeme_id INTEGER REFERENCES lexemes(id),
    sense_id INTEGER REFERENCES senses(id),
    language_code TEXT REFERENCES languages(code),
    example_text TEXT NOT NULL,
    translation_text TEXT,
    notes TEXT,
    CHECK (lexeme_id IS NOT NULL OR sense_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS lexeme_sources (
    id INTEGER PRIMARY KEY,
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    external_item_id TEXT,
    original_lemma TEXT,
    source_role TEXT,
    metadata_json TEXT
);

CREATE TABLE IF NOT EXISTS sense_sources (
    id INTEGER PRIMARY KEY,
    sense_id INTEGER NOT NULL REFERENCES senses(id),
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    external_sense_id TEXT,
    original_definition TEXT,
    original_pos TEXT,
    metadata_json TEXT
);

CREATE TABLE IF NOT EXISTS form_sources (
    id INTEGER PRIMARY KEY,
    form_id INTEGER NOT NULL REFERENCES word_forms(id),
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    external_form_id TEXT,
    original_form TEXT,
    original_marker TEXT,
    metadata_json TEXT
);

CREATE TABLE IF NOT EXISTS relation_sources (
    id INTEGER PRIMARY KEY,
    relation_id INTEGER NOT NULL REFERENCES lexical_relations(id),
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    original_relation TEXT,
    metadata_json TEXT
);

CREATE TABLE IF NOT EXISTS example_sources (
    id INTEGER PRIMARY KEY,
    example_id INTEGER NOT NULL REFERENCES examples(id),
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    metadata_json TEXT
);

CREATE TABLE IF NOT EXISTS import_runs (
    id INTEGER PRIMARY KEY,
    dataset_id INTEGER NOT NULL REFERENCES source_datasets(id),
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'started',
    counts_json TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS diagnostic_issues (
    id INTEGER PRIMARY KEY,
    source_record_id INTEGER REFERENCES source_records(id),
    object_type TEXT,
    object_id INTEGER,
    issue_code TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'warning'
        CHECK (severity IN ('info', 'warning', 'error')),
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'resolved', 'ignored')),
    resolution_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_lexemes_lookup
    ON lexemes(language_code, normalized);

CREATE INDEX IF NOT EXISTS idx_lexemes_lemma
    ON lexemes(language_code, lemma);

CREATE INDEX IF NOT EXISTS idx_senses_lexeme
    ON senses(lexeme_id);

CREATE INDEX IF NOT EXISTS idx_senses_pos
    ON senses(part_of_speech);

CREATE INDEX IF NOT EXISTS idx_forms_normalized
    ON word_forms(normalized);

CREATE INDEX IF NOT EXISTS idx_forms_lexeme
    ON word_forms(lexeme_id);

CREATE INDEX IF NOT EXISTS idx_relations_source
    ON lexical_relations(source_lexeme_id);

CREATE INDEX IF NOT EXISTS idx_relations_target
    ON lexical_relations(target_lexeme_id);

CREATE INDEX IF NOT EXISTS idx_source_records_dataset
    ON source_records(dataset_id);

CREATE INDEX IF NOT EXISTS idx_lexeme_sources_lexeme
    ON lexeme_sources(lexeme_id);

CREATE INDEX IF NOT EXISTS idx_lexeme_sources_record
    ON lexeme_sources(source_record_id);

CREATE INDEX IF NOT EXISTS idx_diagnostics_status
    ON diagnostic_issues(status, severity);

PRAGMA user_version = 1;
