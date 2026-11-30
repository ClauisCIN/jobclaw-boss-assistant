"""Boss直聘 auto-apply adapter — 打招呼 (chat greeting) flow."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import datetime, timezone
from string import Template
from typing import Self

from playwright.async_api import Browser, Page, Playwright, async_playwright

from jobclaw.auth.chrome_cdp import connect_boss_chrome
from jobclaw.applier.base import BaseApplier
from jobclaw.applier.captcha import detect_captcha, notify_captcha
from jobclaw.applier.history import ApplyHistory
from jobclaw.greeting import MAX_GREETING_LENGTH
from jobclaw.config import Settings
from jobclaw.models import Application, ApplicationStatus, Job, JobSource, Profile

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Selectors — multiple fallbacks for resilience
# ---------------------------------------------------------------------------

_BTN_START_CHAT = [
    "a.btn-startchat",  # primary CTA
    ".job-detail-box .btn-startchat",
    "a[ka='job_detail_chat']",
    "a:has-text('立即沟通')",
    "div.job-op a.btn",  # broad fallback
]

_BTN_CONTINUE_CHAT = [
    "a:has-text('继续沟通')",
    "a.btn-startchat:has-text('继续沟通')",
]

_CHAT_INPUT = [
    "#chat-input",
    ".chat-input textarea",
    "div.chat-editor textarea",
    "[contenteditable='true'].chat-input",
    "div.edit-area [contenteditable='true']",
    "textarea[name='msg']",
]

_BTN_SEND = [
    "button.btn-send",
    "button:has-text('发送')",
    ".chat-op button[type='submit']",
    "div.message-controls button.btn-v2",
]

_DAILY_LIMIT_TEXT = [
    "今日沟通人数已达上限",
    "今日投递次数已用完",
    "今天的机会已用完",
]


class BossApplier(BaseApplier):
    """Auto-apply to jobs on Boss直聘 via the 打招呼 chat flow.

    Usage::

        async with BossApplier(settings) as applier:
            result = await applier.apply(job, profile)

    The applier manages its own Playwright browser lifecycle and
    cookie-based authentication (same mechanism as BossScraper).
    """

    def __init__(
        self,
        settings: Settings,
        *,
        notifier: object | None = None,
        history: ApplyHistory | None = None,
    ) -> None:
        self._settings = settings
        self._notifier = notifier
        self._history = history or ApplyHistory()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None

    # -- lifecycle ----------------------------------------------------------

    async def __aenter__(self) -> Self:
        self._playwright = await async_playwright().start()
        try:
            self._browser, _ = await connect_boss_chrome(self._playwright)
        except BaseException:
            await self._playwright.stop()
            raise
        logger.info("Connected to the visible JobClaw Chrome session.")
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._playwright:
            await self._playwright.stop()
        logger.info("Disconnected from the JobClaw Chrome session.")

    # -- public API ---------------------------------------------------------

    async def apply(
        self,
        job: Job,
        profile: Profile,
        greeting: str | None = None,
    ) -> Application:  # noqa: C901
        """Send a greeting to the recruiter on Boss直聘.

        Returns an Application with appropriate status:
          - SUBMITTED  — greeting sent (or already chatting)
          - FAILED     — unrecoverable error (captcha, limit, etc.)
          - CAPTCHA_BLOCKED — captcha detected, manual intervention needed
        """
        t0 = time.monotonic()
        logger.info("Boss apply START: %s @ %s [%s]", job.title, job.company, job.url)

        # --- pre-flight checks ------------------------------------------------
        if self._history.is_applied(job.id):
            logger.info("Skipped (already applied): %s", job.id)
            return self._make_app(
                job,
                (
                    ApplicationStatus.PENDING_REVIEW
                    if self._history.status(job.id) == "pending_review"
                    else ApplicationStatus.SUBMITTED
                ),
                extra={
                    "reason": "pending_review"
                    if self._history.status(job.id) == "pending_review"
                    else "already_applied"
                },
            )

        if self._history.today_count() >= self._settings.boss_daily_limit:
            logger.warning("Daily limit reached (%d)", self._settings.boss_daily_limit)
            return self._make_app(
                job,
                ApplicationStatus.FAILED,
                extra={"reason": "daily_limit"},
            )

        if not self._browser:
            raise RuntimeError("BossApplier not initialised — use 'async with'.")

        # --- browser context --------------------------------------------------
        if not self._browser.contexts:
            raise RuntimeError("JobClaw Chrome has no active browser context; rerun login.")
        context = self._browser.contexts[0]
        # Use the live session in the connected Chrome profile. Re-injecting a
        # stale saved cookie can overwrite a fresh manual login.

        page = await context.new_page()

        try:
            return await self._do_apply(page, job, profile, t0, greeting)
        except Exception as exc:
            logger.exception("Unexpected error during Boss apply: %s", exc)
            return self._make_app(
                job,
                (
                    ApplicationStatus.PENDING_REVIEW
                    if self._history.status(job.id) == "pending_review"
                    else ApplicationStatus.FAILED
                ),
                extra={"reason": "unexpected_error", "error": type(exc).__name__},
            )
        finally:
            if not page.is_closed() and self._history.status(job.id) != "pending_review":
                await page.close()

    # -- internal flow ------------------------------------------------------

    async def _do_apply(  # noqa: C901
        self,
        page: Page,
        job: Job,
        profile: Profile,
        t0: float,
        personalized_greeting: str | None = None,
    ) -> Application:
        """Core apply flow inside a browser page."""

        # 1. Navigate to job detail page
        logger.info("Navigating to %s", job.url)
        await page.goto(str(job.url), wait_until="domcontentloaded", timeout=30_000)
        if page.url == "about:blank":
            return self._make_app(
                job,
                ApplicationStatus.FAILED,
                extra={"reason": "site_redirected_blank"},
            )
        await self._human_delay(0.5, 1.5)

        # 2. Captcha check
        if await detect_captcha(page):
            if self._notifier:
                await notify_captcha(self._notifier, str(job.url))
            return self._make_app(
                job,
                ApplicationStatus.CAPTCHA_BLOCKED,
                extra={"reason": "captcha"},
            )

        # 3. Check daily limit text on page
        body = await page.inner_text("body")
        for limit_text in _DAILY_LIMIT_TEXT:
            if limit_text in body:
                logger.warning("Daily limit detected on page: %s", limit_text)
                return self._make_app(
                    job,
                    ApplicationStatus.FAILED,
                    extra={"reason": "daily_limit"},
                )

        # 4. Check if already chatting (继续沟通)
        continue_btn = await self._find_element(page, _BTN_CONTINUE_CHAT)
        if continue_btn:
            logger.info("Already in conversation for %s", job.id)
            self._history.mark_applied(job.id, "submitted")
            return self._make_app(
                job,
                ApplicationStatus.SUBMITTED,
                extra={"reason": "already_applied"},
            )

        # 5. Find and click 立即沟通
        start_btn = await self._find_element(page, _BTN_START_CHAT)
        if not start_btn:
            logger.error("Cannot find '立即沟通' button for %s", job.url)
            return self._make_app(
                job,
                ApplicationStatus.FAILED,
                extra={"reason": "button_not_found"},
            )

        greeting = self._build_greeting(job, profile, personalized_greeting)
        if not greeting or len(greeting) > MAX_GREETING_LENGTH:
            return self._make_app(
                job, ApplicationStatus.FAILED, extra={"reason": "invalid_greeting"}
            )

        # The detail must identify this exact job before the first side effect.
        if job.title not in body or job.company not in body:
            return self._make_app(
                job, ApplicationStatus.FAILED, extra={"reason": "recipient_not_verified"}
            )

        # BOSS may send its own default greeting when starting a conversation.
        # Reserve before clicking: any uncertain outcome requires human review.
        self._history.mark_applied(job.id, "pending_review")
        before = list(page.context.pages)
        await start_btn.click()
        await self._human_delay(1.5, 3.0)
        opened = [p for p in page.context.pages if p not in before and not p.is_closed()]
        chat_page = opened[-1] if len(opened) == 1 else page
        if await detect_captcha(chat_page):
            return self._make_app(
                job, ApplicationStatus.PENDING_REVIEW, extra={"reason": "captcha_after_start"}
            )

        chat_input = await self._find_element(chat_page, _CHAT_INPUT)
        send_btn = await self._find_element(chat_page, _BTN_SEND)
        chat_body = await chat_page.inner_text("body")
        # Do not send into an unrelated conversation in a reused chat tab.
        if (
            not chat_input
            or not send_btn
            or job.company not in chat_body
            or job.title not in chat_body
        ):
            return self._make_app(
                job,
                ApplicationStatus.PENDING_REVIEW,
                extra={"reason": "chat_or_recipient_not_verified"},
            )
        await chat_input.fill(greeting)
        await send_btn.click()
        try:
            await chat_page.wait_for_function(
                """greeting => {
                const selectors = '.message-item.is-self .text, .message-item.mine .text, '
                    + '.message-item.sent .text, .message-item .message-content.is-self, '
                    + '.chat-message.is-self .text';
                return [...document.querySelectorAll(selectors)].some(e =>
                    e.textContent.trim() === greeting &&
                    !e.closest('.message-item, .chat-message')?.querySelector('.send-fail, .message-error, .sending'));
            }""",
                arg=greeting,
                timeout=10000,
            )
        except Exception:
            return self._make_app(
                job, ApplicationStatus.PENDING_REVIEW, extra={"reason": "delivery_not_verified"}
            )
        self._history.mark_applied(job.id, "submitted")
        await asyncio.sleep(
            random.uniform(self._settings.boss_apply_delay_min, self._settings.boss_apply_delay_max)
        )
        return self._make_app(
            job,
            ApplicationStatus.SUBMITTED,
            extra={"greeting_sent": greeting, "response_time": round(time.monotonic() - t0, 2)},
        )

    # -- helpers ------------------------------------------------------------

    def _build_greeting(
        self,
        job: Job,
        profile: Profile,
        personalized_greeting: str | None = None,
    ) -> str | None:
        """Send the approved text unchanged; templates only apply without supplied text."""
        if personalized_greeting is not None:
            return personalized_greeting
        template = self._settings.boss_greeting
        if not template:
            return personalized_greeting or None

        # Support $-style substitution: $company, $title, $name
        try:
            return Template(template).safe_substitute(
                company=job.company,
                title=job.title,
                name=profile.name,
            )
        except Exception as e:
            logger.warning("Greeting template error: %s — using raw template", e)
            return template

    @staticmethod
    async def _find_element(page: Page, selectors: list[str]):
        """Try multiple selectors and return the first visible match."""
        for sel in selectors:
            try:
                el = await page.query_selector(sel)
                if el:
                    visible = await el.is_visible()
                    if visible:
                        return el
            except Exception:
                continue
        return None

    @staticmethod
    async def _human_delay(lo: float = 0.5, hi: float = 1.5) -> None:
        """Sleep for a random duration to mimic human interaction."""
        await asyncio.sleep(random.uniform(lo, hi))

    @staticmethod
    def _make_app(
        job: Job,
        status: ApplicationStatus,
        *,
        extra: dict | None = None,
    ) -> Application:
        """Create an Application result."""
        return Application(
            job_id=job.id,
            source=JobSource.BOSS,
            status=status,
            message=f"{job.title} @ {job.company}",
            applied_at=datetime.now(timezone.utc)
            if status == ApplicationStatus.SUBMITTED
            else None,
            extra=extra or {},
        )
