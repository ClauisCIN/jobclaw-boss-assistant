"""Local diagnostics without credentials or URL query strings."""

import logging
import re
from urllib.parse import urlsplit
from logging.handlers import RotatingFileHandler
from pathlib import Path


class RedactingFormatter(logging.Formatter):
    secrets = ()

    def format(self, record):
        text = super().format(record)
        for secret in self.secrets:
            if secret:
                text = text.replace(secret, "[redacted]")
        text = re.sub(r"(https?://[^\s?]+)\?[^\s]*", r"\1?[redacted]", text)
        text = re.sub(
            r"(?i)(bearer\s+|(?:api[_-]?key|cookie|authorization|token)[\s=:]+)[^\s,;]+",
            r"\1[redacted]",
            text,
        )
        return re.sub(r"\bsk-[\w-]+", "[redacted]", text)


def configure_logging(level="INFO"):
    folder = Path(__file__).resolve().parents[1] / "work" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        folder / "jobclaw.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    from jobclaw.config import get_settings

    settings = get_settings()
    formatter = RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    formatter.secrets = (
        settings.deepseek_api_key,
        settings.openai_api_key,
        settings.anthropic_api_key,
        settings.boss_cookie,
    )
    handler.setFormatter(formatter)
    root = logging.getLogger("jobclaw")
    if not root.handlers:
        root.addHandler(handler)
    root.setLevel(level.upper())
    return folder / "jobclaw.log"


def watch_page(page):
    log = logging.getLogger(__name__)
    page.on(
        "framenavigated",
        lambda frame: (
            log.info("PAGE_NAVIGATION %s", urlsplit(frame.url).path)
            if frame == page.main_frame
            else None
        ),
    )
    page.on("close", lambda *_: log.warning("PAGE_CLOSED"))
    page.on("crash", lambda *_: log.error("PAGE_CRASHED"))
    page.on("pageerror", lambda error: log.debug("PAGE_ERROR type=%s", type(error).__name__))
