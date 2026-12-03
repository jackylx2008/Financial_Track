"""Local HTTP workbench for Financial Track GUI workflows."""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import platform
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import asdict
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlparse

from flows.gui.normalization_results import load_unresolved_files
from flows.gui.review_file_server import ReviewFileServer
from flows.gui.task_runner import TaskEvent, TaskRunner
from flows.gui.browser_window import open_workbench
from flows.gui.workflows import (
    WorkflowSpec,
    build_command,
    format_command,
    workflows_for_android_apps,
)
from flows.modules.android_capture_config import load_android_app_configs
from flows.modules.amount_display import format_amount
from flows.modules.bank_balance_snapshot import load_bank_balance_snapshot
from flows.modules.person_search_history import load_search_history, save_search_history
from flows.modules.business_data_cleanup import clear_business_data, cleanup_targets
from flows.modules.config_loader import get_cloudstation_root, load_config
from flows.modules.icbc_credit_pdf_source_review import (
    load_icbc_credit_pdf_groups,
    save_icbc_credit_pdf_selection,
    selected_group_token,
    write_icbc_credit_pdf_review_html,
)
logger = logging.getLogger(__name__)
ASSET_DIR = Path(__file__).with_name("workbench_assets")
LOG_LIMIT = 30000


class HtmlWorkbenchServer:
    """Own the workbench HTTP service, workflow runner, local dialogs, and review servers."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root.resolve()
        self.config_path = self.project_root / "config.yaml"
        self.config = load_config(self.config_path)
        self._fund_pool_output_path = self.project_root / "processed_data/fund_pool"
        try:
            app_names = tuple(item.name for item in load_android_app_configs(os.environ))
        except ValueError as exc:
            app_names = ()
            logger.error("安卓 App 配置错误：%s", exc)
        self.workflows = workflows_for_android_apps(app_names)
        self.workflow_by_key = {item.key: item for item in self.workflows}
        self.runner = TaskRunner()
        self.token = secrets.token_urlsafe(32)
        self.title_marker = "Financial Track · Local Workbench"
        self._lock = threading.RLock()
        self._logs: deque[dict[str, Any]] = deque(maxlen=LOG_LIMIT)
        self._log_sequence = 0
        self._status = "就绪"
        self._active_workflow = ""
        self._current_object = "—"
        self._progress: dict[str, int] | None = None
        self._started_at: float | None = None
        self._elapsed_seconds = 0.0
        self._review_servers: dict[str, ReviewFileServer] = {}
        self._browse_requests: Queue[dict[str, Any]] = Queue()
        self._shutdown = threading.Event()
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._event_thread = threading.Thread(target=self._consume_events, name="workbench-events", daemon=True)
        self._event_thread.start()

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("HTML 工作台服务尚未启动")
        return f"http://127.0.0.1:{self._server.server_port}/?session={self.token}"

    @property
    def running(self) -> bool:
        return self.runner.running

    def start(self) -> str:
        if self._server is not None:
            return self.url
        handler = _handler_factory(self)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self._server_thread = threading.Thread(
            target=self._server.serve_forever,
            name="financial-track-workbench",
            daemon=True,
        )
        self._server_thread.start()
        logger.info("HTML 工作台本地服务已启动：127.0.0.1:%s", self._server.server_port)
        return self.url

    def open(self) -> bool:
        return open_workbench(self.url, self.title_marker)

    def close(self) -> None:
        self._shutdown.set()
        for review_server in self._review_servers.values():
            review_server.close()
        self._review_servers.clear()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._server_thread is not None:
            self._server_thread.join(timeout=2)
            self._server_thread = None

    def poll_browse_requests(self, dialog_handler: Callable[[str, str, str], str]) -> None:
        while True:
            try:
                request = self._browse_requests.get_nowait()
            except Empty:
                break
            try:
                request["result"] = dialog_handler(
                    str(request.get("kind", "file")),
                    str(request.get("current", "")),
                    str(request.get("title", "选择文件")),
                )
            except Exception as exc:  # A dialog failure should not take down the server.
                request["error"] = str(exc)
            finally:
                request["event"].set()

    def workflow_payload(self) -> list[dict[str, Any]]:
        return [_workflow_to_dict(item) for item in self.workflows]

    def cleanup_payload(self) -> list[dict[str, Any]]:
        return [
            {
                "key": target.key,
                "title": target.title,
                "description": target.description,
                "paths": [str(path) for path in target.paths],
            }
            for target in cleanup_targets(self.project_root, self.config).values()
        ]

    def cleanup_data(self, key: str) -> dict[str, Any]:
        with self._lock:
            if self.runner.running or self._status in {"运行中", "正在取消"}:
                raise ValueError("工作流运行期间不能清理数据")
            result = clear_business_data(self.project_root, self.config, key)
        title = next(item["title"] for item in self.cleanup_payload() if item["key"] == key)
        self._append_log(f"已清理 [{title}]：{'；'.join(result['paths'])}", "success")
        return result

    def state(self, after: int = 0) -> dict[str, Any]:
        with self._lock:
            elapsed = self._elapsed_seconds
            if self._started_at is not None:
                elapsed = time.monotonic() - self._started_at
            return {
                "status": self._status,
                "active_workflow": self._active_workflow,
                "current_object": self._current_object,
                "progress": self._progress,
                "elapsed_seconds": round(elapsed, 1),
                "running": self.runner.running,
                "logs": [entry for entry in self._logs if entry["id"] > after],
                "last_log_id": self._log_sequence,
            }

    def config_payload(self) -> dict[str, Any]:
        return {
            "config_path": str(self.config_path),
            "project_root": str(self.project_root),
            "common_env_path": str(self.project_root / "common.env"),
            "logs_dir": str(self.project_root / "logs"),
            "cloudstation_root": str(get_cloudstation_root()),
            "python_version": platform.python_version(),
            "ai_config": "AI.env（本机私有文件）",
            "ai_state": "仅在 AI 工作流执行时连接",
        }

    def reload_config(self, path: str) -> dict[str, Any]:
        if self.runner.running:
            raise ValueError("任务运行期间不能重新加载配置")
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.project_root / candidate
        loaded = load_config(candidate)
        self.config_path = candidate.resolve()
        self.config = loaded
        return self.config_payload()

    def preview(self, key: str, values: dict[str, Any]) -> dict[str, str]:
        spec = self._workflow(key)
        normalized = self._normalize_values(spec, values)
        command = build_command(spec, normalized, self.project_root)
        return {"command": format_command(command)}

    def start_workflow(self, key: str, values: dict[str, Any]) -> dict[str, str]:
        if self.runner.running:
            raise ValueError("已有工作流正在运行")
        spec = self._workflow(key)
        normalized = self._normalize_values(spec, values)
        command = build_command(spec, normalized, self.project_root)
        if spec.key == "fund_pool":
            output_dir = str(normalized.get("output_dir") or "processed_data/fund_pool")
            self._fund_pool_output_path = self._resolve_path(output_dir)
        with self._lock:
            self._status = "运行中"
            self._active_workflow = spec.title
            self._current_object = spec.title
            self._progress = None
            self._started_at = time.monotonic()
            self._elapsed_seconds = 0
        self._append_log(f"开始执行 [{spec.title}]", "success")
        self._append_log(format_command(command), "command")
        self.runner.start(command, self.project_root)
        return {"status": "started", "workflow": spec.title, "workflow_key": spec.key}

    def cancel(self) -> dict[str, str]:
        if not self.runner.request_cancel():
            raise ValueError("当前没有可取消的工作流")
        with self._lock:
            self._status = "正在取消"
        return {"status": "cancelling"}

    def clear_logs(self) -> dict[str, str]:
        with self._lock:
            self._logs.clear()
            self._append_log("界面日志已清空；磁盘日志保留。", "info")
        return {"status": "cleared"}

    def unresolved_files(self) -> list[dict[str, str]]:
        return load_unresolved_files(self.project_root)

    def fund_pool_report(self) -> dict[str, Any]:
        report_path = self._fund_pool_output_path / "personal_fund_pool.json"
        if not report_path.is_file():
            raise FileNotFoundError("个人资金池数据尚未生成，请先运行个人资金池工作流")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            raise ValueError("个人资金池数据格式无效")
        return report

    def person_funds(self, person: str = "", sort_order: str = "desc", exclude: str = "") -> dict[str, Any]:
        from flows.modules.person_fund_view import load_person_funds

        keyword = person.strip()
        if not keyword:
            self._append_log("人员往来检索未执行：请先输入人员名称关键词。", "info")
            return {"person_keyword": "", "exclude_keyword": exclude, "excluded_count": 0,
                    "sort_order": sort_order, "rows": []}
        result = load_person_funds(self.project_root, keyword, sort_order, exclude)
        rows = result["rows"]
        safe_keyword = keyword.replace("\r", " ").replace("\n", " ")
        safe_exclude = exclude.strip().replace("\r", " ").replace("\n", " ") or "无"
        self._append_log(
            f"人员往来检索：关键词“{safe_keyword}”；匹配字段=对方名称或对方账号后四位；方向=转入/转出；"
            f"排除词={safe_exclude}；排除 {result['excluded_count']} 条；"
            f"时间排序={'升序' if result['sort_order'] == 'asc' else '降序'}；命中 {len(rows)} 条。",
            "info",
        )
        for index, row in enumerate(result.get("excluded_rows", []), start=1):
            summary = str(row.get("summary") or "无摘要").replace("\r", " ").replace("\n", " ")
            self._append_log(
                f"排除 {index}/{result['excluded_count']}：{row.get('date') or '无日期'}；"
                f"对方={row.get('person') or '未知'}；命中排除词={'、'.join(row.get('excluded_by', []))}；"
                f"金额={format_amount(row.get('amount'), missing='未知')} {row.get('currency') or ''}；摘要={summary}；"
                f"流水ID={row.get('entry_id') or '未知'}。",
                "warning",
            )
        for index, row in enumerate(rows, start=1):
            summary = str(row.get("summary") or "无摘要").replace("\r", " ").replace("\n", " ")
            source_pages = "、".join(
                f"{source['file_name']} 第{source['page']}页" if source["is_pdf"]
                else f"{source['file_name']} 第{source['row']}行" if source.get("row")
                else source["file_name"]
                for source in row.get("source_files", [])
            ) or "无来源文件"
            self._append_log(
                f"匹配 {index}/{len(rows)}：{row.get('date') or '无日期'}；对方={row.get('person') or '未知'}；"
                f"本方账户={row.get('our_account') or '未知'}；对方账号={row.get('counterparty_account') or '未知'}；"
                f"{row.get('type')}；金额={format_amount(row.get('amount'), missing='未知')} {row.get('currency') or ''}；"
                f"命中词={'、'.join(row.get('matched_keywords', [])) or '全部'}；摘要={summary}；"
                f"来源定位={source_pages}；流水ID={row.get('entry_id') or '未知'}。",
                "info",
            )
        return result

    def person_fund_pdf(self, entry_id: str, source_index: int, *, screenshot: bool = False) -> bytes:
        from flows.modules.person_fund_view import render_source_pdf

        return render_source_pdf(self.project_root, entry_id, source_index, screenshot=screenshot)

    def person_fund_source_file(self, entry_id: str, source_index: int) -> tuple[bytes, str, str]:
        from flows.modules.person_fund_view import read_source_file

        return read_source_file(self.project_root, entry_id, source_index)

    def open_review(self, key: str) -> dict[str, str]:
        path, saver = self._review_target(key)
        server = self._review_servers.get(key)
        if server is not None:
            server.close()
        server = ReviewFileServer(path, self.project_root / "raw_data", selection_saver=saver)
        self._review_servers[key] = server
        url = server.start()
        import webbrowser

        opened = webbrowser.open_new(url)
        safe_url = url.split("?", 1)[0]
        self._append_log(
            f"审核页面已准备：{safe_url}" if opened else "浏览器未能自动打开审核页，请从返回地址手动访问。",
            "success" if opened else "warning",
        )
        return {"url": url, "opened": str(opened).lower()}

    def _review_target(
        self,
        key: str,
    ) -> tuple[Path, Callable[[dict[str, object]], dict[str, object]] | None]:
        normalized = self.project_root / "processed_data/normalization"
        targets = {
            "bank": normalized / "bank_transactions_full_review.html",
            "payment": normalized / "payment_transactions_full_review.html",
            "orders": normalized / "orders_full_review.html",
            "pdf": self.project_root / "processed_data/pdf_html_review/bank_pdf_tables_review.html",
        }
        if key == "icbc_credit_source":
            manifest = self.project_root / "raw_data/financial_email/extracted_attachments/attachment_extract_manifest.json"
            raw_root = self.project_root / "raw_data"
            selection_file = self.config.get("bank_transaction_review", {}).get(
                "source_selection_file", "raw_data/bank_source_selection.local.txt"
            )
            selection = self._resolve_path(str(selection_file))
            groups = load_icbc_credit_pdf_groups(manifest, raw_root)
            token = selected_group_token(selection, groups)
            output = normalized / "icbc_credit_pdf_source_review.html"
            write_icbc_credit_pdf_review_html(output, groups, token)

            def save(payload: dict[str, object]) -> dict[str, object]:
                return save_icbc_credit_pdf_selection(
                    selection,
                    groups,
                    str(payload.get("authoritative_group_token") or "").strip(),
                )

            return output, save
        path = targets.get(key)
        if path is None:
            raise ValueError("未知的审核页面")
        if not path.is_file():
            raise FileNotFoundError(f"审核页面尚未生成：{path}")
        return path, None

    def _resolve_path(self, value: str) -> Path:
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (self.project_root / path).resolve()

    def _workflow(self, key: str) -> WorkflowSpec:
        spec = self.workflow_by_key.get(key)
        if spec is None:
            raise ValueError("未知工作流")
        return spec

    def _normalize_values(self, spec: WorkflowSpec, values: dict[str, Any]) -> dict[str, str | bool]:
        normalized: dict[str, str | bool] = {}
        for field in spec.fields:
            value = values.get(field.key, field.default)
            normalized[field.key] = bool(value) if field.kind == "bool" else str(value or "")
        if any(field.key == "config" for field in spec.fields):
            normalized["config"] = str(values.get("config") or self.config_path)
        elif spec.key in {"email", "email_normalize"}:
            normalized["config"] = str(self.config_path)
        return normalized

    def _consume_events(self) -> None:
        while not self._shutdown.is_set():
            try:
                event = self.runner.events.get(timeout=0.2)
            except Empty:
                continue
            self._consume_event(event)

    def _consume_event(self, event: TaskEvent) -> None:
        if event.kind == "output":
            tag = _log_tag(event.message)
            self._append_log(event.message, tag)
            with self._lock:
                self._current_object = event.message[:120]
                match = re.search(r"(?:\[)?(\d+)\s*/\s*(\d+)", event.message)
                if match and int(match.group(2)) > 0:
                    self._progress = {"current": int(match.group(1)), "total": int(match.group(2))}
        elif event.kind == "error":
            self._append_log(event.message, "error")
        elif event.kind == "cancelling":
            self._append_log(event.message, "warning")
        elif event.kind == "finished":
            cancelled = event.message == "任务已取消"
            status = "已取消" if cancelled else "完成" if event.returncode == 0 else "失败"
            tag = "warning" if cancelled else "success" if event.returncode == 0 else "error"
            self._append_log(f"{event.message}；耗时 {_format_elapsed(event.elapsed_seconds)}", tag)
            with self._lock:
                self._status = status
                self._active_workflow = ""
                self._elapsed_seconds = event.elapsed_seconds
                self._started_at = None
                self._progress = {"current": 1, "total": 1} if status == "完成" else None

    def _append_log(self, message: str, tag: str) -> None:
        with self._lock:
            self._log_sequence += 1
            self._logs.append(
                {
                    "id": self._log_sequence,
                    "time": datetime.now().astimezone().strftime("%H:%M:%S"),
                    "message": message,
                    "tag": tag,
                }
            )


def _workflow_to_dict(spec: WorkflowSpec) -> dict[str, Any]:
    return {
        "key": spec.key,
        "title": spec.title,
        "description": spec.description,
        "fields": [asdict(field) for field in spec.fields],
    }


def _format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _log_tag(line: str) -> str:
    severity = re.search(r"\b(DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL)\s+-\s", line, re.IGNORECASE)
    if severity:
        level = severity.group(1).upper()
        if level in {"ERROR", "CRITICAL"}:
            return "error"
        if level in {"WARN", "WARNING"}:
            return "warning"
        return "info"

    lowered = line.lower()
    if any(token in lowered for token in ("error", "failed", "traceback", "错误", "失败")):
        return "error"
    if any(token in lowered for token in ("warning", "warn", "警告", "跳过")):
        return "warning"
    if any(token in lowered for token in ("success", "completed", "saved", "成功", "完成", "已保存")):
        return "success"
    return "info"


def _handler_factory(app: HtmlWorkbenchServer) -> type[BaseHTTPRequestHandler]:
    class WorkbenchHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            parsed = urlparse(self.path)
            if parsed.path == "/" or parsed.path.startswith("/assets/"):
                self._serve_static(parsed.path)
                return
            if not self._authorized():
                self._send_json({"error": "无效的本地工作台会话"}, HTTPStatus.FORBIDDEN)
                return
            if parsed.path == "/api/workflows":
                self._send_json({"workflows": app.workflow_payload()})
            elif parsed.path == "/api/cleanup/targets":
                self._send_json({"targets": app.cleanup_payload()})
            elif parsed.path == "/api/state":
                after = int(parse_qs(parsed.query).get("after", ["0"])[0] or 0)
                self._send_json(app.state(after))
            elif parsed.path == "/api/config":
                self._send_json(app.config_payload())
            elif parsed.path == "/api/unresolved":
                self._send_json({"files": app.unresolved_files()})
            elif parsed.path == "/api/fund-pool":
                try:
                    self._send_json(app.fund_pool_report())
                except FileNotFoundError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    self._send_json({"error": f"读取个人资金池数据失败：{exc}"}, HTTPStatus.BAD_REQUEST)
            elif parsed.path == "/api/bank-balances":
                try:
                    selected_date = parse_qs(parsed.query).get("date", [""])[0]
                    settings = app.config.get("bank_balance_snapshot", {})
                    path = app._resolve_path(str(settings.get("input_path") or "normalized_data/bank_transactions.jsonl"))
                    self._send_json(load_bank_balance_snapshot(path, selected_date, settings.get("account_rules")))
                except FileNotFoundError:
                    self._send_json({"error": "未找到银行归一化数据，请先运行交易归一化。"}, HTTPStatus.NOT_FOUND)
                except (ValueError, OSError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            elif parsed.path == "/api/person-funds/history":
                try:
                    with app._lock:
                        self._send_json(load_search_history(app.project_root))
                except (ValueError, OSError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            elif parsed.path == "/api/person-funds":
                query = parse_qs(parsed.query)
                person = query.get("person", [""])[0]
                sort_order = query.get("sort", ["desc"])[0]
                exclude = query.get("exclude", [""])[0]
                self._send_json(app.person_funds(person, sort_order, exclude))
            elif parsed.path in {"/api/person-funds/pdf", "/api/person-funds/screenshot"}:
                try:
                    entry_id = parse_qs(parsed.query).get("entry", [""])[0]
                    source_index = int(parse_qs(parsed.query).get("source", ["0"])[0])
                    body = app.person_fund_pdf(entry_id, source_index, screenshot=parsed.path.endswith("screenshot"))
                except (ValueError, FileNotFoundError, OSError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_bytes(body, "image/png" if parsed.path.endswith("screenshot") else "application/pdf")
            elif parsed.path == "/api/person-funds/file":
                try:
                    query = parse_qs(parsed.query)
                    body, content_type, filename = app.person_fund_source_file(
                        query.get("entry", [""])[0], int(query.get("source", ["0"])[0]),
                    )
                except (ValueError, FileNotFoundError, OSError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_bytes(body, content_type, filename=filename)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            parsed = urlparse(self.path)
            if not self._authorized():
                self._send_json({"error": "无效的本地工作台会话"}, HTTPStatus.FORBIDDEN)
                return
            try:
                payload = self._payload()
                if parsed.path == "/api/preview":
                    result = app.preview(str(payload.get("workflow", "")), payload.get("values", {}))
                elif parsed.path == "/api/person-funds/history":
                    with app._lock:
                        result = save_search_history(
                            app.project_root, payload.get("person", ""), payload.get("exclude", ""),
                        )
                elif parsed.path == "/api/start":
                    result = app.start_workflow(str(payload.get("workflow", "")), payload.get("values", {}))
                elif parsed.path == "/api/cancel":
                    result = app.cancel()
                elif parsed.path == "/api/logs/clear":
                    result = app.clear_logs()
                elif parsed.path == "/api/cleanup":
                    result = app.cleanup_data(str(payload.get("target", "")))
                elif parsed.path == "/api/config/reload":
                    result = app.reload_config(str(payload.get("path", "")))
                elif parsed.path == "/api/browse":
                    result = self._browse(payload)
                elif parsed.path == "/api/review":
                    result = app.open_review(str(payload.get("key", "")))
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
            except (ValueError, FileNotFoundError, OSError) as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json(result)

        def _authorized(self) -> bool:
            authorization = self.headers.get("Authorization", "")
            query_token = parse_qs(urlparse(self.path).query).get("session", [""])[0]
            return authorization == f"Bearer {app.token}" or query_token == app.token

        def _serve_static(self, path: str) -> None:
            requested = "index.html" if path == "/" else path.removeprefix("/assets/")
            if path != "/" and not path.startswith("/assets/"):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            file_path = (ASSET_DIR / requested).resolve()
            if ASSET_DIR.resolve() not in file_path.parents or not file_path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            body = file_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mimetypes.guess_type(file_path.name)[0] or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _payload(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1_000_000:
                raise ValueError("请求数据大小无效")
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("请求数据必须为对象")
            return value

        def _browse(self, payload: dict[str, Any]) -> dict[str, str]:
            request = {
                "kind": str(payload.get("kind", "file")),
                "current": str(payload.get("current", "")),
                "title": str(payload.get("title", "选择文件")),
                "event": threading.Event(),
            }
            app._browse_requests.put(request)
            if not request["event"].wait(timeout=120):
                raise ValueError("文件选择窗口等待超时")
            if request.get("error"):
                raise ValueError(str(request["error"]))
            return {"path": str(request.get("result", ""))}

        def _send_json(self, value: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, body: bytes, content_type: str, *, filename: str = "") -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                disposition = "inline" if content_type.startswith("text/") else "attachment"
                self.send_header(
                    "Content-Disposition",
                    f"{disposition}; filename=source; filename*=UTF-8''{quote(filename)}",
                )
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    return WorkbenchHandler
