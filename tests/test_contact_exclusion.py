import json
import threading
from pathlib import Path

import pytest
from playwright.async_api import async_playwright, expect

from jobclaw.applier.history import ApplyHistory
from jobclaw.extension_bridge import create_server
from tests.test_extension_bridge import bridge, row, finish_scoring


def test_contact_discovery_persists_without_scoring_or_daily_quota(bridge):
    data = {**row(), 'contact_evidence': '继续沟通'}
    assert bridge.ingest({'jobs': [data]})['queued'] == 0
    assert bridge.history.status('boss:abc') == 'existing_contact'
    assert bridge.history.today_count() == 0
    assert bridge.report.jobs['boss:abc'].metadata['archived']
    assert not bridge.report.matches
    assert bridge.retry_failed({})['queued'] == 0
    assert bridge.ingest({'jobs': [row()]})['queued'] == 0
    reloaded = ApplyHistory(bridge.root / '.jobclaw/apply_history.json')
    assert reloaded.blocked_job_ids() == ['boss:abc']
    # A history record not present in today's report must also reach the extension.
    bridge.report.jobs.clear()
    assert bridge.snapshot()['excluded_job_ids'] == ['boss:abc']


@pytest.mark.parametrize('status', ['submitted', 'pending_review'])
def test_discovery_preserves_previous_send_state(bridge, status):
    bridge.ingest({'jobs': [row()]}); finish_scoring(bridge)
    bridge.history.mark_applied('boss:abc', status)
    before = (bridge.root / '.jobclaw/apply_history.json').read_text()
    bridge.ingest({'jobs': [{**row(), 'description': '', 'detail_complete': False, 'contact_evidence': '已沟通'}]})
    assert (bridge.root / '.jobclaw/apply_history.json').read_text() == before
    assert bridge.report.jobs['boss:abc'].description == row()['description']
    assert bool(bridge.report.jobs['boss:abc'].metadata.get('archived')) == (status == 'submitted')


def test_delivery_fallback_and_status_refresh_remember_contact(bridge):
    bridge.ingest({'jobs': [row()]}); finish_scoring(bridge)
    with pytest.raises(ValueError):
        bridge.contacted({'job_id': 'boss:abc', 'evidence': '可能已发送'})
    bridge.job_status({'job_id': 'boss:abc', 'status': 'open', 'contact_evidence': '继续沟通'})
    bridge.contacted({'job_id': 'boss:abc', 'evidence': '继续沟通'})
    bridge.archive_jobs({'job_ids': ['boss:abc'], 'archived': False})
    with pytest.raises(ValueError):
        bridge.reserve({'job_id': 'boss:abc', 'greeting': bridge.report.matches['boss:abc'].greeting})


@pytest.mark.asyncio
@pytest.mark.parametrize('extra,expected', [
    ('<button>继续沟通</button>', '继续沟通'),
    ('<span class="job-status">已投递</span>', '已投递'),
    ('<button style="display:none">继续沟通</button>', ''),
    ('<div class="recommend-job"><button>继续沟通</button></div>', ''),
    ('<div class="job-sec-text"><span>已沟通</span></div>', ''),
    ('<p>请与已投递的候选人继续沟通</p>', ''),
])
async def test_contact_requires_visible_scoped_evidence(extra, expected):
    source = (Path(__file__).resolve().parents[1] / 'chrome-extension/page.js').read_text(encoding='utf-8').replace('export ', '')
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.route('**/*', lambda route: route.fulfill(content_type='text/html; charset=utf-8', body='<h1>Python实习生</h1>'+extra))
            await page.goto('https://www.zhipin.com/job_detail/abc.html')
            await page.add_script_tag(content=source)
            assert (await page.evaluate('readPage("detail")'))['contact_evidence'] == expected
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_collection_skips_history_list_and_detail_contacts_and_fills_new_limit(bridge, tmp_path):
    extension = Path(__file__).resolve().parents[1] / 'chrome-extension'
    bridge.history.mark_applied('boss:old', 'submitted')
    server = create_server(bridge, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    pair = tmp_path / 'pair.json'
    pair.write_text(json.dumps({'endpoint': f'http://127.0.0.1:{server.server_port}', 'token': bridge.token}))
    opened = []
    errors = []
    try:
        async with async_playwright() as pw:
            context = await pw.chromium.launch_persistent_context(str(tmp_path/'browser'), headless=True, channel='chromium',
                args=[f'--disable-extensions-except={extension}', f'--load-extension={extension}'])
            try:
                async def route(request):
                    if '/job_detail/' in request.request.url:
                        key = request.request.url.split('/job_detail/')[1].split('.')[0]
                        opened.append(key)
                        body = '<h1>Python实习生</h1><div class="sider-company"><a href="/gongsi/test.html">测试公司</a></div><div class="job-location">北京</div><div class="salary">300-400元/天</div><div class="job-sec-text">Python开发实习岗位</div>'
                        body += '<button>继续沟通</button>' if key == 'detailold' else '<button>立即沟通</button>'
                    else:
                        body = ''.join(f'<li class="job-card-box"><a class="job-name" href="/job_detail/{key}.html?lid=new">Python实习生</a><span class="company-name">测试公司</span><span class="job-area">北京</span><span class="salary">300-400元/天</span>{"<button>继续沟通</button>" if key == "listold" else ""}</li>' for key in ['old', 'listold', 'detailold', 'abc'])
                    await request.fulfill(content_type='text/html; charset=utf-8', body=body)
                await context.route('https://www.zhipin.com/**', route)
                worker = context.service_workers[0] if context.service_workers else await context.wait_for_event('serviceworker')
                panel = await context.new_page()
                panel.on('pageerror', lambda error: errors.append(str(error)))
                await panel.goto(f'chrome-extension://{worker.url.split("/")[2]}/panel.html')
                await panel.locator('#pair-file').set_input_files(str(pair))
                await panel.get_by_text('已连接本地服务', exact=True).wait_for()
                await panel.locator('#queries').fill('Python 实习')
                await panel.locator('#limit').fill('1')
                await panel.locator('#search').click()
                await panel.locator('#progress').filter(has_text='采集完成，共读取 1 条').wait_for(timeout=30000)
                assert '排除 3 条' in await panel.locator('#progress').inner_text()
                assert opened == ['detailold', 'abc']
                assert bridge.history.status('boss:listold') == 'existing_contact'
                assert bridge.history.status('boss:detailold') == 'existing_contact'
                assert list(bridge.report.matches) == ['boss:abc']
                assert not bridge.report.applications
                await panel.locator('#results-details > summary').click()
                await panel.locator('.job-select:enabled').wait_for(timeout=10000)
                assert await panel.locator('.job-select:enabled').count() == 1
                await panel.locator('#result-filter').select_option('everything')
                await expect(panel.get_by_text('BOSS已有沟通 · 已自动排除', exact=True)).to_have_count(2)
                assert not errors
            finally:
                await context.close()
    finally:
        server.shutdown(); server.server_close(); thread.join()
