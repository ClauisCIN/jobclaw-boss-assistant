"""Selected-only sending and history badges in the actual extension, on local fixtures."""
import base64
import hashlib
import json
import threading
from pathlib import Path

import pytest
from playwright.async_api import async_playwright, expect
from jobclaw.extension_bridge import Bridge, create_server, normalize_job
from jobclaw.models import Match
from tests.test_extension_bridge import row
from tests.test_workflow import profile_fixture
from tests.test_resume_live_layout import MARKUP, PNG


@pytest.mark.asyncio
async def test_selection_never_sends_unselected_or_history_jobs(tmp_path):
    bridge=Bridge(tmp_path,profile_fixture())
    for name,score,status,city in [('a',.9,None,'北京'),('b',.85,None,'北京'),
        ('sent',.95,'submitted','北京'),('review',.96,'pending_review','北京'),
        ('low',.4,None,'北京'),('othercity',.9,None,'上海')]:
        raw=row();raw.update(url=f'https://www.zhipin.com/job_detail/{name}.html',location=city,search_city=city)
        job=normalize_job(raw);job.metadata.update(eligibility='eligible',eligibility_reason='符合条件')
        bridge.report.jobs[job.id]=job
        bridge.report.matches[job.id]=Match(job_id=job.id,score=score,greeting='您好，期待沟通。')
        if status:bridge.history.mark_applied(job.id,status)
    bridge.report.save()
    bridge.resume_image=lambda:dict(name='resume.png',mime='image/png',data_url='data:image/png;base64,'+PNG,
                                    sha256=hashlib.sha256(base64.b64decode(PNG)).hexdigest())
    server=create_server(bridge,0)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    pair=tmp_path/'pair.json';pair.write_text(json.dumps({'endpoint':f'http://127.0.0.1:{server.server_port}','token':bridge.token}),encoding='utf-8')
    extension=Path(__file__).resolve().parents[1]/'chrome-extension'
    try:
        async with async_playwright() as pw:
            context=await pw.chromium.launch_persistent_context(str(tmp_path/'browser'),headless=True,channel='chromium',
                args=[f'--disable-extensions-except={extension}',f'--load-extension={extension}'])
            try:
                requests=[]
                async def route(request):
                    requests.append(request.request.url)
                    await request.fulfill(content_type='text/html; charset=utf-8',body=MARKUP+'<a href="#">立即沟通</a>')
                await context.route('https://www.zhipin.com/**',route)
                worker=context.service_workers[0] if context.service_workers else await context.wait_for_event('serviceworker')
                panel=await context.new_page()
                await panel.goto(f'chrome-extension://{worker.url.split("/")[2]}/panel.html')
                await panel.locator('#pair-file').set_input_files(str(pair))
                await panel.locator('#results-details > summary').click()
                await panel.locator('.job-select').first.wait_for()
                def box(name):return panel.locator(f'article[data-job-id="boss:{name}"] .job-select')
                assert await panel.locator('#auto-send').is_disabled()
                for name in ('sent','review','low','othercity'):
                    assert await box(name).is_disabled()
                    assert not await box(name).is_checked()
                assert await panel.locator('article[data-job-id="boss:sent"] .delivery-badge').inner_text()=='✓ 已投递 · 不可重复投递'
                await box('a').check()
                await panel.locator('#refresh').click()
                assert await box('a').is_checked()
                assert not await box('b').is_checked()
                await panel.locator('#select-all').click()
                assert await box('a').is_checked() and await box('b').is_checked()
                assert await panel.locator('.job-select:checked').count()==2
                await panel.locator('#clear-selection').click()
                assert await panel.locator('.job-select:checked').count()==0
                assert await panel.locator('#auto-send').is_disabled()
                await panel.locator('#select-all').click()
                await box('b').uncheck()
                await panel.screenshot(path=str(extension.parent/'work/selected-delivery-preview.png'),full_page=True)
                await panel.locator('#auto-send').click()
                await panel.locator('#auto-progress').filter(has_text='本批投递结束').wait_for(timeout=25000)
                assert bridge.history.status('boss:a')=='submitted'
                assert bridge.history.status('boss:b') is None
                assert bridge.history.status('boss:review')=='pending_review'
                assert all('/job_detail/a.html' in url for url in requests)
                assert await box('a').is_disabled() and not await box('a').is_checked()
                assert await panel.locator('#auto-send').is_disabled()
                # A history change from another panel invalidates a previously selected row.
                await box('b').check()
                bridge.history.mark_applied('boss:b','pending_review')
                await panel.locator('#refresh').click()
                await expect(box('b')).to_be_disabled()
                assert not await box('b').is_checked()
                assert await panel.locator('#auto-send').is_disabled()
            finally:await context.close()
    finally:
        server.shutdown();server.server_close();thread.join();bridge.close()
