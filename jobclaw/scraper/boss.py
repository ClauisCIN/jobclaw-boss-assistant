"""Boss直聘 (zhipin.com) scraper using Playwright."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlencode, urljoin, urlparse, parse_qs
import re

from jobclaw.applier.captcha import detect_captcha

from playwright.async_api import BrowserContext, async_playwright

from jobclaw.auth.chrome_cdp import connect_boss_chrome
from jobclaw.models import Job, JobSource, SalaryRange
from jobclaw.scraper.base import BaseScraper

logger = logging.getLogger(__name__)

_CITY_CODES = {
    "\u5927\u8fde": "101070200",
    "苏州": "101190400",
    "南京": "101190100",
    "无锡": "101190200",
    "常州": "101191100",
    "宁波": "101210400",
    "合肥": "101220100",
    "Dalian": "101070200",
    "\u6c88\u9633": "101070100",
    "Shenyang": "101070100",
    "\u5317\u4eac": "101010100",
    "Beijing": "101010100",
    "\u5929\u6d25": "101030100",
    "Tianjin": "101030100",
    "\u9752\u5c9b": "101120200",
    "Qingdao": "101120200",
    "\u4e0a\u6d77": "101020100",
    "Shanghai": "101020100",
    "\u5e7f\u5dde": "101280100",
    "Guangzhou": "101280100",
    "\u6df1\u5733": "101280600",
    "Shenzhen": "101280600",
    "\u676d\u5dde": "101210100",
    "Hangzhou": "101210100",
    "\u6b66\u6c49": "101200100",
    "Wuhan": "101200100",
    "\u957f\u6c99": "101250100",
    "Changsha": "101250100",
}


async def _load_live_city_codes(context: BrowserContext) -> dict[str, str]:
    """Load current city identifiers from Boss' public city metadata endpoint."""
    try:
        response = await context.request.get(
            "https://www.zhipin.com/wapi/zpCommon/data/city.json",
            timeout=12000,
        )
        if not response.ok:
            return {}
        data = (await response.json()).get("zpData", {})
        found: dict[str, str] = {}

        def visit(value: object) -> None:
            if isinstance(value, dict):
                name, code = value.get("name"), value.get("code")
                if isinstance(name, str) and code is not None:
                    found[name.removesuffix("市")] = str(code)
                for child in value.values():
                    if isinstance(child, (dict, list)):
                        visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)

        visit(data.get("cityList", []))
        visit(data.get("hotCityList", []))
        return found
    except Exception as exc:
        logger.info("Could not load live Boss city list; using built-in city codes: %s", exc)
        return {}


CARDS = ".job-card-wrapper, .job-card-box"


def stable_boss_id(url: str) -> str:
    match = re.search(r"/job_detail/([^/?]+?)(?:\.html)?(?:\?|$)", url)
    if not match:
        raise ValueError("岗位缺少有效详情链接")
    return "boss:" + match.group(1)


def _parse_boss_salary(text: str) -> SalaryRange:
    cleaned = text.replace(" ", "").replace("—", "-").replace("–", "-")
    daily = re.search(r"(\d+(?:\.\d+)?)(?:[-~至](\d+(?:\.\d+)?))?元?[/／]?(?:天|日)", cleaned)
    if daily:
        low, high = float(daily[1]), float(daily[2] or daily[1])
        return SalaryRange(raw=text, unit="day", minimum=low, maximum=high)
    monthly = re.search(r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)K", cleaned, re.I)
    if monthly:
        low, high = float(monthly[1]) * 1000, float(monthly[2]) * 1000
        months = re.search(r"(\d+)薪", cleaned)
        count = int(months[1]) if months else 12
        return SalaryRange(
            raw=text,
            unit="month",
            minimum=low,
            maximum=high,
            min_annual=int(low * count),
            max_annual=int(high * count),
        )
    return SalaryRange(raw=text)


class BossScraper(BaseScraper):
    """Read visible BOSS listings, stopping for user intervention when necessary."""

    source = JobSource.BOSS

    def __init__(self, settings):
        self._settings = settings
        self._playwright = None
        self._browser = None
        self._page = None
        self.last_error = None
        self.on_job = None

    async def __aenter__(self):
        self._playwright = await async_playwright().start()
        try:
            self._browser, context = await connect_boss_chrome(self._playwright)
            self._page = next((p for p in context.pages if "zhipin.com" in p.url), None)
            if self._page is None:
                self._page = await context.new_page()
            return self
        except BaseException:
            await self._playwright.stop()
            raise

    async def __aexit__(self, *args):
        if self._playwright:
            # Chrome is an independent process. Detach, never close its context.
            await self._playwright.stop()

    def _check_connection(self):
        if not self._browser or not self._browser.is_connected():
            raise RuntimeError(
                "Chrome 连接已断开。已保留读取结果，请重新打开 JobClaw Chrome 后重试。"
            )
        if self._page.is_closed():
            raise RuntimeError("搜索页已关闭，请保留 JobClaw Chrome 窗口后重新运行。")

    async def _ready(self, page, query, city_code):
        self._check_connection()
        params = parse_qs(urlparse(page.url).query)
        correct = params.get("query") == [query] and params.get("city") == [city_code]
        if not correct or await detect_captcha(page):
            return False
        if await page.locator(CARDS).count():
            return True
        return await page.locator(".job-empty, .search-job-empty, .job-list-empty").count() > 0

    async def _wait_results(self, query, city, city_code, url):
        for attempt in range(3):
            self._check_connection()
            try:
                await self._page.locator(
                    CARDS + ", .job-empty, .search-job-empty, .job-list-empty"
                ).first.wait_for(timeout=15000)
                if await self._ready(self._page, query, city_code):
                    return
            except Exception:
                self._check_connection()
            print(
                f"请在浏览器完成登录/验证，并搜索 {city} 的 {query}；保持窗口打开。\n目标地址：{url}"
            )
            await asyncio.to_thread(
                input, "搜索结果出现后按回车重查；Ctrl+C 结束并保留已读取结果："
            )
        raise RuntimeError("搜索条件或页面状态仍不匹配，已停止，避免读取错误城市的结果。")

    async def _read_cards(self):
        return await self._page.locator(CARDS).evaluate_all(r"""cards => cards.map(c => {
            const text = s => c.querySelector(s)?.innerText?.trim() || '';
            const link = c.querySelector('a[href*="/job_detail/"]');
            return {title: text('.job-name, .job-title'), company: text('.company-name, .boss-name'),
                location: text('.job-area, .job-area-wrapper, .company-location'), salary: text('.salary, .job-salary'),
                href: link?.getAttribute('href') || '',
                tags: [...c.querySelectorAll('.tag-list li, .tag-list span, .job-tag-list li')].map(t=>t.innerText.trim()),
                summary: text('.job-card-desc'), text: c.innerText};
        })""")

    async def _detail(self, job):
        context = self._browser.contexts[0]
        detail = await context.new_page()
        try:
            await detail.goto(str(job.url), wait_until="domcontentloaded", timeout=30000)
            if await detect_captcha(detail) or "login" in detail.url or "web/user" in detail.url:
                print("岗位详情需要登录/验证，请在打开的详情页处理。")
                await asyncio.to_thread(input, "处理完成后按回车（Ctrl+C 退出）：")
            if await detect_captcha(detail):
                raise RuntimeError("详情仍需验证")
            content = detail.locator(".job-sec-text, .job-detail .text").first
            await content.wait_for(timeout=12000)
            job.description = (await content.inner_text()).strip()
            for selector, key in [
                (".job-primary .info-primary .name", "detail_header"),
                (".job-primary .info-primary", "detail_requirements"),
            ]:
                el = detail.locator(selector).first
                if await el.count():
                    job.metadata[key] = (await el.inner_text()).strip()
            job.metadata["detail_complete"] = bool(job.description)
        except Exception as exc:
            job.metadata["detail_complete"] = False
            job.metadata["detail_error"] = type(exc).__name__
            logger.exception("Detail read failed for %s", job.id)
        finally:
            if not detail.is_closed():
                await detail.close()

    async def scrape_jobs(self, query, location=None, limit=20):
        self.last_error = None
        jobs = []
        seen = set()
        try:
            self._check_connection()
            city = (location or "北京").removesuffix("市")
            live_codes = await _load_live_city_codes(self._browser.contexts[0])
            city_code = live_codes.get(city) or _CITY_CODES.get(city)
            if not city_code:
                raise ValueError(f"无法识别城市：{city}，请使用中文城市名")
            city = next(
                (
                    name
                    for name, code in _CITY_CODES.items()
                    if code == city_code and not name.isascii()
                ),
                city,
            )
            url = "https://www.zhipin.com/web/geek/jobs?" + urlencode(
                {"query": query, "city": city_code}
            )
            await self._page.bring_to_front()
            try:
                if not await self._ready(self._page, query, city_code):
                    await self._page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception:
                self._check_connection()
                logger.exception("Search navigation failed; waiting for manual recovery")
            await self._wait_results(query, city, city_code, url)
            for _ in range(50):
                self._check_connection()
                if not await self._ready(self._page, query, city_code):
                    await self._wait_results(query, city, city_code, url)
                rows = await self._read_cards()
                added = 0
                for row in rows:
                    try:
                        link = urljoin("https://www.zhipin.com", row["href"])
                        if urlparse(link).hostname not in {"www.zhipin.com", "zhipin.com"}:
                            continue
                        job_id = stable_boss_id(link)
                        if job_id in seen:
                            continue
                        seen.add(job_id)
                        if not row["title"] or not row["company"]:
                            logger.warning("Skipping incomplete card %s", job_id)
                            continue
                        job = Job(
                            id=job_id,
                            source=self.source,
                            title=row["title"],
                            company=row["company"],
                            location=row["location"],
                            url=link,
                            salary=_parse_boss_salary(row["salary"]),
                            tags=row["tags"],
                            description=row["summary"],
                            metadata={
                                "search_query": query,
                                "search_city": city,
                                "card_text": row["text"],
                                "detail_complete": False,
                            },
                        )
                        jobs.append(job)
                        if self.on_job:
                            self.on_job(job)
                        added += 1
                        await self._detail(job)
                        if self.on_job:
                            self.on_job(job)
                        if len(jobs) >= limit:
                            return jobs
                    except Exception:
                        logger.exception("Failed to parse job card")
                if not added:
                    break
                next_button = self._page.locator(
                    ".options-pages a.next, .pagination-next, .ui-icon-arrow-right"
                ).first
                if await next_button.count() and await next_button.is_visible():
                    if "disabled" in (await next_button.get_attribute("class") or ""):
                        break
                    await next_button.click()
                else:
                    await self._page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await self._page.wait_for_timeout(1500)
            return jobs
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.exception("Boss scrape interrupted; retaining %d jobs", len(jobs))
            return jobs
