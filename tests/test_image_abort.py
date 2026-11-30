import asyncio
import pytest
from playwright.async_api import async_playwright
from tests.test_resume_live_layout import MARKUP, SOURCE, RESUME


@pytest.mark.asyncio
async def test_emergency_interrupts_image_verification_fetch():
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        try:
            page=await browser.new_page()
            await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=MARKUP))
            await page.goto('https://www.zhipin.com/web/geek/chat')
            await page.add_script_tag(content=SOURCE)
            await page.evaluate('''() => {
                const original=window.fetch;
                window.fetch=(url,options)=>{
                    if(!String(url).startsWith('blob:'))return original(url,options);
                    window.verifying=true;
                    return new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new DOMException('Aborted','AbortError'))));
                };
            }''')
            job=dict(company='测试公司',title='Python实习生',url='https://www.zhipin.com/job_detail/abc.html')
            task=asyncio.create_task(page.evaluate('([j,r])=>sendResumeImage(j,r)',[job,RESUME]))
            await page.wait_for_function('window.verifying===true')
            await page.evaluate('globalThis.__jobclawCancelled=true;globalThis.__jobclawAbort.abort()')
            result=await asyncio.wait_for(task,2)
            assert result['status']=='pending_review'
            assert '紧急停止' in result['reason']
            assert await page.evaluate('window.events')==['image']
            assert (await page.evaluate('j=>sendGreeting(j,"您好")',job))['status']=='pending_review'
            assert await page.evaluate('window.events')==['image']
        finally:await browser.close()
