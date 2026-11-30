"""Regression fixtures from the signed-out page and ambiguous company containers."""
from pathlib import Path
import pytest
from playwright.async_api import async_playwright

SOURCE=(Path(__file__).resolve().parents[1]/'chrome-extension'/'page.js').read_text(encoding='utf-8').replace('export ', '')

@pytest.mark.asyncio
@pytest.mark.parametrize('markup,mode', [
    ('<a>登录/注册</a><li class="job-card-box">岗位</li>', 'list'),
    ('<button>登录</button><div class="job-sec-text">工作说明</div>', 'detail'),
    ('<div class="job-sec-text">任职条件……登录查看完整内容</div>', 'detail'),
])
async def test_signed_out_pages_pause(markup,mode):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='chrome',headless=True)
        page=await browser.new_page()
        await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=markup))
        await page.goto('https://www.zhipin.com/web/geek/jobs?query=Agent&city=101010100')
        await page.add_script_tag(content=SOURCE)
        data=await page.evaluate('(mode)=>readPage(mode)',mode)
        assert data['login_required'] and 'blocked' in data
        assert 'jobs' not in data and 'description' not in data
        await browser.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('company_html,expected', [
    ('<div class="sider-company"><a href="/gongsi/abc.html">真实公司</a></div>', '真实公司'),
    ('', ''),
])
async def test_company_never_comes_from_job_title(company_html,expected):
    markup='''<h1>Python实习生</h1><div class="company-info"><span class="name">Python实习生</span></div>
    <div class="job-sec-text">完整职位描述</div><span class="salary">**-**元</span>
    <a style="display:none">登录/注册</a>'''+company_html
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='chrome',headless=True)
        page=await browser.new_page()
        await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=markup))
        await page.goto('https://www.zhipin.com/job_detail/abc.html')
        await page.add_script_tag(content=SOURCE)
        data=await page.evaluate("readPage('detail')")
        assert data['company']==expected
        assert data['salary_hidden'] and data['salary']==''
        assert data['description']=='完整职位描述'
        await browser.close()
