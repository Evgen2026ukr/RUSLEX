#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUSLEX = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source/openrussian/translations.csv"
DB_PATH = RUSLEX / "database/ruslex.sqlite3"
DATASET_ID = 1

REQUIRED_COLUMNS = {
    "id", "word_id", "lang", "position", "tl",
    "example_ru", "example_tl", "info"
}


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def optional_text(value):
    return value if value and value.strip() else None


def canonical_json(row):
    return json.dumps(row, ensure_ascii=False, sort_keys=True)


def open_readonly():
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def inspect_database(db):
    dataset = db.execute(
        "SELECT id, source_name FROM source_datasets WHERE id=?",
        (DATASET_ID,)
    ).fetchone()

    if not dataset or dataset["source_name"] != "OpenRussian":
        raise RuntimeError("OpenRussian dataset ID 1 not found or mismatched")

    languages = {
        row["code"]
        for row in db.execute("SELECT code FROM languages")
    }

    word_map = {
        row["external_id"]: (row["lexeme_id"], row["language_code"])
        for row in db.execute("""
            SELECT m.external_id, m.lexeme_id, l.language_code
            FROM source_lexeme_map m
            JOIN lexemes l ON l.id = m.lexeme_id
            WHERE m.dataset_id = ?
        """, (DATASET_ID,))
    }

    source_records = {
        row["external_id"]: (row["id"], row["raw_json"])
        for row in db.execute("""
            SELECT id, external_id, raw_json
            FROM source_records
            WHERE dataset_id = ?
              AND record_type = 'translation'
              AND external_id IS NOT NULL
        """, (DATASET_ID,))
    }

    translations = {
        row["external_id"]: dict(row)
        for row in db.execute("""
            SELECT external_id, lexeme_id, target_language_code,
                   translation_text, position, info,
                   example_source, example_target, source_record_id
            FROM lexical_translations
            WHERE dataset_id = ?
              AND external_id IS NOT NULL
        """, (DATASET_ID,))
    }

    return languages, word_map, source_records, translations


def analyze(db):
    if not SOURCE.is_file():
        raise FileNotFoundError(f"CSV not found: {SOURCE}")

    file_hash = sha256_file(SOURCE)
    languages, word_map, source_records, translations = inspect_database(db)

    counts = {
        "csv_rows": 0,
        "missing_id": 0,
        "duplicate_ids": 0,
        "missing_word_id": 0,
        "unmapped_word_id": 0,
        "non_russian_lexeme": 0,
        "missing_language": 0,
        "unknown_language": 0,
        "invalid_position": 0,
        "empty_translation": 0,
        "rows_with_info": 0,
        "new_source_records": 0,
        "existing_source_records": 0,
        "new_translations": 0,
        "existing_translations": 0,
        "source_record_conflicts": 0,
        "translation_conflicts": 0,
    }

    seen_ids = set()
    language_counts = {}
    examples_count = 0
    empty_translation_ids = []

    with SOURCE.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = set(reader.fieldnames or [])

        missing_columns = REQUIRED_COLUMNS - fields
        if missing_columns:
            raise RuntimeError(
                f"CSV missing columns: {sorted(missing_columns)}"
            )

        for row in reader:
            counts["csv_rows"] += 1

            external_id = (row.get("id") or "").strip()
            word_id = (row.get("word_id") or "").strip()
            lang = (row.get("lang") or "").strip()
            translation_text = row.get("tl") or ""
            position_text = (row.get("position") or "").strip()

            if not external_id:
                counts["missing_id"] += 1
                continue

            if external_id in seen_ids:
                counts["duplicate_ids"] += 1
                continue
            seen_ids.add(external_id)

            if not word_id:
                counts["missing_word_id"] += 1
                continue

            mapping = word_map.get(word_id)
            if mapping is None:
                counts["unmapped_word_id"] += 1
                continue

            lexeme_id, source_language = mapping
            if source_language != "ru":
                counts["non_russian_lexeme"] += 1

            if not lang:
                counts["missing_language"] += 1
            elif lang not in languages:
                counts["unknown_language"] += 1

            language_counts[lang] = language_counts.get(lang, 0) + 1

            try:
                position = int(position_text)
            except (TypeError, ValueError):
                counts["invalid_position"] += 1
                continue

            if not translation_text.strip():
                counts["empty_translation"] += 1
                if len(empty_translation_ids) < 10:
                    empty_translation_ids.append(external_id)
            else:
                examples_count += bool(
                    optional_text(row.get("example_ru"))
                    or optional_text(row.get("example_tl"))
                )

            if optional_text(row.get("info")):
                counts["rows_with_info"] += 1

            raw_json = canonical_json(row)
            existing_source = source_records.get(external_id)

            if existing_source is None:
                counts["new_source_records"] += 1
                source_record_id = None
            else:
                counts["existing_source_records"] += 1
                source_record_id, existing_json = existing_source
                try:
                    matches = json.loads(existing_json or "{}") == row
                except (TypeError, json.JSONDecodeError):
                    matches = False
                if not matches:
                    counts["source_record_conflicts"] += 1

            existing_translation = translations.get(external_id)

            if not translation_text.strip():
                if existing_translation is not None:
                    counts["translation_conflicts"] += 1
                continue

            expected = (
                lexeme_id,
                lang,
                translation_text,
                position,
                optional_text(row.get("info")),
                optional_text(row.get("example_ru")),
                optional_text(row.get("example_tl")),
                source_record_id,
            )

            if existing_translation is None:
                counts["new_translations"] += 1
            else:
                counts["existing_translations"] += 1
                actual = (
                    existing_translation["lexeme_id"],
                    existing_translation["target_language_code"],
                    existing_translation["translation_text"],
                    existing_translation["position"],
                    existing_translation["info"],
                    existing_translation["example_source"],
                    existing_translation["example_target"],
                    existing_translation["source_record_id"],
                )
                # A complete existing import must retain its source link.
                if actual != expected:
                    counts["translation_conflicts"] += 1

    counts["source_map_count"] = len(word_map)
    counts["registered_languages"] = len(languages)
    counts["example_rows"] = examples_count

    return file_hash, counts, language_counts, empty_translation_ids


def print_report(file_hash, counts, language_counts, empty_ids):
    print("SOURCE:", SOURCE)
    print("CSV SHA256:", file_hash)
    print("DATASET ID:", DATASET_ID)
    print("MODE:", "APPLY" if APPLY_MODE else "PREFLIGHT")

    print("\n===== TRANSLATION PREFLIGHT REPORT =====")
    for key, value in counts.items():
        print(f"{key}: {value}")

    print("\nLANGUAGE DISTRIBUTION:")
    for lang, amount in sorted(language_counts.items()):
        print(f"{lang}: {amount}")

    print("\nEMPTY TRANSLATION IDS:")
    print(empty_ids)

    problems = sum(counts[key] for key in (
        "missing_id",
        "duplicate_ids",
        "missing_word_id",
        "unmapped_word_id",
        "non_russian_lexeme",
        "missing_language",
        "unknown_language",
        "invalid_position",
        "source_record_conflicts",
        "translation_conflicts",
    ))

    if problems:
        print("\nPREFLIGHT: FAIL — resolve reported problems")
        return False

    print("\nPREFLIGHT: PASS — source and mappings validated")
    return True


def verify_connection(db):
    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()

    print("DATABASE INTEGRITY:", integrity)
    print("FOREIGN KEY ERRORS:", len(fk_errors))

    if integrity != "ok" or fk_errors:
        raise RuntimeError("Database integrity verification failed")


def create_backup(db):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = DB_PATH.with_name(
        f"{DB_PATH.name}.bak_pre_openrussian_translations_{timestamp}"
    )

    backup = sqlite3.connect(backup_path)
    try:
        db.backup(backup)
        result = backup.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        backup.close()

    print("BACKUP:", backup_path)
    print("BACKUP INTEGRITY:", result)

    if result != "ok":
        raise RuntimeError("Backup integrity check failed")

    return backup_path


def apply_import(db, expected_hash):
    if sha256_file(SOURCE) != expected_hash:
        raise RuntimeError("CSV changed after preflight; import cancelled")

    _, word_map, _, _ = inspect_database(db)
    started = datetime.now(timezone.utc).isoformat()

    db.execute("PRAGMA foreign_keys=ON")
    db.execute("BEGIN IMMEDIATE")

    counters = {
        "source_records_added": 0,
        "source_records_existing": 0,
        "translations_added": 0,
        "translations_existing": 0,
        "empty_translations_skipped": 0,
    }

    try:
        run_cursor = db.execute("""
            INSERT INTO import_runs(dataset_id, started_at, status, notes)
            VALUES (?, ?, 'running', ?)
        """, (
            DATASET_ID,
            started,
            "OpenRussian translations.csv"
        ))
        run_id = run_cursor.lastrowid

        with SOURCE.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)

            for row in reader:
                external_id = row["id"].strip()
                word_id = row["word_id"].strip()
                lang = row["lang"].strip()
                translation_text = row.get("tl") or ""
                position = int(row["position"].strip())

                lexeme_id, source_language = word_map[word_id]
                if source_language != "ru":
                    raise RuntimeError(
                        f"Source lexeme is not Russian: word_id={word_id}"
                    )

                raw_json = canonical_json(row)

                source_row = db.execute("""
                    SELECT id, raw_json
                    FROM source_records
                    WHERE dataset_id = ?
                      AND record_type = 'translation'
                      AND external_id = ?
                """, (DATASET_ID, external_id)).fetchone()

                if source_row is None:
                    cursor = db.execute("""
                        INSERT INTO source_records(
                            dataset_id, external_id, record_type,
                            raw_text, raw_json, source_locator
                        )
                        VALUES (?, ?, 'translation', ?, ?, ?)
                    """, (
                        DATASET_ID,
                        external_id,
                        optional_text(translation_text),
                        raw_json,
                        f"translations.csv#{external_id}",
                    ))
                    source_record_id = cursor.lastrowid
                    counters["source_records_added"] += 1
                else:
                    source_record_id = source_row["id"]
                    try:
                        matches = json.loads(source_row["raw_json"] or "{}") == row
                    except (TypeError, json.JSONDecodeError):
                        matches = False
                    if not matches:
                        raise RuntimeError(
                            f"Existing source record conflict: {external_id}"
                        )
                    counters["source_records_existing"] += 1

                if not translation_text.strip():
                    counters["empty_translations_skipped"] += 1
                    continue

                values = (
                    DATASET_ID,
                    external_id,
                    lexeme_id,
                    lang,
                    translation_text,
                    position,
                    optional_text(row.get("info")),
                    optional_text(row.get("example_ru")),
                    optional_text(row.get("example_tl")),
                    source_record_id,
                )

                existing = db.execute("""
                    SELECT id, lexeme_id, target_language_code,
                           translation_text, position, info,
                           example_source, example_target, source_record_id
                    FROM lexical_translations
                    WHERE dataset_id = ? AND external_id = ?
                """, (DATASET_ID, external_id)).fetchone()

                if existing is None:
                    db.execute("""
                        INSERT INTO lexical_translations(
                            dataset_id, external_id, lexeme_id,
                            target_language_code, translation_text,
                            position, info, example_source,
                            example_target, source_record_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, values)
                    counters["translations_added"] += 1
                else:
                    actual = tuple(existing[key] for key in (
                        "lexeme_id",
                        "target_language_code",
                        "translation_text",
                        "position",
                        "info",
                        "example_source",
                        "example_target",
                        "source_record_id",
                    ))
                    expected = values[2:]
                    if actual != expected:
                        raise RuntimeError(
                            f"Existing translation conflict: {external_id}"
                        )
                    counters["translations_existing"] += 1

        verify_connection(db)

        finished = datetime.now(timezone.utc).isoformat()
        db.execute("""
            UPDATE import_runs
            SET finished_at = ?, status = 'completed',
                counts_json = ?, notes = ?
            WHERE id = ?
        """, (
            finished,
            json.dumps(counters, ensure_ascii=False, sort_keys=True),
            "OpenRussian translations.csv; successful",
            run_id,
        ))

        db.commit()

    except Exception:
        db.rollback()
        raise

    print("\n===== IMPORT RESULT =====")
    for key, value in counters.items():
        print(f"{key}: {value}")

    print("DATABASE INTEGRITY:", db.execute(
        "PRAGMA integrity_check"
    ).fetchone()[0])
    fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()
    print("FOREIGN KEY ERRORS:", len(fk_errors))

    if fk_errors:
        raise RuntimeError("Foreign-key errors after commit")

    print("FINAL: PASS")


def main():
    global APPLY_MODE

    parser = argparse.ArgumentParser(
        description="Import OpenRussian translations into RUSLEX"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply validated import transaction"
    )
    args = parser.parse_args()
    APPLY_MODE = args.apply

    if not SOURCE.is_file():
        print(f"ERROR: source CSV not found: {SOURCE}", file=sys.stderr)
        return 2

    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row

    try:
        if not APPLY_MODE:
            db.close()
            db = open_readonly()
            file_hash, counts, languages, empty_ids = analyze(db)
            return 0 if print_report(
                file_hash, counts, languages, empty_ids
            ) else 1

        # Run the exact same checks before creating a backup or writing.
        db.close()
        db = open_readonly()
        file_hash, counts, languages, empty_ids = analyze(db)
        passed = print_report(file_hash, counts, languages, empty_ids)
        if not passed:
            return 1

        db.close()
        db = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")

        create_backup(db)
        apply_import(db, file_hash)
        return 0

    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            db.close()
        except Exception:
            pass


APPLY_MODE = False

if __name__ == "__main__":
    raise SystemExit(main())
