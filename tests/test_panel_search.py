import json
import threading
from pathlib import Path

import pytest
from playwright.async_api import async_playwright, expect
from jobclaw.extension_bridge import Bridge, create_server, normalize_job
from jobclaw.models import Match
from tests.test_extension_bridge import row
from tests.test_workflow import profile_fixture
from tests.test_resume_live_layout import MARKUP


@pytest.mark.asyncio
async def test_search_locate_hidden_and_collapse(tmp_path):
    bridge=Bridge(tmp_path,profile_fixture())
    for suffix,company,archived in [('abc','测试公司',True),('other','另一公司',False)]:
        raw=row();raw.update(company=company,url=f'https://www.zhipin.com/job_detail/{suffix}.html')
        job=normalize_job(raw);job.metadata.update(eligibility='eligible',archived=archived)
        bridge.report.jobs[job.id]=job
        bridge.report.matches[job.id]=Match(job_id=job.id,score=.9,greeting='您好，期待沟通。')
    bridge.history.mark_applied('boss:abc','submitted')
    server=create_server(bridge,0);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    pair=tmp_path/'pair.json';pair.write_text(json.dumps(dict(endpoint=f'http://127.0.0.1:{server.server_port}',token=bridge.token)))
    extension=Path(__file__).resolve().parents[1]/'chrome-extension'
    try:
        async with async_playwright() as pw:
            context=await pw.chromium.launch_persistent_context(str(tmp_path/'browser'),headless=True,channel='chromium',args=[f'--disable-extensions-except={extension}',f'--load-extension={extension}'])
            try:
                await context.route('https://www.zhipin.com/**',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=MARKUP))
                worker=context.service_workers[0] if context.service_workers else await context.wait_for_event('serviceworker')
                panel=await context.new_page();await panel.goto(f'chrome-extension://{worker.url.split("/")[2]}/panel.html')
                await panel.locator('#pair-file').set_input_files(str(pair))
                await expect(panel.locator('#connection')).to_contain_text('已连接')
                await expect(panel.locator('.keyword-group')).to_have_count(5)
                await expect(panel.locator('#keyword-presets')).not_to_be_visible()
                await panel.locator('#keyword-library > summary').click()
                await panel.get_by_role('button', name='主投＋拓展10项', exact=True).click()
                await panel.locator('.keyword-choices input[value="数据挖掘 实习"]').click()
                await expect(panel.locator('#settings-status')).to_contain_text('一次最多')
                await expect(panel.locator('.keyword-choices input[value="数据挖掘 实习"]')).not_to_be_checked()
                await panel.get_by_role('button', name='只选主投5项', exact=True).click()
                await panel.locator('#queries').fill('数据产品 实习\n自定义技术 实习\nPython后端 实习\nPython后端 实习')
                await panel.locator('#save-settings').click()
                await expect(panel.locator('#settings-status')).to_contain_text('已保存')
                assert bridge.search_settings()['queries'] == ['Python后端 实习','数据产品 实习','自定义技术 实习']
                assert bridge.search_settings()['cities'] == ['101010100']
                await panel.reload()
                await expect(panel.locator('.keyword-choices input[value="数据产品 实习"]')).to_be_checked()
                await panel.locator('#job-search').fill('测试公司 Python')
                await expect(panel.locator('#results article')).to_have_count(1)
                await expect(panel.locator('.job-select')).to_be_disabled()
                await panel.locator('#job-search').fill('不存在公司')
                await expect(panel.locator('#results article')).to_have_count(0)
                await panel.locator('#locate-chat').click()
                await expect(panel.locator('#locate-status')).to_contain_text('未找到BOSS消息页')
                inbox=await context.new_page();await inbox.goto('https://www.zhipin.com/web/geek/chat')
                await panel.locator('#locate-chat').click()
                await expect(panel.locator('#locate-status')).to_contain_text('已定位')
                await expect(panel.locator('.job-located')).to_have_count(1)
                assert await panel.locator('.job-details').evaluate('e=>e.open')
                await expect(panel.locator('.job-select')).not_to_be_checked()
                await expect(panel.locator('.job-select')).to_be_disabled()
                await panel.locator('#refresh').click()
                await expect(panel.locator('.job-located')).to_have_count(1)
                await panel.locator('#toggle-results').click()
                assert not await panel.locator('#results-details').evaluate('e=>e.open')
                await expect(panel.locator('#toggle-results')).to_have_text('展开岗位列表')
                await panel.locator('#toggle-results').click()
                second=await context.new_page();await second.goto('https://www.zhipin.com/web/geek/chat')
                await panel.locator('#locate-chat').click()
                await expect(panel.locator('#chat-choices button')).to_have_count(2)
                await panel.locator('#chat-choices button').first.click()
                await expect(panel.locator('#locate-status')).to_contain_text('已定位')
                assert await inbox.evaluate('window.events')==[]
                assert await second.evaluate('window.events')==[]
                assert not bridge.report.applications
                assert bridge.report.jobs['boss:abc'].metadata['archived']
            finally:await context.close()
    finally:server.shutdown();server.server_close();thread.join();bridge.close()
