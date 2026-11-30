from pathlib import Path
import pytest
from playwright.async_api import async_playwright


@pytest.mark.asyncio
@pytest.mark.parametrize('extra,blocked',[
    ('<div class="job-sec-text">负责安全检测与图形验证工具开发</div>',False),
    ('<div class="geetest_panel" style="visibility:hidden;width:300px;height:200px">请完成安全验证</div>',False),
    ('<div style="opacity:0"><div id="captcha" style="width:300px;height:200px">滑动验证</div></div>',False),
    ('<div id="captcha" style="display:none">滑动验证</div>',False),
    ('<div id="captcha" style="width:300px;height:200px">滑动验证</div>',True),
    ('<p>请完成安全验证</p>',True),
    ('<h2>访问过于频繁，请稍后再试</h2>',True),
])
async def test_only_visible_verification_blocks(extra,blocked):
    source=(Path(__file__).resolve().parents[1]/'chrome-extension/page.js').read_text(encoding='utf-8').replace('export ','')
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        try:
            page=await browser.new_page()
            await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body='<h1>Python实习生</h1>'+extra))
            await page.goto('https://www.zhipin.com/job_detail/abc.html')
            await page.add_script_tag(content=source)
            assert bool((await page.evaluate('readPage("detail")')).get('verification_required'))==blocked
        finally:await browser.close()
