from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


AUDITED_SUFFIXES = {".pdf", ".xls", ".xlsx", ".csv", ".eml"}


def build_source_processing_audit(
    database_path: Path,
    project_root: Path,
    transactions: list[dict[str, Any]],
    email_records_path: Path,
) -> dict[str, int | str]:
    """Create a local SQLite inventory with per-source hashes and normalized row counts."""
    project_root = project_root.resolve()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    source_items: dict[str, dict[str, Any]] = {}
    path_to_source: dict[str, str] = {}
    email_identifiers: dict[tuple[str, str], str] = {}

    def add_source(path_value: str | Path, kind: str, fallback_hash: str = "") -> str:
        path = Path(path_value).expanduser()
        if not path.is_absolute():
            path = project_root / path
        path = path.resolve()
        path_key = str(path).casefold()
        existing_id = path_to_source.get(path_key)
        if existing_id:
            return existing_id
        relative_path = _relative_path(path, project_root)
        exists = path.is_file()
        file_hash = sha256_file(path) if exists else fallback_hash
        source_id = hashlib.sha256(f"{kind}\0{relative_path}\0{file_hash}".encode("utf-8")).hexdigest()
        source_items[source_id] = {
            "source_id": source_id,
            "kind": kind,
            "source_path": relative_path,
            "source_sha256": file_hash,
            "byte_size": path.stat().st_size if exists else 0,
            "exists": int(exists),
        }
        path_to_source[path_key] = source_id
        return source_id

    raw_root = project_root / "raw_data"
    if raw_root.is_dir():
        for path in sorted(raw_root.rglob("*")):
            if path.is_file() and path.suffix.lower() in AUDITED_SUFFIXES:
                kind = "email" if path.suffix.lower() == ".eml" else path.suffix.lower().lstrip(".")
                add_source(path, kind)

    if email_records_path.is_file():
        for line_number, line in enumerate(email_records_path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            record = json.loads(line)
            source_file = str(record.get("source_file", "") or "")
            fallback_hash = hashlib.sha256(
                json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            source_id = add_source(source_file or f"email-records-line-{line_number}", "email", fallback_hash)
            for key in ("message_uid", "message_id"):
                value = str(record.get(key, "") or "")
                if value:
                    email_identifiers[(key, value)] = source_id

    linked_rows: set[tuple[str, str, str]] = set()
    for transaction in transactions:
        transaction_id = str(transaction.get("transaction_id", ""))
        for source in transaction.get("source_records", []):
            if not isinstance(source, dict):
                continue
            references: list[str] = []
            for key in ("source_file", "original_attachment_file", "email_source_file"):
                value = str(source.get(key, "") or "")
                if value:
                    references.append(value)
            for key in ("message_uid", "message_id"):
                value = str(source.get(key, "") or "")
                if value and (key, value) in email_identifiers:
                    references.append(source_items[email_identifiers[(key, value)]]['source_path'])
            row_locator = {
                key: source.get(key)
                for key in ("page", "page_number", "sheet", "row", "candidate_index", "order_index")
                if source.get(key) not in (None, "")
            }
            row_hash = str(source.get("source_record_sha256", "")) or hashlib.sha256(
                json.dumps(row_locator, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            for reference in dict.fromkeys(references):
                path = Path(reference).expanduser()
                if not path.is_absolute():
                    path = project_root / path
                suffix = path.suffix.lower()
                kind = "email" if suffix == ".eml" else suffix.lstrip(".") if suffix in AUDITED_SUFFIXES else "source"
                source_id = add_source(path, kind)
                linked_rows.add((source_id, transaction_id, row_hash))

    row_counts: dict[str, set[str]] = defaultdict(set)
    transaction_counts: dict[str, set[str]] = defaultdict(set)
    for source_id, transaction_id, row_hash in linked_rows:
        row_counts[source_id].add(row_hash)
        transaction_counts[source_id].add(transaction_id)

    handle, temp_name = tempfile.mkstemp(prefix=f".{database_path.name}.", suffix=".tmp", dir=database_path.parent)
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        with sqlite3.connect(temp_path) as connection:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.executescript(
                """
                CREATE TABLE run_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE source_items (
                    source_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    byte_size INTEGER NOT NULL,
                    exists_on_disk INTEGER NOT NULL,
                    processed_rows INTEGER NOT NULL,
                    normalized_transactions INTEGER NOT NULL,
                    processed_at_utc TEXT NOT NULL
                );
                CREATE TABLE source_transaction_rows (
                    source_id TEXT NOT NULL REFERENCES source_items(source_id),
                    transaction_id TEXT NOT NULL,
                    source_record_sha256 TEXT NOT NULL,
                    PRIMARY KEY (source_id, transaction_id, source_record_sha256)
                );
                CREATE INDEX idx_source_rows_transaction ON source_transaction_rows(transaction_id);
                CREATE INDEX idx_source_items_hash ON source_items(source_sha256);
                """
            )
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            connection.executemany(
                "INSERT INTO run_metadata(key, value) VALUES (?, ?)",
                [("generated_at_utc", now), ("project_root", str(project_root))],
            )
            connection.executemany(
                """INSERT INTO source_items
                (source_id, kind, source_path, source_sha256, byte_size, exists_on_disk,
                 processed_rows, normalized_transactions, processed_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        item["source_id"], item["kind"], item["source_path"], item["source_sha256"],
                        item["byte_size"], item["exists"], len(row_counts[item["source_id"]]),
                        len(transaction_counts[item["source_id"]]), now,
                    )
                    for item in source_items.values()
                ],
            )
            connection.executemany(
                "INSERT INTO source_transaction_rows(source_id, transaction_id, source_record_sha256) VALUES (?, ?, ?)",
                sorted(linked_rows),
            )
        connection.close()
        os.replace(temp_path, database_path)
    finally:
        if temp_path.exists():
            temp_path.unlink()

    return {
        "database": str(database_path),
        "source_items": len(source_items),
        "linked_source_rows": len(linked_rows),
        "sources_with_normalized_rows": sum(bool(row_counts[item_id]) for item_id in source_items),
    }


def _relative_path(path: Path, project_root: Path) -> str:
    try:
        return path.relative_to(project_root).as_posix()
    except ValueError:
        return path.as_posix()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
