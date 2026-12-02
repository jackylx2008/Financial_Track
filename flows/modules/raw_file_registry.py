from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REGISTRY_RELATIVE_PATH = Path("raw_data/raw_file_registry.json")
SUPPORTED_SUFFIXES = {
    ".pdf", ".csv", ".xls", ".xlsx", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".heic"
}
REGISTRY_VERSION = 1
NORMALIZER_VERSION = 1
REPLACE_RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8, 1.6)
logger = logging.getLogger(__name__)


class RawFileRegistry:
    """Local JSON index and per-file normalization cache for raw_data files."""

    def __init__(self, project_root: Path, email_attachment_paths: set[Path] | None = None) -> None:
        self.project_root = project_root.resolve()
        self.path = self.project_root / REGISTRY_RELATIVE_PATH
        self.email_attachment_paths = {
            candidate.resolve() for candidate in (email_attachment_paths or set())
        }
        self.payload = self._load()
        self.files: dict[str, dict[str, Any]] = {
            str(item.get("relative_path", "")): item
            for item in self.payload.get("files", [])
            if isinstance(item, dict) and item.get("relative_path")
        }
        self._refresh_index()

    def get_cached_transactions(self, source_path: Path, options_sha256: str = "") -> list[dict[str, Any]] | None:
        record = self.files.get(self._relative(source_path))
        if not record or not record.get("exists"):
            return None
        cache = record.get("normalization_cache")
        if not isinstance(cache, dict):
            return None
        if (
            cache.get("sha256") != record.get("sha256")
            or cache.get("normalizer_version") != NORMALIZER_VERSION
            or cache.get("options_sha256", "") != options_sha256
            or not isinstance(cache.get("transactions"), list)
        ):
            return None
        return cache["transactions"]

    def cache_transactions(
        self,
        source_path: Path,
        transactions: list[dict[str, Any]],
        options_sha256: str = "",
    ) -> None:
        key = self._relative(source_path)
        record = self.files.get(key)
        if record is None:
            self._register_one(source_path)
            record = self.files[key]
        record["normalization_cache"] = {
            "sha256": record.get("sha256", ""),
            "normalizer_version": NORMALIZER_VERSION,
            "options_sha256": options_sha256,
            "processed_at_utc": _now(),
            "transactions": transactions,
        }
        self._save()

    def _refresh_index(self) -> None:
        raw_root = self.project_root / "raw_data"
        present: set[str] = set()
        if raw_root.is_dir():
            for source_path in sorted(raw_root.rglob("*")):
                if not source_path.is_file() or source_path == self.path:
                    continue
                if source_path.suffix.lower() in SUPPORTED_SUFFIXES:
                    self._register_one(source_path)
                    present.add(self._relative(source_path))
        for relative, record in self.files.items():
            if relative.startswith("raw_data/") and relative not in present:
                record["exists"] = False
        self._save()

    def _register_one(self, source_path: Path) -> None:
        resolved = source_path.resolve()
        relative = self._relative(resolved)
        if not resolved.is_file():
            return
        stat = resolved.stat()
        digest = _sha256(resolved)
        previous = self.files.get(relative, {})
        unchanged = previous.get("sha256") == digest
        cache = previous.get("normalization_cache") if unchanged else None
        self.files[relative] = {
            "relative_path": relative,
            "source_category": self._category(resolved),
            "file_type": resolved.suffix.lower().lstrip("."),
            "byte_size": stat.st_size,
            "modified_at_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "sha256": digest,
            "exists": True,
            "first_seen_at_utc": previous.get("first_seen_at_utc", _now()),
            "last_seen_at_utc": _now(),
            "normalization_cache": cache,
        }

    def _category(self, path: Path) -> str:
        if path in self.email_attachment_paths or "financial_email" in path.parts:
            return "email_attachment"
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".heic"}:
            return "transaction_or_service_screenshot"
        if "bank" in path.parts:
            return "bank_manual_or_extracted"
        return "raw_document"

    def _relative(self, path: Path) -> str:
        resolved = path.resolve()
        try:
            return resolved.relative_to(self.project_root).as_posix()
        except ValueError:
            return resolved.as_posix()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": REGISTRY_VERSION, "files": []}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": REGISTRY_VERSION, "files": []}
        if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
            return {"version": REGISTRY_VERSION, "files": []}
        return payload

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": REGISTRY_VERSION,
            "updated_at_utc": _now(),
            "files": sorted(self.files.values(), key=lambda item: item["relative_path"]),
        }
        handle, temporary_name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        os.close(handle)
        temporary_path = Path(temporary_name)
        try:
            temporary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _replace_registry_file(temporary_path, self.path)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()
        self.payload = payload


def _replace_registry_file(temporary_path: Path, destination: Path) -> None:
    """重试短暂的访问/共享冲突，始终保持原子替换，不删除旧索引。"""
    for attempt in range(len(REPLACE_RETRY_DELAYS) + 1):
        try:
            os.replace(temporary_path, destination)
        except OSError as exc:
            access_conflict = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in {5, 32, 33}
            if not access_conflict or attempt == len(REPLACE_RETRY_DELAYS):
                raise
            time.sleep(REPLACE_RETRY_DELAYS[attempt])
        else:
            if attempt:
                logger.info("原始文件索引原子替换重试成功，尝试次数=%s", attempt + 1)
            return


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
