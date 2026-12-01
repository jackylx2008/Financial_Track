"""Platform-specific browser launch and Windows work-area positioning."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path


logger = logging.getLogger(__name__)


def open_workbench(url: str, title_marker: str, timeout_seconds: float = 10) -> bool:
    """Open a new workbench window and position it on the primary Windows work area."""
    if platform.system() != "Windows":
        opened = webbrowser.open_new(url)
        if not opened:
            logger.warning("System browser could not open workbench URL: %s", url)
        return opened

    existing = set(_windows_with_title(title_marker))
    chrome = _find_chrome()
    if chrome is not None:
        try:
            subprocess.Popen([str(chrome), "--new-window", url], close_fds=True)
        except OSError as exc:
            logger.warning("Chrome launch failed; using the default browser: %s", exc)
            chrome = None
    else:
        logger.info("Chrome was not found; using the default browser new-window path")

    if chrome is None:
        opened = webbrowser.open_new(url)
        if not opened:
            logger.warning("Default browser could not open workbench URL: %s", url)
            return False

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        candidates = [handle for handle in _windows_with_title(title_marker) if handle not in existing]
        if candidates:
            handle = candidates[-1]
            if _move_to_primary_work_area(handle):
                logger.info("Moved workbench window to the primary display work area")
            else:
                logger.warning("Could not position workbench window; the session URL remains available in the launcher")
                return False
            return True
        time.sleep(0.2)
    logger.warning("Timed out locating the new workbench window; the session URL remains available in the launcher")
    return False


def _find_chrome() -> Path | None:
    candidate = shutil.which("chrome.exe") or shutil.which("chrome")
    if candidate:
        return Path(candidate)
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as key:
            value, _ = winreg.QueryValueEx(key, "")
            path = Path(value)
            if path.is_file():
                return path
    except (ImportError, OSError):
        pass
    locations = (
        (os.environ.get("PROGRAMFILES", ""), "Google/Chrome/Application/chrome.exe"),
        (os.environ.get("PROGRAMFILES(X86)", ""), "Google/Chrome/Application/chrome.exe"),
        (os.environ.get("LOCALAPPDATA", ""), "Google/Chrome/Application/chrome.exe"),
    )
    for root, suffix in locations:
        if root:
            path = Path(root) / suffix
            if path.is_file():
                return path
    return None


def _windows_with_title(marker: str) -> list[int]:
    if platform.system() != "Windows":
        return []
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    found: list[int] = []
    enum_callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def callback(hwnd: int, _lparam: int) -> bool:
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        if marker.casefold() in title.value.casefold() and user32.IsWindowVisible(hwnd):
            found.append(int(hwnd))
        return True

    enum_callback = enum_callback_type(callback)
    user32.EnumWindows(enum_callback, 0)
    return found


def _move_to_primary_work_area(hwnd: int) -> bool:
    if platform.system() != "Windows":
        return False
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    rect = wintypes_rect()
    if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
        logger.warning("Could not read the primary display work area")
        return False
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    flags = 0x0004 | 0x0040  # SWP_NOZORDER | SWP_SHOWWINDOW
    moved = user32.SetWindowPos(
        hwnd,
        None,
        rect.left,
        rect.top,
        rect.right - rect.left,
        rect.bottom - rect.top,
        flags,
    )
    if not moved:
        return False
    user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
    return True


def wintypes_rect() -> ctypes.Structure:
    class RECT(ctypes.Structure):
        _fields_ = [(name, ctypes.c_long) for name in ("left", "top", "right", "bottom")]

    return RECT()
