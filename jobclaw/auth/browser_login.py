"""Interactive browser login for job platforms.

Opens a headed browser, lets the user log in manually, then extracts
and persists cookies for future use by scraper / applier layers.
"""

from __future__ import annotations

import json
import asyncio
import logging
import os
import stat
import time
from pathlib import Path

from playwright.async_api import async_playwright
from jobclaw.auth.chrome_cdp import connect_boss_chrome

logger = logging.getLogger(__name__)

COOKIE_DIR = Path.home() / ".jobclaw" / "cookies"

PLATFORM_CONFIG: dict[str, dict] = {
    "boss": {
        "login_url": "https://www.zhipin.com/",
        "success_indicator": "/web/geek/job",
        # `.user-nav` is present while logged out on the current BOSS page;
        # use the actual account avatar as the success signal.
        "success_selectors": [".nav-figure"],
        "domain": ".zhipin.com",
        "key_cookies": ["wt2", "wbg", "wd_guid"],
        "check_url": "https://www.zhipin.com/web/geek/job",
        "check_redirect_pattern": "/web/user",
    },
    "linkedin": {
        "login_url": "https://www.linkedin.com/login",
        "success_indicator": "/feed",
        "success_selectors": [".global-nav", "#global-nav"],
        "domain": ".linkedin.com",
        "key_cookies": ["li_at", "JSESSIONID"],
        "check_url": "https://www.linkedin.com/feed/",
        "check_redirect_pattern": "/login",
    },
}


async def interactive_login(platform: str) -> dict:
    """Open/attach to a visible browser and save cookies after manual confirmation."""
    if platform not in PLATFORM_CONFIG:
        raise ValueError(f"Unsupported platform: {platform}")

    config = PLATFORM_CONFIG[platform]
    playwright = await async_playwright().start()
    browser = None
    use_system_chrome = platform == "boss"
    try:
        if use_system_chrome:
            browser, context = await connect_boss_chrome(playwright)
            page = next((p for p in context.pages if "zhipin.com" in p.url), None)
            if page is None:
                page = await context.new_page()
                # Keep startup blank: direct BOSS startup was observed closing Chrome.
                print("请在此空白窗口手动打开 https://www.zhipin.com")
            await page.bring_to_front()
            print("请在 JobClaw Chrome 中完成登录，保持窗口打开，回到这里按回车保存会话。")
            wait_before_reading = True
        else:
            browser = await playwright.chromium.launch(headless=False)
            context = await browser.new_context()
            page = await context.new_page()
            await page.goto(config["login_url"], wait_until="domcontentloaded", timeout=30_000)
            print(f"Complete {platform} sign-in in the browser, then press Enter here.")
            wait_before_reading = True

        key_names = set(config["key_cookies"])
        while True:
            if wait_before_reading:
                await asyncio.to_thread(
                    input, "Press Enter after sign-in to save cookies (Ctrl+C to cancel): "
                )
            all_cookies = [
                cookie
                for cookie in await context.cookies()
                if cookie.get("domain", "").endswith(config["domain"].lstrip("."))
            ]
            key_cookies = {
                cookie["name"]: cookie["value"]
                for cookie in all_cookies
                if cookie["name"] in key_names
            }
            if key_cookies and (platform != "boss" or "wt2" in key_cookies):
                _save_cookies(platform, all_cookies)
                logger.info("Saved %d cookies for %s.", len(all_cookies), platform)
                return key_cookies
            raise RuntimeError(
                "No BOSS session cookies were found in the JobClaw Chrome profile. "
                "The sign-in may not have completed, or another Chrome profile was used."
            )
    finally:
        if browser and not use_system_chrome:
            try:
                await browser.close()
            except Exception as exc:
                logger.debug("Could not close the login browser cleanly: %s", exc)
        await playwright.stop()


def _save_cookies(platform: str, cookies: list[dict]) -> Path:
    """Save cookies to ~/.jobclaw/cookies/{platform}.json with 0600 permissions."""
    COOKIE_DIR.mkdir(parents=True, exist_ok=True)
    cookie_file = COOKIE_DIR / f"{platform}.json"

    # Add saved_at timestamp for expiry tracking
    data = {
        "saved_at": time.time(),
        "cookies": cookies,
    }
    cookie_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # Set file permissions to 600 (owner read/write only)
    try:
        os.chmod(cookie_file, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        logger.warning("Could not set cookie file permissions to 600")

    logger.info("Cookies saved to %s", cookie_file)
    return cookie_file


async def load_cookies(platform: str) -> list[dict] | None:
    """Load persisted cookies from ~/.jobclaw/cookies/{platform}.json.

    Returns:
        List of Playwright cookie dicts, or None if file doesn't exist.
    """
    cookie_file = COOKIE_DIR / f"{platform}.json"
    if not cookie_file.exists():
        return None

    try:
        data = json.loads(cookie_file.read_text(encoding="utf-8"))
        cookies = data.get("cookies", data)  # support both old (list) and new (dict) format
        if isinstance(cookies, list):
            return cookies
        return None
    except (json.JSONDecodeError, KeyError) as e:
        logger.warning("Failed to load cookies from %s: %s", cookie_file, e)
        return None


def get_cookie_age_hours(platform: str) -> float | None:
    """Return the age of the saved cookie file in hours, or None if not found."""
    cookie_file = COOKIE_DIR / f"{platform}.json"
    if not cookie_file.exists():
        return None
    try:
        data = json.loads(cookie_file.read_text(encoding="utf-8"))
        saved_at = data.get("saved_at")
        if saved_at:
            return (time.time() - saved_at) / 3600
    except Exception:
        pass
    return None


async def cookies_valid(platform: str) -> bool:
    """Check if saved cookies are still valid by visiting a protected page headlessly.

    Returns True if the page loads without redirecting to login.
    """
    if platform not in PLATFORM_CONFIG:
        return False

    cookies = await load_cookies(platform)
    if not cookies:
        return False

    config = PLATFORM_CONFIG[platform]
    if platform == "boss":
        key_names = set(config["key_cookies"])
        now = time.time()
        # Do not probe BOSS in a headless browser; that redirects automated
        # sessions to about:blank. This checks only that a saved, unexpired
        # login cookie exists, not that BOSS still accepts the session.
        return any(
            cookie.get("name") in key_names
            and (cookie.get("expires", 0) <= 0 or cookie.get("expires", 0) > now)
            for cookie in cookies
        )

    check_url = config.get("check_url")
    redirect_pattern = config.get("check_redirect_pattern")

    if not check_url or not redirect_pattern:
        # Can't validate without check config — assume valid if cookies exist
        return True

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context()
            await context.add_cookies(cookies)
            page = await context.new_page()

            await page.goto(check_url, wait_until="domcontentloaded", timeout=15_000)
            current_url = page.url

            await browser.close()

            # If redirected to login page, cookies are invalid
            if redirect_pattern in current_url:
                logger.info("Cookies for %s are expired (redirected to login)", platform)
                return False

            logger.info("Cookies for %s are valid", platform)
            return True

    except Exception as e:
        logger.warning("Cookie validation failed for %s: %s", platform, e)
        return False
