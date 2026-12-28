from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.config import BROWSER_PROFILE_DIR

_BROWSER_LOCK = threading.Lock()
_LOGIN_STATE: dict[str, Any] = {
    "active": False,
    "platform": None,
    "message": "",
}

LOGIN_URLS = {
    "jd": "https://passport.jd.com/new/login.aspx",
    "taobao": "https://login.taobao.com/",
    "decathlon": "https://www.decathlon.com.cn/",
}


def _find_chrome_executable() -> str | None:
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


@contextmanager
def open_persistent_context(headless: bool = True) -> Iterator[Any]:
    """打开复用的本机持久化浏览器上下文（线程安全，避免 profile 锁冲突）。"""
    from playwright.sync_api import sync_playwright

    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    with _BROWSER_LOCK:
        with sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {
                "user_data_dir": str(BROWSER_PROFILE_DIR),
                "headless": headless,
                "viewport": {"width": 1366, "height": 860},
                "locale": "zh-CN",
                "timezone_id": "Asia/Shanghai",
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            }
            chrome_path = _find_chrome_executable()
            if chrome_path:
                launch_kwargs["executable_path"] = chrome_path

            context = p.chromium.launch_persistent_context(**launch_kwargs)
            try:
                yield context
            finally:
                try:
                    context.close()
                except Exception:
                    pass


def get_login_session_status() -> dict[str, Any]:
    return dict(_LOGIN_STATE)


def start_interactive_login(platform: str) -> dict[str, Any]:
    """在后台线程弹出可见浏览器窗口供用户手动扫码登录京东/淘宝。"""
    if platform not in LOGIN_URLS:
        return {"started": False, "message": f"不支持的平台: {platform}"}
    if _LOGIN_STATE["active"]:
        return {
            "started": False,
            "message": f"已有登录窗口正在运行（{_LOGIN_STATE['platform']}），请先完成并关闭该浏览器窗口。",
        }

    def _run() -> None:
        _LOGIN_STATE["active"] = True
        _LOGIN_STATE["platform"] = platform
        _LOGIN_STATE["message"] = f"已打开 {platform} 登录窗口，登录完成后直接关闭该浏览器窗口即可保存状态。"
        try:
            with open_persistent_context(headless=False) as context:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(LOGIN_URLS[platform], wait_until="domcontentloaded", timeout=30000)
                # 等待用户关闭浏览器或页面（最长 5 分钟）
                page.wait_for_event("close", timeout=300000)
        except Exception as exc:
            _LOGIN_STATE["message"] = f"登录会话结束: {exc}"
        finally:
            _LOGIN_STATE["active"] = False
            _LOGIN_STATE["platform"] = None

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return {
        "started": True,
        "message": f"正在本机弹出 Chrome 窗口打开 {platform} 登录页，请扫码登录后关闭窗口即可保存会话。",
    }
