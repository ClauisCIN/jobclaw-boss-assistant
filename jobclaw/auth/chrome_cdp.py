"""Connect JobClaw to a dedicated, visible system Chrome profile over CDP."""

from __future__ import annotations

import asyncio
import os
import logging
import shutil
import subprocess
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Playwright
from jobclaw.diagnostics import watch_page

logger = logging.getLogger(__name__)
_launched_processes = []


def _instrument(browser):
    def disconnected(*_):
        logger.warning(
            "BROWSER_DISCONNECTED processes=%s", [(p.pid, p.poll()) for p in _launched_processes]
        )

    browser.on("disconnected", disconnected)
    for context in browser.contexts:
        for page in context.pages:
            watch_page(page)
        context.on("page", watch_page)
    for proc in _launched_processes:
        logger.info("Chrome PID=%s exit_code=%s", proc.pid, proc.poll())
    return browser, browser.contexts[0]


CDP_ENDPOINT = "http://127.0.0.1:9223"
CHROME_PROFILE = Path.home() / ".jobclaw" / "chrome-profile"


def _find_chrome() -> Path:
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
        / "Google/Chrome/Application/chrome.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    located = shutil.which("chrome.exe")
    if located:
        return Path(located)
    raise FileNotFoundError(
        "Google Chrome was not found. Install Chrome, then retry `jobclaw login --platform boss`."
    )


async def connect_boss_chrome(
    playwright: Playwright,
    *,
    initial_url: str = "about:blank",
) -> tuple[Browser, BrowserContext]:
    """Start or attach to JobClaw's normal Chrome profile, keeping it visible."""
    try:
        browser = await playwright.chromium.connect_over_cdp(
            CDP_ENDPOINT, timeout=1500, no_defaults=True
        )
    except Exception:
        chrome = _find_chrome()
        CHROME_PROFILE.mkdir(parents=True, exist_ok=True)
        flags = [
            "--remote-debugging-port=9223",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={CHROME_PROFILE}",
            "--no-first-run",
            "--no-default-browser-check",
            initial_url,
        ]
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0)
        process = subprocess.Popen(
            [str(chrome), *flags],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )

        _launched_processes.append(process)
        logger.info("Chrome started PID=%s", process.pid)

        last_error: Exception | None = None
        for _ in range(40):
            if process.poll() is not None:
                logger.error("Chrome launcher exited code=%s", process.returncode)
            await asyncio.sleep(0.5)
            try:
                browser = await playwright.chromium.connect_over_cdp(
                    CDP_ENDPOINT,
                    timeout=1500,
                    no_defaults=True,
                )
                break
            except Exception as exc:
                last_error = exc
        else:
            raise RuntimeError(
                "Could not connect to the JobClaw Chrome session on port 9223. "
                "Close the JobClaw Chrome window and retry login."
            ) from last_error

    if not browser.contexts:
        raise RuntimeError("The connected Chrome profile has no browser context.")
    return _instrument(browser)
