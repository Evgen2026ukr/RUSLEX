#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUSLEX = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source/openrussian/words_forms.csv"
DB_PATH = RUSLEX / "database/ruslex.sqlite3"
DATASET_ID = 1
RECORD_TYPE = "word_form"

REQUIRED_COLUMNS = {
    "id", "word_id", "form_type", "position", "form", "form_bare"
}

CASES = {
    "nom": "nominative",
    "gen": "genitive",
    "dat": "dative",
    "acc": "accusative",
    "inst": "instrumental",
    "prep": "prepositional",
}

GENDERS = {
    "m": "masculine",
    "f": "feminine",
    "n": "neuter",
}

NUMBERS = {
    "sg": "singular",
    "pl": "plural",
}


def normalize(value):
    return unicodedata.normalize("NFC", (value or "").strip()).casefold()


def canonical_json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":")
    )


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def optional_text(value):
    return value if value and value.strip() else None


def grammar_features(form_type):
    """
    Decode known OpenRussian form_type values.
    The original form_type is always retained separately in word_forms.
    """
    parts = form_type.split("_")
    result = {"source_form_type": form_type}

    if form_type == "ru_base":
        result["form_role"] = "base"
        return result, True

    if len(parts) < 3 or parts[0] != "ru":
        return result, False

    category = parts[1]
    tail = parts[2:]

    if category == "adj":
        result["part_of_speech"] = "adjective"

        if tail[0] in GENDERS:
            result["gender"] = GENDERS[tail[0]]
            result["number"] = "singular"
            if len(tail) == 2 and tail[1] in CASES:
                result["case"] = CASES[tail[1]]
                return result, True
            return result, False

        if tail[0] == "pl":
            result["number"] = "plural"
            if len(tail) == 2 and tail[1] in CASES:
                result["case"] = CASES[tail[1]]
                return result, True
            return result, False

        if tail[0] == "short" and len(tail) == 2:
            result["degree"] = "short"
            if tail[1] in GENDERS:
                result["gender"] = GENDERS[tail[1]]
                result["number"] = "singular"
                return result, True
            if tail[1] == "pl":
                result["number"] = "plural"
                return result, True
            return result, False

        if len(tail) == 1 and tail[0] in ("comparative", "superlative"):
            result["degree"] = tail[0]
            return result, True

        return result, False

    if category == "noun":
        result["part_of_speech"] = "noun"

        if len(tail) == 2 and tail[0] in NUMBERS and tail[1] in CASES:
            result["number"] = NUMBERS[tail[0]]
            result["case"] = CASES[tail[1]]
            return result, True

        return result, False

    if category == "verb":
        result["part_of_speech"] = "verb"

        if len(tail) == 2 and tail[0] == "gerund":
            result["verb_form"] = "gerund"
            if tail[1] in ("past", "present"):
                result["tense"] = tail[1]
                return result, True
            return result, False

        if len(tail) == 2 and tail[0] == "past":
            result["tense"] = "past"

            if tail[1] in GENDERS:
                result["gender"] = GENDERS[tail[1]]
                result["number"] = "singular"
                return result, True

            if tail[1] == "pl":
                result["number"] = "plural"
                return result, True

            return result, False

        if len(tail) == 2 and tail[0] == "presfut":
            match = re.fullmatch(r"(sg|pl)([123])", tail[1])
            if match:
                result["tense"] = "present_or_future"
                result["number"] = NUMBERS[match.group(1)]
                result["person"] = int(match.group(2))
                return result, True
            return result, False

        if len(tail) == 2 and tail[0] == "imperative":
            if tail[1] in NUMBERS:
                result["mood"] = "imperative"
                result["number"] = NUMBERS[tail[1]]
                return result, True
            return result, False

        if len(tail) == 3 and tail[0] == "participle":
            if tail[1] in ("active", "passive") and tail[2] in ("past", "present"):
                result["verb_form"] = "participle"
                result["voice"] = tail[1]
                result["tense"] = tail[2]
                return result, True
            return result, False

        return result, False

    return result, False


def load_existing(db):
    dataset = db.execute(
        "SELECT source_name FROM source_datasets WHERE id=?",
        (DATASET_ID,)
    ).fetchone()

    if not dataset or dataset["source_name"] != "OpenRussian":
        raise RuntimeError("OpenRussian dataset ID 1 not found or mismatched")

    required_tables = {
        "source_records", "source_lexeme_map",
        "lexemes", "word_forms", "form_sources", "import_runs"
    }
    actual_tables = {
        row[0] for row in db.execute("""
            SELECT name FROM sqlite_master WHERE type='table'
        """)
    }
    if not required_tables.issubset(actual_tables):
        raise RuntimeError(
            f"Missing database tables: {sorted(required_tables - actual_tables)}"
        )

    word_map = {
        row["external_id"]: (row["lexeme_id"], row["language_code"])
        for row in db.execute("""
            SELECT m.external_id, m.lexeme_id, l.language_code
            FROM source_lexeme_map m
            JOIN lexemes l ON l.id=m.lexeme_id
            WHERE m.dataset_id=?
        """, (DATASET_ID,))
    }

    existing_records = {}
    duplicate_existing_records = set()

    for row in db.execute("""
        SELECT id, external_id, raw_json
        FROM source_records
        WHERE dataset_id=? AND record_type=?
          AND external_id IS NOT NULL
    """, (DATASET_ID, RECORD_TYPE)):
        external_id = str(row["external_id"])
        if external_id in existing_records:
            duplicate_existing_records.add(external_id)
        else:
            existing_records[external_id] = (
                row["id"], row["raw_json"]
            )

    existing_forms = {}
    duplicate_existing_forms = set()

    for row in db.execute("""
        SELECT fs.external_form_id, fs.form_id, fs.source_record_id,
               wf.lexeme_id, wf.form, wf.normalized, wf.form_type,
               wf.grammar_json, wf.original_marker
        FROM form_sources fs
        JOIN source_records sr ON sr.id=fs.source_record_id
        JOIN word_forms wf ON wf.id=fs.form_id
        WHERE sr.dataset_id=? AND sr.record_type=?
          AND fs.external_form_id IS NOT NULL
    """, (DATASET_ID, RECORD_TYPE)):
        external_id = str(row["external_form_id"])
        if external_id in existing_forms:
            duplicate_existing_forms.add(external_id)
        else:
            existing_forms[external_id] = dict(row)

    return (
        word_map,
        existing_records,
        existing_forms,
        duplicate_existing_records,
        duplicate_existing_forms,
    )


def analyze(db):
    if not SOURCE.is_file():
        raise FileNotFoundError(f"CSV not found: {SOURCE}")

    file_hash = sha256_file(SOURCE)

    (
        word_map,
        existing_records,
        existing_forms,
        duplicate_existing_records,
        duplicate_existing_forms,
    ) = load_existing(db)

    counts = Counter()
    form_types = Counter()
    unparsed_types = Counter()
    seen_ids = set()
    empty_form_ids = []

    with SOURCE.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        columns = set(reader.fieldnames or [])
        missing_columns = REQUIRED_COLUMNS - columns

        if missing_columns:
            raise RuntimeError(
                f"CSV missing columns: {sorted(missing_columns)}"
            )

        for row in reader:
            counts["csv_rows"] += 1

            external_id = (row.get("id") or "").strip()
            word_id = (row.get("word_id") or "").strip()
            form_type = (row.get("form_type") or "").strip()
            marked_form = row.get("form") or ""
            bare_form = row.get("form_bare") or ""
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

            if not form_type:
                counts["missing_form_type"] += 1
                continue

            form_types[form_type] += 1
            grammar, parsed = grammar_features(form_type)
            if not parsed:
                unparsed_types[form_type] += 1

            try:
                position = int(position_text)
                if position < 1:
                    raise ValueError
            except (TypeError, ValueError):
                counts["invalid_position"] += 1
                continue

            marked_clean = marked_form.strip()
            bare_clean = bare_form.strip()

            if not marked_clean:
                counts["empty_form"] += 1
            if not bare_clean:
                counts["empty_form_bare"] += 1

            insertable = bool(marked_clean and bare_clean)

            if not insertable:
                counts["empty_form_rows"] += 1
                if len(empty_form_ids) < 10:
                    empty_form_ids.append(external_id)
            elif marked_clean != bare_clean:
                counts["forms_with_marker_difference"] += 1

            raw_json = canonical_json(row)
            existing_record = existing_records.get(external_id)

            if existing_record is None:
                counts["new_source_records"] += 1
                source_record_id = None
            else:
                counts["existing_source_records"] += 1
                source_record_id, old_json = existing_record
                try:
                    same_source = json.loads(old_json or "{}") == row
                except (TypeError, json.JSONDecodeError):
                    same_source = False

                if not same_source:
                    counts["source_record_conflicts"] += 1

            existing_form = existing_forms.get(external_id)

            if insertable:
                expected_marker = (
                    marked_clean if marked_clean != bare_clean else None
                )
                expected_form = bare_clean
                expected_normalized = normalize(bare_clean)
                expected_grammar = canonical_json(grammar)

                if existing_form is None:
                    counts["new_word_forms"] += 1
                else:
                    counts["existing_word_forms"] += 1

                    expected_source_id = source_record_id
                    actual = (
                        existing_form["lexeme_id"],
                        existing_form["form"],
                        existing_form["normalized"],
                        existing_form["form_type"],
                        existing_form["grammar_json"],
                        existing_form["original_marker"],
                        existing_form["source_record_id"],
                    )
                    expected = (
                        lexeme_id,
                        expected_form,
                        expected_normalized,
                        form_type,
                        expected_grammar,
                        expected_marker,
                        expected_source_id,
                    )

                    if actual != expected:
                        counts["form_conflicts"] += 1
            else:
                if existing_form is not None:
                    counts["form_conflicts"] += 1

    counts["source_word_maps"] = len(word_map)
    counts["existing_record_duplicates"] = len(duplicate_existing_records)
    counts["existing_form_duplicates"] = len(duplicate_existing_forms)

    counts["existing_source_records_not_in_csv"] = len(
        set(existing_records) - seen_ids
    )
    counts["existing_forms_not_in_csv"] = len(
        set(existing_forms) - seen_ids
    )

    return {
        "file_hash": file_hash,
        "counts": counts,
        "form_types": form_types,
        "unparsed_types": unparsed_types,
        "empty_form_ids": empty_form_ids,
        "word_map": word_map,
        "existing_records": existing_records,
        "existing_forms": existing_forms,
    }


def report(plan, mode):
    counts = plan["counts"]

    print("SOURCE:", SOURCE)
    print("CSV SHA256:", plan["file_hash"])
    print("DATASET ID:", DATASET_ID)
    print("MODE:", mode)

    print("\n===== WORD FORMS PREFLIGHT REPORT =====")
    for key in (
        "csv_rows",
        "source_word_maps",
        "new_source_records",
        "existing_source_records",
        "new_word_forms",
        "existing_word_forms",
        "empty_form_rows",
        "empty_form",
        "empty_form_bare",
        "forms_with_marker_difference",
        "missing_id",
        "duplicate_ids",
        "missing_word_id",
        "unmapped_word_id",
        "non_russian_lexeme",
        "missing_form_type",
        "invalid_position",
        "source_record_conflicts",
        "form_conflicts",
        "existing_record_duplicates",
        "existing_form_duplicates",
        "existing_source_records_not_in_csv",
        "existing_forms_not_in_csv",
    ):
        print(f"{key}: {counts[key]}")

    print("\n===== FORM TYPE DISTRIBUTION =====")
    for form_type, amount in plan["form_types"].most_common():
        print(f"{form_type}: {amount}")

    print("\n===== GRAMMAR PARSER COVERAGE =====")
    print("unparsed rows:", sum(plan["unparsed_types"].values()))
    for form_type, amount in sorted(plan["unparsed_types"].items()):
        print(f"UNPARSED {form_type}: {amount}")

    print("\n===== EMPTY FORM ID SAMPLES =====")
    print(plan["empty_form_ids"])

    fatal_keys = (
        "missing_id",
        "duplicate_ids",
        "missing_word_id",
        "unmapped_word_id",
        "non_russian_lexeme",
        "missing_form_type",
        "invalid_position",
        "source_record_conflicts",
        "form_conflicts",
        "existing_record_duplicates",
        "existing_form_duplicates",
        "existing_source_records_not_in_csv",
        "existing_forms_not_in_csv",
    )

    problems = sum(counts[key] for key in fatal_keys)
    problems += sum(plan["unparsed_types"].values())

    if problems:
        print("\nPREFLIGHT: FAIL — resolve reported problems")
        return False

    print("\nPREFLIGHT: PASS — source and mappings validated")
    return True


def verify_integrity(db):
    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()

    print("DATABASE INTEGRITY:", integrity)
    print("FOREIGN KEY ERRORS:", len(fk_errors))

    if integrity != "ok" or fk_errors:
        raise RuntimeError("Database integrity verification failed")


def create_backup(db):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_path = DB_PATH.with_name(
        f"{DB_PATH.name}.bak_pre_openrussian_word_forms_{timestamp}"
    )

    backup = sqlite3.connect(backup_path)
    try:
        db.backup(backup)
        integrity = backup.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        backup.close()

    print("BACKUP:", backup_path)
    print("BACKUP INTEGRITY:", integrity)

    if integrity != "ok":
        raise RuntimeError("Backup integrity verification failed")

    return backup_path


def apply_import(db, plan):
    if sha256_file(SOURCE) != plan["file_hash"]:
        raise RuntimeError("CSV changed after preflight; import cancelled")

    word_map = plan["word_map"]
    existing_records = plan["existing_records"]
    existing_forms = plan["existing_forms"]

    started = datetime.now(timezone.utc).isoformat()

    counters = Counter()

    db.execute("PRAGMA foreign_keys=ON")

    try:
        run_cursor = db.execute("""
            INSERT INTO import_runs(dataset_id, started_at, status, notes)
            VALUES (?, ?, 'running', ?)
        """, (
            DATASET_ID,
            started,
            "OpenRussian words_forms.csv"
        ))
        run_id = run_cursor.lastrowid

        with SOURCE.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)

            for row in reader:
                external_id = row["id"].strip()
                word_id = row["word_id"].strip()
                form_type = row["form_type"].strip()
                marked_form = row.get("form") or ""
                bare_form = row.get("form_bare") or ""
                position = int(row["position"].strip())

                lexeme_id, source_language = word_map[word_id]
                if source_language != "ru":
                    raise RuntimeError(
                        f"Non-Russian lexeme for word_id={word_id}"
                    )

                raw_json = canonical_json(row)
                record = existing_records.get(external_id)

                if record is None:
                    cursor = db.execute("""
                        INSERT INTO source_records(
                            dataset_id, external_id, record_type,
                            raw_text, raw_json, source_locator
                        )
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (
                        DATASET_ID,
                        external_id,
                        RECORD_TYPE,
                        optional_text(marked_form) or optional_text(bare_form),
                        raw_json,
                        f"words_forms.csv#{external_id}",
                    ))
                    source_record_id = cursor.lastrowid
                    counters["source_records_added"] += 1
                else:
                    source_record_id, old_json = record
                    if json.loads(old_json or "{}") != row:
                        raise RuntimeError(
                            f"Source record conflict: {external_id}"
                        )
                    counters["source_records_existing"] += 1

                marked_clean = marked_form.strip()
                bare_clean = bare_form.strip()

                if not marked_clean or not bare_clean:
                    counters["empty_form_rows_skipped"] += 1
                    continue

                existing = existing_forms.get(external_id)
                if existing is not None:
                    counters["word_forms_existing"] += 1
                    continue

                grammar, parsed = grammar_features(form_type)
                if not parsed:
                    raise RuntimeError(
                        f"Unparsed form_type during import: {form_type}"
                    )

                marker = (
                    marked_clean if marked_clean != bare_clean else None
                )

                cursor = db.execute("""
                    INSERT INTO word_forms(
                        lexeme_id, form, normalized, form_type,
                        grammar_json, original_marker, status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'review')
                """, (
                    lexeme_id,
                    bare_clean,
                    normalize(bare_clean),
                    form_type,
                    canonical_json(grammar),
                    marker,
                ))
                form_id = cursor.lastrowid

                metadata = canonical_json({
                    "position": position,
                    "source_file": "words_forms.csv",
                })

                db.execute("""
                    INSERT INTO form_sources(
                        form_id, source_record_id, external_form_id,
                        original_form, original_marker, metadata_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    form_id,
                    source_record_id,
                    external_id,
                    bare_clean,
                    marker,
                    metadata,
                ))

                counters["word_forms_added"] += 1

                if counters["source_records_added"] % 100000 == 0:
                    print(
                        "Progress:",
                        counters["source_records_added"],
                        "source records; ",
                        counters["word_forms_added"],
                        "word forms",
                        flush=True,
                    )

        verify_integrity(db)

        finished = datetime.now(timezone.utc).isoformat()
        saved_counts = dict(counters)
        saved_counts["source_sha256"] = plan["file_hash"]
        saved_counts["csv_rows"] = plan["counts"]["csv_rows"]
        saved_counts["status_for_new_forms"] = "review"

        db.execute("""
            UPDATE import_runs
            SET finished_at=?, status='completed',
                counts_json=?, notes=?
            WHERE id=?
        """, (
            finished,
            json.dumps(saved_counts, ensure_ascii=False, sort_keys=True),
            "OpenRussian words_forms.csv; successful",
            run_id,
        ))

        db.commit()

    except Exception:
        db.rollback()
        raise

    print("\n===== IMPORT RESULT =====")
    for key, value in sorted(counters.items()):
        print(f"{key}: {value}")

    verify_integrity(db)
    print("FINAL: PASS")


def main():
    parser = argparse.ArgumentParser(
        description="Import OpenRussian word forms into RUSLEX"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply validated import in a transaction"
    )
    args = parser.parse_args()

    if not SOURCE.is_file():
        print(f"ERROR: source CSV not found: {SOURCE}", file=sys.stderr)
        return 2

    if not DB_PATH.is_file():
        print(f"ERROR: database not found: {DB_PATH}", file=sys.stderr)
        return 2

    db = None

    try:
        if not args.apply:
            db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")

            plan = analyze(db)
            return 0 if report(plan, "PREFLIGHT") else 1

        db = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")

        plan = analyze(db)
        if not report(plan, "APPLY PREFLIGHT"):
            return 1

        if plan["counts"]["new_source_records"] == 0 and \
           plan["counts"]["new_word_forms"] == 0:
            print("\nNO CHANGES REQUIRED — data already imported")
            return 0

        create_backup(db)

        if sha256_file(SOURCE) != plan["file_hash"]:
            raise RuntimeError("CSV changed before transaction; import cancelled")

        db.execute("BEGIN IMMEDIATE")

        # Recheck source mappings and existing records under the write lock.
        locked_plan = analyze(db)
        if locked_plan["file_hash"] != plan["file_hash"]:
            raise RuntimeError("CSV changed during import preparation")
        if not report(locked_plan, "LOCKED PREFLIGHT"):
            raise RuntimeError("Locked preflight failed")

        apply_import(db, locked_plan)
        return 0

    except Exception as exc:
        if db is not None:
            try:
                db.rollback()
            except sqlite3.Error:
                pass
        print(f"ERROR: {exc}", file=sys.stderr)
        print("IMPORT ROLLED BACK if transaction had started.")
        return 1

    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())
