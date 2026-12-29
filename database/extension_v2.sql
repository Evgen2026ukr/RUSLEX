ALTER TABLE lexemes ADD COLUMN metadata_json TEXT;

CREATE TABLE source_lexeme_map (
    dataset_id INTEGER NOT NULL REFERENCES source_datasets(id),
    external_id TEXT NOT NULL,
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    source_record_id INTEGER REFERENCES source_records(id),
    PRIMARY KEY(dataset_id, external_id)
);

CREATE TABLE lexeme_attributes (
    id INTEGER PRIMARY KEY,
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    attribute TEXT NOT NULL,
    value_text TEXT NOT NULL,
    source_record_id INTEGER REFERENCES source_records(id),
    UNIQUE(lexeme_id, attribute, value_text)
);

CREATE TABLE lexical_translations (
    id INTEGER PRIMARY KEY,
    dataset_id INTEGER NOT NULL REFERENCES source_datasets(id),
    external_id TEXT,
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    target_language_code TEXT NOT NULL REFERENCES languages(code),
    translation_text TEXT NOT NULL,
    position INTEGER,
    info TEXT,
    example_source TEXT,
    example_target TEXT,
    source_record_id INTEGER REFERENCES source_records(id),
    UNIQUE(dataset_id, external_id)
);

CREATE TABLE source_tags (
    id INTEGER PRIMARY KEY,
    dataset_id INTEGER NOT NULL REFERENCES source_datasets(id),
    external_id TEXT,
    uid TEXT,
    label_ru TEXT,
    label_en TEXT,
    UNIQUE(dataset_id, external_id)
);

CREATE TABLE lexeme_tags (
    id INTEGER PRIMARY KEY,
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    tag_id INTEGER NOT NULL REFERENCES source_tags(id),
    tag_text TEXT,
    source_record_id INTEGER REFERENCES source_records(id)
);

CREATE TABLE translation_tags (
    id INTEGER PRIMARY KEY,
    translation_id INTEGER NOT NULL REFERENCES lexical_translations(id),
    tag_id INTEGER NOT NULL REFERENCES source_tags(id),
    tag_text TEXT,
    source_record_id INTEGER REFERENCES source_records(id)
);

CREATE TABLE sentences (
    id INTEGER PRIMARY KEY,
    dataset_id INTEGER NOT NULL REFERENCES source_datasets(id),
    external_id TEXT NOT NULL,
    text_ru TEXT NOT NULL,
    level TEXT,
    disabled INTEGER DEFAULT 0,
    tatoeba_key TEXT,
    source_record_id INTEGER REFERENCES source_records(id),
    UNIQUE(dataset_id, external_id)
);

CREATE TABLE sentence_translations (
    id INTEGER PRIMARY KEY,
    sentence_id INTEGER NOT NULL REFERENCES sentences(id),
    target_language_code TEXT NOT NULL REFERENCES languages(code),
    translation_text TEXT NOT NULL,
    source_record_id INTEGER REFERENCES source_records(id),
    UNIQUE(sentence_id, target_language_code)
);

CREATE TABLE sentence_lexemes (
    id INTEGER PRIMARY KEY,
    sentence_id INTEGER NOT NULL REFERENCES sentences(id),
    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    start_offset INTEGER,
    text_length INTEGER,
    form_type TEXT,
    source_record_id INTEGER REFERENCES source_records(id)
);

CREATE INDEX idx_sentence_lexemes_word
ON sentence_lexemes(lexeme_id);

CREATE INDEX idx_sentence_translations_language
ON sentence_translations(target_language_code);

CREATE TABLE lexeme_components (id INTEGER PRIMARY KEY, parent_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id), component_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id), start_offset INTEGER, text_length INTEGER, source_record_id INTEGER REFERENCES source_records(id));
CREATE TABLE dialogues (id INTEGER PRIMARY KEY, dataset_id INTEGER NOT NULL REFERENCES source_datasets(id), external_id TEXT NOT NULL, title_ru TEXT, level TEXT, author TEXT, published TEXT, only_pro INTEGER DEFAULT 0, metadata_json TEXT, source_record_id INTEGER REFERENCES source_records(id), UNIQUE(dataset_id, external_id));
CREATE TABLE dialogue_lines (id INTEGER PRIMARY KEY, dialogue_id INTEGER NOT NULL REFERENCES dialogues(id), line_no INTEGER NOT NULL, speaker TEXT, text_ru TEXT, text_en TEXT, UNIQUE(dialogue_id, line_no));
CREATE TABLE dialogue_vocabulary (id INTEGER PRIMARY KEY, dialogue_id INTEGER NOT NULL REFERENCES dialogues(id), word_ru TEXT, word_en TEXT);
CREATE UNIQUE INDEX ux_source_record_identity ON source_records(dataset_id, record_type, external_id) WHERE external_id IS NOT NULL;
CREATE INDEX idx_lexeme_components_parent ON lexeme_components(parent_lexeme_id);
CREATE INDEX idx_dialogue_lines_order ON dialogue_lines(dialogue_id, line_no);
