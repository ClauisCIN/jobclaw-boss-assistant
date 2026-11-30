"""Real Chromium checks against local HTML only; never contact BOSS or send messages."""

from unittest.mock import patch, AsyncMock
import pytest
from playwright.async_api import async_playwright

from jobclaw.scraper.boss import BossScraper
from jobclaw.config import Settings
from jobclaw.applier.boss import BossApplier
from jobclaw.applier.history import ApplyHistory
from jobclaw.models import ApplicationStatus
from tests.test_workflow import job_fixture, profile_fixture


@pytest.mark.asyncio
async def test_local_dom_extraction():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page()
        await page.set_content("""<div class="job-card-wrapper">
        <a href="/job_detail/abc.html?lid=123"><span class="job-name">Python实习生</span></a>
        <div class="company-name"><a>测试公司</a></div><span class="job-area">北京·海淀</span>
        <span class="salary">300-400元/天</span><ul class="tag-list"><li>实习</li><li>Python</li></ul>
        <div class="job-card-desc">数据处理</div></div>""")
        scraper = BossScraper(Settings())
        scraper._page = page
        rows = await scraper._read_cards()
        assert rows[0]["title"] == "Python实习生"
        assert rows[0]["location"] == "北京·海淀"
        assert rows[0]["tags"] == ["实习", "Python"]
        await browser.close()


@pytest.mark.asyncio
async def test_local_confirmed_message_evidence(tmp_path):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page()
        # Every request is fulfilled locally: this test has no external side effects.
        await page.route(
            "**/*",
            lambda route: route.fulfill(
                content_type="text/html; charset=utf-8",
                body="""
            <body>TestCorp Python实习生
            <a class="btn-startchat" href="#" onclick="document.querySelector('#chat').hidden=false">立即沟通</a>
            <div id="chat" hidden><textarea id="chat-input"></textarea>
            <button class="btn-send" onclick="let n=document.createElement('div');n.className='message-item is-self';let t=document.createElement('span');t.className='text';t.textContent=document.querySelector('#chat-input').value;n.append(t);document.body.append(n)">发送</button></div></body>
        """,
            ),
        )
        applier = BossApplier(Settings(), history=ApplyHistory(tmp_path / "history.json"))
        with patch("jobclaw.applier.boss.asyncio.sleep", new=AsyncMock()):
            result = await applier._do_apply(
                page, job_fixture(), profile_fixture(), 0, "测试招呼语"
            )
        assert result.status == ApplicationStatus.SUBMITTED, result.extra
        assert await page.locator(".message-item.is-self .text").inner_text() == "测试招呼语"
        await browser.close()


@pytest.mark.asyncio
async def test_current_boss_layout():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page()
        await page.set_content('''<li class="job-card-box"><div class="job-info">
        <div class="job-title"><a class="job-name" href="/job_detail/real123.html">Agent实习生</a>
        <span class="job-salary">300-500元/天</span></div>
        <ul class="tag-list"><li>3天/周</li><li>本科</li></ul></div>
        <div class="job-card-footer"><a class="boss-info"><span class="boss-name">测试公司</span></a>
        <span class="company-location"> 大连·中山区 </span></div></li>''')
        scraper = BossScraper(Settings())
        scraper._page = page
        rows = await scraper._read_cards()
        assert rows[0]["company"] == "测试公司"
        assert rows[0]["location"] == "大连·中山区"
        assert rows[0]["salary"] == "300-500元/天"
        await browser.close()
