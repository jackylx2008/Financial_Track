"""Minimal Tk launcher for the local HTML workbench."""

from __future__ import annotations

import logging
import re
import tkinter as tk
from html import unescape
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from flows.gui.html_workbench import HtmlWorkbenchServer
from flows.modules.config_loader import load_config
from logging_config import setup_logger


logger = logging.getLogger(__name__)


def bank_review_button_text(path: Path) -> str:
    """Read the review title for compatibility with older GUI callers."""
    base_title = "个人银行交易完整流水清单"
    try:
        with path.open("r", encoding="utf-8", errors="replace") as file:
            head = file.read(4096)
    except OSError:
        return f"打开{base_title}"
    match = re.search(r"<title>([^<]+)</title>", head, flags=re.IGNORECASE)
    title = unescape(match.group(1)).strip() if match else ""
    return f"打开{title}" if title.startswith(base_title) else f"打开{base_title}"


class WorkbenchLauncher:
    def __init__(self, root: tk.Tk, project_root: Path) -> None:
        self.root = root
        self.project_root = project_root.resolve()
        self.server: HtmlWorkbenchServer | None = None
        self.closing = False
        self.root.title("Financial Track")
        self.root.geometry("390x180")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.exit)
        self._center_window()

        style = ttk.Style(self.root)
        style.configure("LauncherTitle.TLabel", font=("Segoe UI", 14, "bold"))
        style.configure("LauncherHint.TLabel", foreground="#526662")

        frame = ttk.Frame(root, padding=22)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Financial Track 工作台", style="LauncherTitle.TLabel").pack(pady=(0, 7))
        ttk.Label(frame, text="启动本地工作台，或安全退出服务。", style="LauncherHint.TLabel").pack(pady=(0, 18))
        buttons = ttk.Frame(frame)
        buttons.pack()
        self.start_button = ttk.Button(buttons, text="启动工作台", command=self.start)
        self.start_button.pack(side="left", padx=7, ipadx=12, ipady=5)
        self.exit_button = ttk.Button(buttons, text="退出", command=self.exit)
        self.exit_button.pack(side="left", padx=7, ipadx=12, ipady=5)
        self.root.after(100, self._poll_dialog_requests)

    def start(self) -> None:
        try:
            if self.server is None:
                self.server = HtmlWorkbenchServer(self.project_root)
            self.server.start()
            if not self.server.open():
                messagebox.showwarning(
                    "浏览器未能自动打开",
                    f"本地工作台服务仍在运行，请手动访问：\n{self.server.url}",
                    parent=self.root,
                )
        except Exception as exc:
            logger.exception("Failed to start HTML workbench")
            messagebox.showerror("工作台启动失败", str(exc), parent=self.root)

    def exit(self) -> None:
        if self.server is not None and self.server.running:
            if not messagebox.askyesno(
                "工作流仍在运行",
                "是否安全取消当前任务并在任务退出后关闭本地服务？",
                parent=self.root,
            ):
                return
            self.closing = True
            try:
                self.server.cancel()
            except ValueError:
                pass
            self.root.after(100, self._finish_after_task)
            return
        self._shutdown()

    def _finish_after_task(self) -> None:
        if self.server is not None and self.server.running:
            self.root.after(100, self._finish_after_task)
            return
        self._shutdown()

    def _shutdown(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None
        self.root.destroy()

    def _poll_dialog_requests(self) -> None:
        if self.server is not None:
            self.server.poll_browse_requests(self._browse)
        if self.root.winfo_exists():
            self.root.after(100, self._poll_dialog_requests)

    def _browse(self, kind: str, current: str, title: str) -> str:
        current_path = Path(current).expanduser() if current else self.project_root
        if not current_path.is_absolute():
            current_path = self.project_root / current_path
        initial_dir = current_path if current_path.is_dir() else current_path.parent
        if kind == "directory":
            return filedialog.askdirectory(parent=self.root, initialdir=initial_dir, title=title)
        if kind == "save_file":
            return filedialog.asksaveasfilename(
                parent=self.root,
                initialdir=initial_dir,
                initialfile=current_path.name if current else "",
                defaultextension=".xlsx",
                filetypes=(("Excel 工作簿", "*.xlsx"), ("所有文件", "*.*")),
                title=title,
            )
        return filedialog.askopenfilename(parent=self.root, initialdir=initial_dir, title=title)

    def _center_window(self) -> None:
        self.root.update_idletasks()
        width, height = 390, 180
        x = max(0, (self.root.winfo_screenwidth() - width) // 2)
        y = max(0, (self.root.winfo_screenheight() - height) // 2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")


def run(project_root: Path) -> int:
    log_level = "INFO"
    try:
        config = load_config(project_root / "config.yaml")
        app_config = config.get("app", {})
        if isinstance(app_config, dict):
            log_level = str(app_config.get("log_level", log_level))
    except Exception:
        pass
    setup_logger(log_level=log_level, entry_name="main", log_dir=project_root / "logs")
    logger.info("Starting Financial Track HTML workbench launcher")
    root = tk.Tk()
    WorkbenchLauncher(root, project_root)
    root.mainloop()
    return 0
