#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUSLEX = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source/openrussian"
DB_PATH = RUSLEX / "database/ruslex.sqlite3"

DATASET_ID = 1
BATCH = 5000

FILES = {
    "sentences": SOURCE / "sentences.csv",
    "translations": SOURCE / "sentences_translations.csv",
    "relations": SOURCE / "sentences_words.csv",
}

REQUIRED = {
    "sentences": {"id", "ru", "tatoeba_key", "disabled", "level"},
    "translations": {"sentence_id", "tl_en", "tl_de"},
    "relations": {"id", "sentence_id", "word_id", "start", "length", "form_type"},
}


def canonical_json(row):
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def optional_text(value):
    return value if value and value.strip() else None


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def open_csv(path, kind):
    f = path.open("r", encoding="utf-8-sig", newline="")
    reader = csv.DictReader(f)
    missing = REQUIRED[kind] - set(reader.fieldnames or [])
    if missing:
        f.close()
        raise RuntimeError(f"{path.name}: missing columns {sorted(missing)}")
    return f, reader


def load_word_map(db):
    return {
        str(row[0]): row[1]
        for row in db.execute("""
            SELECT external_id, lexeme_id
            FROM source_lexeme_map
            WHERE dataset_id=?
        """, (DATASET_ID,))
    }


def check_empty_targets(db):
    problems = []

    for table in ("sentences", "sentence_translations", "sentence_lexemes"):
        amount = db.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]
        if amount:
            problems.append(f"{table} already contains {amount} rows")

    for record_type in ("sentence", "sentence_translation", "sentence_word"):
        amount = db.execute("""
            SELECT COUNT(*) FROM source_records
            WHERE dataset_id=? AND record_type=?
        """, (DATASET_ID, record_type)).fetchone()[0]
        if amount:
            problems.append(
                f"source_records/{record_type} already contains {amount} rows"
            )

    return problems


def analyze(db):
    for path in FILES.values():
        if not path.is_file():
            raise FileNotFoundError(path)

    dataset = db.execute(
        "SELECT source_name FROM source_datasets WHERE id=?",
        (DATASET_ID,)
    ).fetchone()

    if not dataset or dataset[0] != "OpenRussian":
        raise RuntimeError("OpenRussian dataset ID 1 is missing or mismatched")

    languages = {
        row[0] for row in db.execute("SELECT code FROM languages")
    }
    if not {"en", "de"}.issubset(languages):
        raise RuntimeError("English or German language is not registered")

    word_map = load_word_map(db)
    counts = Counter()
    sentence_lengths = {}
    sentence_ids = set()
    translation_ids = set()
    relation_ids = set()
    unmapped_word_ids = Counter()
    disabled_counts = Counter()
    level_counts = Counter()

    hashes = {
        name: sha256_file(path)
        for name, path in FILES.items()
    }

    # 1. Sentences
    f, reader = open_csv(FILES["sentences"], "sentences")
    with f:
        for row in reader:
            counts["sentence_rows"] += 1
            sid = (row.get("id") or "").strip()
            text = row.get("ru") or ""
            disabled = (row.get("disabled") or "").strip()

            if not sid:
                counts["missing_sentence_id"] += 1
                continue
            if sid in sentence_ids:
                counts["duplicate_sentence_id"] += 1
                continue
            sentence_ids.add(sid)

            if not text.strip():
                counts["empty_sentence_text"] += 1
            sentence_lengths[sid] = len(text)

            if disabled not in ("0", "1"):
                counts["invalid_disabled"] += 1
            else:
                disabled_counts[disabled] += 1

            level = (row.get("level") or "").strip() or "(empty)"
            level_counts[level] += 1

    # 2. Translations
    f, reader = open_csv(FILES["translations"], "translations")
    with f:
        for row in reader:
            counts["translation_source_rows"] += 1
            sid = (row.get("sentence_id") or "").strip()

            if not sid or sid not in sentence_ids:
                counts["unmapped_translation_sentence"] += 1

            if sid in translation_ids:
                counts["duplicate_translation_sentence"] += 1
            translation_ids.add(sid)

            en = row.get("tl_en") or ""
            de = row.get("tl_de") or ""
            has_en = bool(en.strip())
            has_de = bool(de.strip())

            if has_en:
                counts["english_translations"] += 1
            else:
                counts["empty_english"] += 1

            if has_de:
                counts["german_translations"] += 1
            else:
                counts["empty_german"] += 1

            if has_en and has_de:
                counts["both_languages"] += 1
            elif has_en:
                counts["english_only"] += 1
            elif has_de:
                counts["german_only"] += 1
            else:
                counts["both_empty"] += 1

    counts["sentences_without_translation_row"] = len(
        sentence_ids - translation_ids
    )

    # 3. Sentence-to-word relations
    f, reader = open_csv(FILES["relations"], "relations")
    with f:
        for row in reader:
            counts["relation_rows"] += 1
            rid = (row.get("id") or "").strip()
            sid = (row.get("sentence_id") or "").strip()
            wid = (row.get("word_id") or "").strip()

            if not rid:
                counts["missing_relation_id"] += 1
            elif rid in relation_ids:
                counts["duplicate_relation_id"] += 1
            relation_ids.add(rid)

            if sid not in sentence_ids:
                counts["unmapped_relation_sentence"] += 1

            if wid not in word_map:
                counts["unmapped_word_relations"] += 1
                unmapped_word_ids[wid] += 1

            try:
                start = int(row["start"])
                length = int(row["length"])
                if start < 0 or length < 0:
                    raise ValueError
                if sid in sentence_lengths:
                    if start + length > sentence_lengths[sid]:
                        counts["span_out_of_bounds"] += 1
            except (ValueError, TypeError):
                counts["invalid_span"] += 1

            if (row.get("form_type") or "").strip():
                counts["relations_with_form_type"] += 1
            else:
                counts["relations_without_form_type"] += 1

    counts["unmapped_word_ids"] = len(unmapped_word_ids)

    target_problems = check_empty_targets(db)

    fatal_keys = (
        "missing_sentence_id",
        "duplicate_sentence_id",
        "empty_sentence_text",
        "invalid_disabled",
        "unmapped_translation_sentence",
        "duplicate_translation_sentence",
        "both_empty",
        "sentences_without_translation_row",
        "missing_relation_id",
        "duplicate_relation_id",
        "unmapped_relation_sentence",
        "span_out_of_bounds",
        "invalid_span",
    )

    errors = sum(counts[key] for key in fatal_keys)
    errors += len(target_problems)

    return {
        "hashes": hashes,
        "counts": counts,
        "disabled": disabled_counts,
        "levels": level_counts,
        "unmapped_word_ids": unmapped_word_ids,
        "word_map": word_map,
        "sentence_lengths": sentence_lengths,
        "target_problems": target_problems,
        "passed": errors == 0,
    }


def print_report(plan, mode):
    c = plan["counts"]

    print("===== OPENRUSSIAN SENTENCE IMPORT PREFLIGHT =====")
    print("MODE:", mode)
    for name, digest in plan["hashes"].items():
        print(f"{name} SHA256: {digest}")

    print("\n===== SOURCE COUNTS =====")
    for key in (
        "sentence_rows",
        "translation_source_rows",
        "relation_rows",
        "english_translations",
        "german_translations",
        "both_languages",
        "english_only",
        "german_only",
        "both_empty",
        "empty_english",
        "empty_german",
        "relations_with_form_type",
        "relations_without_form_type",
    ):
        print(f"{key}: {c[key]}")

    print("\n===== EXCEPTION COUNTS =====")
    for key in (
        "unmapped_word_relations",
        "unmapped_word_ids",
        "missing_sentence_id",
        "duplicate_sentence_id",
        "empty_sentence_text",
        "invalid_disabled",
        "unmapped_translation_sentence",
        "duplicate_translation_sentence",
        "sentences_without_translation_row",
        "missing_relation_id",
        "duplicate_relation_id",
        "unmapped_relation_sentence",
        "span_out_of_bounds",
        "invalid_span",
    ):
        print(f"{key}: {c[key]}")

    print("\nUNMAPPED WORD IDS:")
    for wid, amount in sorted(plan["unmapped_word_ids"].items()):
        print(f"{wid}: {amount}")

    print("\nDISABLED SENTENCES:", dict(plan["disabled"]))
    print("SENTENCE LEVELS:", dict(plan["levels"]))

    print("\n===== TARGET TABLES =====")
    for table in ("sentences", "sentence_translations", "sentence_lexemes"):
        amount = c_target = None
        # Counts are guaranteed zero by the read-only preflight.
        print(f"{table}: expected empty")

    if plan["target_problems"]:
        for problem in plan["target_problems"]:
            print("TARGET CONFLICT:", problem)

    print("\nPREFLIGHT:", "PASS" if plan["passed"] else "FAIL")
    if c["unmapped_word_relations"]:
        print("NOTE: unmapped relations will be preserved in source_records only.")
    return plan["passed"]


def create_backup(db):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = DB_PATH.with_name(
        f"{DB_PATH.name}.bak_pre_openrussian_sentences_{stamp}"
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
        raise RuntimeError("Backup integrity check failed")


def next_id(db, table):
    return db.execute(
        f"SELECT COALESCE(MAX(id),0)+1 FROM {table}"
    ).fetchone()[0]


def flush(db, sql, batch):
    if batch:
        db.executemany(sql, batch)
        batch.clear()


def verify_integrity(db):
    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()

    print("DATABASE INTEGRITY:", integrity)
    print("FOREIGN KEY ERRORS:", len(fk_errors))

    if integrity != "ok" or fk_errors:
        raise RuntimeError("Database integrity verification failed")


def apply_import(db, plan):
    # No concurrent database writer can change IDs after BEGIN IMMEDIATE.
    if check_empty_targets(db):
        raise RuntimeError("Target tables are no longer empty")

    for name, path in FILES.items():
        if sha256_file(path) != plan["hashes"][name]:
            raise RuntimeError(f"{name} CSV changed after preflight")

    sr_base = next_id(db, "source_records")
    sentence_base = next_id(db, "sentences")
    translation_base = next_id(db, "sentence_translations")
    relation_base = next_id(db, "sentence_lexemes")

    n_sentences = plan["counts"]["sentence_rows"]
    n_translation_rows = plan["counts"]["translation_source_rows"]
    n_relations = plan["counts"]["relation_rows"]

    translation_source_base = sr_base + n_sentences
    relation_source_base = sr_base + n_sentences + n_translation_rows

    sentence_map = {}
    word_map = plan["word_map"]
    counters = Counter()

    started = datetime.now(timezone.utc).isoformat()
    run = db.execute("""
        INSERT INTO import_runs(dataset_id, started_at, status, notes)
        VALUES (?, ?, 'running', ?)
    """, (
        DATASET_ID,
        started,
        "OpenRussian sentences, sentence translations and sentence-word relations"
    ))
    run_id = run.lastrowid

    # 1. Insert sentences and their source records.
    source_batch = []
    sentence_batch = []
    f, reader = open_csv(FILES["sentences"], "sentences")

    with f:
        for i, row in enumerate(reader):
            sid = row["id"].strip()
            text = row["ru"] or ""
            source_id = sr_base + i
            sentence_pk = sentence_base + i

            sentence_map[sid] = sentence_pk

            source_batch.append((
                source_id, DATASET_ID, sid, "sentence",
                text, canonical_json(row), f"sentences.csv#{sid}"
            ))
            sentence_batch.append((
                sentence_pk, DATASET_ID, sid, text,
                optional_text(row.get("level")),
                int(row["disabled"]),
                optional_text(row.get("tatoeba_key")),
                source_id,
            ))

            if len(source_batch) >= BATCH:
                flush(db, """
                    INSERT INTO source_records(
                        id, dataset_id, external_id, record_type,
                        raw_text, raw_json, source_locator
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, source_batch)
                flush(db, """
                    INSERT INTO sentences(
                        id, dataset_id, external_id, text_ru, level,
                        disabled, tatoeba_key, source_record_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, sentence_batch)

        flush(db, """
            INSERT INTO source_records(
                id, dataset_id, external_id, record_type,
                raw_text, raw_json, source_locator
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, source_batch)
        flush(db, """
            INSERT INTO sentences(
                id, dataset_id, external_id, text_ru, level,
                disabled, tatoeba_key, source_record_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, sentence_batch)

    counters["sentences_added"] = len(sentence_map)
    counters["sentence_source_records_added"] = len(sentence_map)
    print("Progress: sentences:", len(sentence_map), flush=True)

    # 2. Insert translation source records and available translations.
    source_batch = []
    translation_batch = []
    translation_index = 0
    translation_pk_index = 0

    f, reader = open_csv(FILES["translations"], "translations")
    with f:
        for i, row in enumerate(reader):
            sid = row["sentence_id"].strip()
            sentence_pk = sentence_map[sid]
            source_id = translation_source_base + i

            source_batch.append((
                source_id, DATASET_ID, sid, "sentence_translation",
                None, canonical_json(row),
                f"sentences_translations.csv#{sid}"
            ))

            for lang in ("en", "de"):
                value = row.get("tl_" + lang) or ""
                if not value.strip():
                    continue

                translation_batch.append((
                    translation_base + translation_pk_index,
                    sentence_pk,
                    lang,
                    value,
                    source_id,
                ))
                translation_pk_index += 1

            translation_index += 1

            if len(source_batch) >= BATCH:
                flush(db, """
                    INSERT INTO source_records(
                        id, dataset_id, external_id, record_type,
                        raw_text, raw_json, source_locator
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, source_batch)
                flush(db, """
                    INSERT INTO sentence_translations(
                        id, sentence_id, target_language_code,
                        translation_text, source_record_id
                    ) VALUES (?, ?, ?, ?, ?)
                """, translation_batch)

        flush(db, """
            INSERT INTO source_records(
                id, dataset_id, external_id, record_type,
                raw_text, raw_json, source_locator
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, source_batch)
        flush(db, """
            INSERT INTO sentence_translations(
                id, sentence_id, target_language_code,
                translation_text, source_record_id
            ) VALUES (?, ?, ?, ?, ?)
        """, translation_batch)

    counters["translation_source_records_added"] = translation_index
    counters["sentence_translations_added"] = translation_pk_index
    print("Progress: translations:", translation_pk_index, flush=True)

    # 3. Insert all relation source records; create sentence_lexemes only
    #    when a corresponding imported Russian lexeme exists.
    source_batch = []
    relation_batch = []
    relation_index = 0
    relation_pk_index = 0
    skipped_unmapped = Counter()

    f, reader = open_csv(FILES["relations"], "relations")
    with f:
        for i, row in enumerate(reader):
            rid = row["id"].strip()
            sid = row["sentence_id"].strip()
            wid = row["word_id"].strip()
            source_id = relation_source_base + i

            source_batch.append((
                source_id, DATASET_ID, rid, "sentence_word",
                None, canonical_json(row),
                f"sentences_words.csv#{rid}"
            ))

            lexeme_id = word_map.get(wid)
            if lexeme_id is None:
                skipped_unmapped[wid] += 1
            else:
                relation_batch.append((
                    relation_base + relation_pk_index,
                    sentence_map[sid],
                    lexeme_id,
                    int(row["start"]),
                    int(row["length"]),
                    optional_text(row.get("form_type")),
                    source_id,
                ))
                relation_pk_index += 1

            relation_index += 1

            if len(source_batch) >= BATCH:
                flush(db, """
                    INSERT INTO source_records(
                        id, dataset_id, external_id, record_type,
                        raw_text, raw_json, source_locator
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, source_batch)
                flush(db, """
                    INSERT INTO sentence_lexemes(
                        id, sentence_id, lexeme_id, start_offset,
                        text_length, form_type, source_record_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, relation_batch)

            if relation_index % 250000 == 0:
                print(
                    "Progress: sentence-word relations:",
                    relation_index,
                    "mapped:",
                    relation_pk_index,
                    flush=True,
                )

        flush(db, """
            INSERT INTO source_records(
                id, dataset_id, external_id, record_type,
                raw_text, raw_json, source_locator
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, source_batch)
        flush(db, """
            INSERT INTO sentence_lexemes(
                id, sentence_id, lexeme_id, start_offset,
                text_length, form_type, source_record_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, relation_batch)

    counters["relation_source_records_added"] = relation_index
    counters["sentence_lexemes_added"] = relation_pk_index
    counters["unmapped_relations_preserved_without_lexeme"] = sum(
        skipped_unmapped.values()
    )
    counters["unmapped_word_ids"] = dict(skipped_unmapped)

    expected_relations = plan["counts"]["relation_rows"]
    if relation_index != expected_relations:
        raise RuntimeError("Sentence-word source row count changed")
    if relation_pk_index + sum(skipped_unmapped.values()) != relation_index:
        raise RuntimeError("Sentence-word relation accounting mismatch")

    expected_translations = (
        plan["counts"]["english_translations"]
        + plan["counts"]["german_translations"]
    )
    if translation_pk_index != expected_translations:
        raise RuntimeError("Sentence translation count mismatch")

    totals = {
        "csv_hashes": plan["hashes"],
        "source_records_added": (
            counters["sentence_source_records_added"]
            + counters["translation_source_records_added"]
            + counters["relation_source_records_added"]
        ),
        "sentences_added": counters["sentences_added"],
        "sentence_translations_added": counters["sentence_translations_added"],
        "sentence_lexemes_added": counters["sentence_lexemes_added"],
        "unmapped_relations_preserved_without_lexeme":
            counters["unmapped_relations_preserved_without_lexeme"],
        "unmapped_word_ids": dict(skipped_unmapped),
        "source_rows": {
            "sentences": n_sentences,
            "translations": n_translation_rows,
            "sentence_words": n_relations,
        },
    }

    finished = datetime.now(timezone.utc).isoformat()
    db.execute("""
        UPDATE import_runs
        SET finished_at=?, status='completed',
            counts_json=?, notes=?
        WHERE id=?
    """, (
        finished,
        json.dumps(totals, ensure_ascii=False, sort_keys=True),
        "OpenRussian sentence package imported successfully",
        run_id,
    ))

    verify_integrity(db)
    db.commit()

    print("\n===== IMPORT RESULT =====")
    for key, value in counters.items():
        print(f"{key}: {value}")

    print("source_records_added:", totals["source_records_added"])
    print("import_run_id:", run_id)
    verify_integrity(db)
    print("FINAL: PASS")


def main():
    parser = argparse.ArgumentParser(
        description="Import OpenRussian sentences, translations and word relations"
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    if not DB_PATH.is_file():
        print("ERROR: database not found:", DB_PATH, file=sys.stderr)
        return 2

    db = None
    try:
        if not args.apply:
            db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")

            plan = analyze(db)
            print_report(plan, "PREFLIGHT")
            return 0 if plan["passed"] else 1

        db = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")

        plan = analyze(db)
        if not print_report(plan, "APPLY PREFLIGHT"):
            return 1

        create_backup(db)

        # Lock writers and reserve explicit primary-key ranges.
        db.execute("BEGIN IMMEDIATE")

        if check_empty_targets(db):
            raise RuntimeError("Target tables changed after preflight")

        for name, path in FILES.items():
            if sha256_file(path) != plan["hashes"][name]:
                raise RuntimeError(f"{name} CSV changed before import")

        apply_import(db, plan)
        return 0

    except Exception as exc:
        if db is not None:
            try:
                db.rollback()
            except sqlite3.Error:
                pass
        print(f"ERROR: {exc}", file=sys.stderr)
        print("Transaction rolled back if it had started.")
        return 1

    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())
