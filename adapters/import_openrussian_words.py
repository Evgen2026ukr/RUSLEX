import argparse
import csv
import hashlib
import json
import shutil
import sqlite3
import unicodedata
from datetime import datetime
from pathlib import Path

ROOT = Path("/home/leks1964/FOBOS/TRANS")
SOURCE = ROOT / "source/openrussian/words.csv"
DB_PATH = ROOT / "RUSLEX/database/ruslex.sqlite3"

REQUIRED_COLUMNS = {
    "id", "bare", "type", "disabled", "position", "accented",
    "derived_from_word_id", "rank", "audio", "usage_en",
    "usage_de", "number_value", "level", "created_at"
}


def normalize(value):
    return unicodedata.normalize("NFC", (value or "").strip()).casefold()


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_csv_header():
    with SOURCE.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = set(reader.fieldnames or [])
        missing = REQUIRED_COLUMNS - fields
        if missing:
            raise RuntimeError(
                "CSV schema mismatch; missing columns: "
                + ", ".join(sorted(missing))
            )
        return reader.fieldnames


def main():
    parser = argparse.ArgumentParser(
        description="Import OpenRussian words into RUSLEX"
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    if not SOURCE.is_file() or not DB_PATH.is_file():
        raise SystemExit("ERROR: source CSV or RUSLEX database not found")

    fields = read_csv_header()
    source_hash = sha256_file(SOURCE)

    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")

    backup_path = None

    try:
        dataset = db.execute(
            "SELECT id FROM source_datasets WHERE source_name='OpenRussian'"
        ).fetchone()

        if not dataset:
            raise RuntimeError("OpenRussian dataset is not registered")

        dataset_id = dataset[0]

        existing_map = dict(db.execute("""
            SELECT external_id, lexeme_id
            FROM source_lexeme_map
            WHERE dataset_id=?
        """, (dataset_id,)).fetchall())

        print("SOURCE:", SOURCE)
        print("CSV SHA256:", source_hash)
        print("DATASET ID:", dataset_id)
        print("EXISTING WORD MAPS:", len(existing_map))
        print("MODE:", "APPLY" if args.apply else "PREFLIGHT")

        counters = {
            "csv_rows": 0,
            "new_lexemes": 0,
            "existing_lexemes": 0,
            "missing_pos": 0,
            "attributes": 0,
            "invalid_rows": 0,
        }

        seen_ids = set()

        with SOURCE.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)

            for line_no, row in enumerate(reader, start=2):
                counters["csv_rows"] += 1

                external_id = (row.get("id") or "").strip()
                bare = (row.get("bare") or "").strip()

                if not external_id or not bare:
                    counters["invalid_rows"] += 1
                    continue

                if external_id in seen_ids:
                    raise RuntimeError(
                        f"Duplicate CSV id {external_id} at line {line_no}"
                    )
                seen_ids.add(external_id)

                if not (row.get("type") or "").strip():
                    counters["missing_pos"] += 1

                if external_id in existing_map:
                    lexeme_id = existing_map[external_id]
                    lexeme = db.execute("""
                        SELECT language_code
                        FROM lexemes WHERE id=?
                    """, (lexeme_id,)).fetchone()

                    if not lexeme or lexeme[0] != "ru":
                        raise RuntimeError(
                            f"Invalid existing mapping for source id "
                            f"{external_id}: lexeme_id={lexeme_id}"
                        )
                    counters["existing_lexemes"] += 1
                else:
                    counters["new_lexemes"] += 1

        if counters["invalid_rows"]:
            raise RuntimeError(
                f"CSV contains {counters['invalid_rows']} invalid rows"
            )

        if not args.apply:
            print("\n===== PREFLIGHT REPORT =====")
            for key, value in counters.items():
                print(f"{key}: {value}")
            print("PREFLIGHT: PASS — database unchanged")
            return

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = DB_PATH.with_name(
            f"ruslex.sqlite3.bak_pre_openrussian_words_v2_{stamp}"
        )

        backup = sqlite3.connect(backup_path)
        db.backup(backup)
        backup.close()

        check = sqlite3.connect(backup_path)
        backup_integrity = check.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
        check.close()

        if backup_integrity != "ok":
            raise RuntimeError("Backup integrity check failed")

        db.execute("BEGIN IMMEDIATE")

        db.execute("""
            INSERT OR IGNORE INTO languages(code, name, role, enabled)
            VALUES ('de', 'German', 'support', 1)
        """)

        run_id = db.execute("""
            INSERT INTO import_runs(dataset_id, status, notes)
            VALUES (?, 'started', ?)
        """, (
            dataset_id,
            f"OpenRussian words.csv; SHA256={source_hash}; importer=v2"
        )).lastrowid

        counters["new_lexemes"] = 0
        counters["existing_lexemes"] = 0
        counters["attributes"] = 0

        with SOURCE.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)

            for line_no, row in enumerate(reader, start=2):
                external_id = (row.get("id") or "").strip()
                bare = (row.get("bare") or "").strip()

                source_record = db.execute("""
                    INSERT OR IGNORE INTO source_records(
                        dataset_id, external_id, record_type,
                        raw_text, raw_json, source_locator
                    ) VALUES (?, ?, 'word', ?, ?, ?)
                """, (
                    dataset_id,
                    external_id,
                    bare,
                    json.dumps(row, ensure_ascii=False),
                    f"words.csv:{line_no}",
                ))

                source_record_id = db.execute("""
                    SELECT id FROM source_records
                    WHERE dataset_id=? AND record_type='word'
                      AND external_id=?
                """, (dataset_id, external_id)).fetchone()[0]

                mapping = db.execute("""
                    SELECT lexeme_id, source_record_id
                    FROM source_lexeme_map
                    WHERE dataset_id=? AND external_id=?
                """, (dataset_id, external_id)).fetchone()

                if mapping:
                    lexeme_id = mapping[0]
                    lexeme = db.execute("""
                        SELECT language_code
                        FROM lexemes WHERE id=?
                    """, (lexeme_id,)).fetchone()

                    if not lexeme or lexeme[0] != "ru":
                        raise RuntimeError(
                            f"Invalid mapping for source id {external_id}"
                        )

                    if mapping[1] != source_record_id:
                        db.execute("""
                            UPDATE source_lexeme_map
                            SET source_record_id=?
                            WHERE dataset_id=? AND external_id=?
                        """, (source_record_id, dataset_id, external_id))

                    counters["existing_lexemes"] += 1

                else:
                    word_type = (row.get("type") or "").strip()
                    unit_type = (
                        "multiword" if word_type == "expression" else "word"
                    )
                    status = (
                        "retired" if row.get("disabled") == "1" else "review"
                    )

                    lexeme_id = db.execute("""
                        INSERT INTO lexemes(
                            language_code, lemma, normalized,
                            unit_type, status, metadata_json
                        ) VALUES ('ru', ?, ?, ?, ?, ?)
                    """, (
                        bare,
                        normalize(bare),
                        unit_type,
                        status,
                        json.dumps(row, ensure_ascii=False),
                    )).lastrowid

                    db.execute("""
                        INSERT INTO source_lexeme_map(
                            dataset_id, external_id, lexeme_id,
                            source_record_id
                        ) VALUES (?, ?, ?, ?)
                    """, (
                        dataset_id, external_id, lexeme_id,
                        source_record_id
                    ))

                    counters["new_lexemes"] += 1

                db.execute("""
                    INSERT INTO lexeme_sources(
                        lexeme_id, source_record_id,
                        external_item_id, original_lemma,
                        source_role, metadata_json
                    )
                    SELECT ?, ?, ?, ?, 'primary_lemma', ?
                    WHERE NOT EXISTS (
                        SELECT 1 FROM lexeme_sources
                        WHERE lexeme_id=? AND source_record_id=?
                    )
                """, (
                    lexeme_id,
                    source_record_id,
                    external_id,
                    bare,
                    '{"dataset":"OpenRussian","file":"words.csv"}',
                    lexeme_id,
                    source_record_id,
                ))

                attributes = {
                    "part_of_speech": row.get("type"),
                    "accented_lemma": row.get("accented"),
                    "rank": row.get("rank"),
                    "level": row.get("level"),
                    "position": row.get("position"),
                    "audio": row.get("audio"),
                    "usage_en": row.get("usage_en"),
                    "usage_de": row.get("usage_de"),
                    "number_value": row.get("number_value"),
                    "derived_from_word_id": row.get("derived_from_word_id"),
                    "created_at_source": row.get("created_at"),
                }

                for attribute, value in attributes.items():
                    value = (value or "").strip()
                    if not value:
                        continue

                    result = db.execute("""
                        INSERT OR IGNORE INTO lexeme_attributes(
                            lexeme_id, attribute, value_text,
                            source_record_id
                        ) VALUES (?, ?, ?, ?)
                    """, (
                        lexeme_id, attribute, value, source_record_id
                    ))
                    counters["attributes"] += result.rowcount

        integrity = db.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
        fk_errors = list(db.execute("PRAGMA foreign_key_check"))

        if integrity != "ok" or fk_errors:
            raise RuntimeError(
                f"Validation failed: integrity={integrity}; "
                f"foreign_keys={len(fk_errors)}"
            )

        counts = {
            **counters,
            "source_sha256": source_hash,
            "languages": ["ru", "en", "de"],
            "status_for_new_lexemes": "review",
        }

        db.execute("""
            UPDATE import_runs
            SET finished_at=CURRENT_TIMESTAMP,
                status='completed',
                counts_json=?
            WHERE id=?
        """, (json.dumps(counts, ensure_ascii=False), run_id))

        db.commit()

        print("\n===== IMPORT RESULT =====")
        print("BACKUP:", backup_path)
        print("BACKUP INTEGRITY:", backup_integrity)
        for key, value in counters.items():
            print(f"{key}: {value}")
        print("DATABASE INTEGRITY:", integrity)
        print("FOREIGN KEY ERRORS:", len(fk_errors))
        print("FINAL: PASS")

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


if __name__ == "__main__":
    main()
