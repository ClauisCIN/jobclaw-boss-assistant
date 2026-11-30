from pathlib import Path
import pytest
from playwright.async_api import async_playwright
from tests.test_extension_bridge import bridge, row, finish_scoring


def test_closed_cannot_be_sent_even_if_unhidden(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    bridge.job_status(dict(job_id='boss:abc',status='closed'))
    assert bridge.report.jobs['boss:abc'].metadata['archived']
    bridge.job_status(dict(job_id='boss:abc',status='unknown'))
    bridge.archive_jobs(dict(job_ids=['boss:abc'],archived=False))
    with pytest.raises(ValueError):
        bridge.reserve(dict(job_id='boss:abc',greeting=bridge.report.matches['boss:abc'].greeting))


@pytest.mark.asyncio
@pytest.mark.parametrize('body,state',[
    ('<h1>Python实习生</h1><p>测试公司</p><button>立即沟通</button>','open'),
    ('<div>该职位已关闭</div>','closed'),
    ('<p>职位已下线</p>','closed'),
    ('<div class="recommend-job"><span>职位已关闭</span></div>','unknown'),
    ('<div>登录/注册</div><p>职位已关闭</p>','unknown'),
    ('<div>加载中</div>','unknown'),
])
async def test_status_evidence(body,state):
    source=(Path(__file__).resolve().parents[1]/'chrome-extension/page.js').read_text(encoding='utf-8').replace('export ','')
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        try:
            page=await browser.new_page()
            await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=body))
            await page.goto('https://www.zhipin.com/job_detail/abc.html')
            await page.add_script_tag(content=source)
            result=await page.evaluate('job=>readJobStatus(job)',row())
            assert result['status']==state
        finally:await browser.close()
