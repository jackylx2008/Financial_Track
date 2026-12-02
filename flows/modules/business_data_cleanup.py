"""Safely clear selected generated and downloaded business data directories."""

from __future__ import annotations

import shutil
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CleanupTarget:
    key: str
    title: str
    description: str
    paths: tuple[Path, ...]


def cleanup_targets(project_root: Path, config: dict[str, Any]) -> dict[str, CleanupTarget]:
    root = project_root.resolve()
    raw_root = root / "raw_data"
    processed_root = root / "processed_data"
    normalized_root = root / "normalized_data"
    email_section = config.get("financial_email", {})
    email_output = Path(str(email_section.get("output_dir", "raw_data/financial_email"))).expanduser()
    if not email_output.is_absolute():
        email_output = root / email_output

    return {
        "normalized": CleanupTarget(
            key="normalized",
            title="清除归一化业务数据",
            description=(
                "删除 normalized_data/ 三类 JSONL、processed_data/normalization/ 过程结果，以及资金池、账本和校核数据。"
            ),
            paths=tuple(
                [normalized_root, processed_root / "normalization"]
                + [processed_root / name for name in ("fund_pool", "ledger", "review")]
            ),
        ),
        "email_raw": CleanupTarget(
            key="email_raw",
            title="清除126邮箱原始数据",
            description="删除邮箱下载记录与附件，以及从邮件附件提取到 raw_data/bank 的文件。",
            paths=(email_output.absolute(), raw_root / "bank"),
        ),
        "pdf_html_review": CleanupTarget(
            key="pdf_html_review",
            title="清除 PDF 转 HTML 审核数据",
            description=(
                "删除 PDF 表格审核页、哈希索引、识别缓存、OCR 核验结果和人工审核记录。"
            ),
            paths=(processed_root / "pdf_html_review",),
        ),
    }


def clear_business_data(project_root: Path, config: dict[str, Any], key: str) -> dict[str, Any]:
    """Remove a fixed set of configured data directories after validating every path."""
    root = project_root.resolve()
    targets = cleanup_targets(root, config)
    target = targets.get(key)
    if target is None:
        raise ValueError("未知的数据清理选项")

    allowed_roots_by_target = {
        "normalized": [root / "normalized_data", root / "processed_data"],
        "email_raw": [root / "raw_data"],
        "pdf_html_review": [root / "processed_data"],
    }
    allowed_roots = allowed_roots_by_target[key]
    resolved_allowed_roots = []
    for allowed_root in allowed_roots:
        resolved_allowed_root = allowed_root.resolve()
        if allowed_root.is_symlink() or root not in resolved_allowed_root.parents:
            raise ValueError(f"允许清理目录不在项目目录内或是符号链接：{allowed_root}")
        resolved_allowed_roots.append(resolved_allowed_root)
    for path in target.paths:
        if path.is_symlink():
            raise ValueError(f"清理目标是符号链接，已停止以避免删除其他位置的数据：{path}")
        resolved_path = path.resolve()
        within_allowed_root = any(
            allowed_root in resolved_path.parents
            or (key == "normalized" and resolved_path == (root / "normalized_data").resolve())
            for allowed_root in resolved_allowed_roots
        )
        if not within_allowed_root:
            raise ValueError(f"清理目标超出允许的数据目录：{path}")
        if resolved_path.exists() and not resolved_path.is_dir():
            raise ValueError(f"清理目标不是目录，已停止：{path}")

    for path in target.paths:
        if path.exists():
            shutil.rmtree(path)
    if key == "email_raw":
        _prune_raw_file_registry(root, target.paths)

    return {"status": "cleared", "target": target.key, "paths": [str(path) for path in target.paths]}


def _prune_raw_file_registry(project_root: Path, removed_roots: tuple[Path, ...]) -> None:
    registry_path = project_root / "raw_data" / "raw_file_registry.json"
    if not registry_path.is_file():
        return
    try:
        payload = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    records = payload.get("files", []) if isinstance(payload, dict) else []
    resolved_roots = [path.resolve() for path in removed_roots]
    payload["files"] = [
        record
        for record in records
        if isinstance(record, dict)
        and not any(
            _is_within(project_root / str(record.get("relative_path", "")), removed_root)
            for removed_root in resolved_roots
        )
    ]
    registry_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent)
        return True
    except ValueError:
        return False
