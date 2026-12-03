"""Local, private search preferences for the person fund workbench."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


HISTORY_FILENAME = "person_fund_search_history.local.json"


def load_search_history(project_root: Path) -> dict[str, Any]:
    path = project_root / HISTORY_FILENAME
    if not path.exists():
        return {"person": "", "exclude": "", "person_history": [], "exclude_history": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        for field in ("person", "exclude"):
            if not isinstance(data.get(field), str):
                raise ValueError
            history = data.get(f"{field}_history")
            if not isinstance(history, list) or any(not isinstance(item, str) for item in history):
                raise ValueError
        return data
    except (ValueError, UnicodeError) as exc:
        raise ValueError("人员检索历史文件格式无效，请备份后移除本地历史文件。") from exc


def save_search_history(project_root: Path, person: str, exclude: str) -> dict[str, Any]:
    if not isinstance(person, str) or not isinstance(exclude, str):
        raise ValueError("人员名称和排除关键词必须为文本。")
    data = load_search_history(project_root)
    for field, value in (("person", person.strip()), ("exclude", exclude.strip())):
        data[field] = value
        data[f"{field}_history"] = list(dict.fromkeys(
            item for item in [value, *data[f"{field}_history"]] if item
        ))
    path = project_root / HISTORY_FILENAME
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return data
