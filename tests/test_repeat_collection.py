"""Repeat collection must move past known jobs instead of spending its quota on them."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.async_api import async_playwright
from jobclaw.extension_bridge import Bridge, create_server, normalize_job
from jobclaw.models import Match
from tests.test_extension_bridge import row
from tests.test_workflow import profile_fixture


@pytest.mark.asyncio
@pytest.mark.parametrize('city_name,city_code', [('苏州','101190400'), ('香港','101320300')])
async def test_repeat_collection_pages_past_history_and_stops_on_unchanged_results(tmp_path, city_name, city_code):
    async def match(job,profile):
        return Match(job_id=job.id,score=.85,greeting='您好，期待沟通。')
    bridge=Bridge(tmp_path,profile_fixture(),matcher_factory=lambda:SimpleNamespace(match=match))
    job=normalize_job(row())
    job.metadata['eligibility']='eligible'
    bridge.report.jobs[job.id]=job
    bridge.report.matches[job.id]=Match(job_id=job.id,score=.85,greeting='您好，期待沟通。')
    partial = normalize_job({**row(), 'url':'https://www.zhipin.com/job_detail/partial.html',
                             'description':'', 'detail_complete':False})
    bridge.report.jobs[partial.id] = partial
    bridge.report.save()
    server=create_server(bridge,0)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    pair=tmp_path/'pair.json'
    pair.write_text(json.dumps({'endpoint':f'http://127.0.0.1:{server.server_port}','token':bridge.token}),encoding='utf-8')
    extension=Path(__file__).resolve().parents[1]/'chrome-extension'
    details=[]
    try:
        async with async_playwright() as pw:
            context=await pw.chromium.launch_persistent_context(str(tmp_path/'browser'),headless=True,channel='chromium',
                args=[f'--disable-extensions-except={extension}',f'--load-extension={extension}'])
            try:
                async def route(request):
                    if '/job_detail/' in request.request.url:
                        details.append(request.request.url)
                        body='''<h1>Python实习生</h1><div class="job-location">北京</div>
                            <div class="salary">300-400元/天</div><div class="job-sec-text">Python开发工具，实习岗位。</div>'''
                    else:
                        assert f'city={city_code}' in request.request.url
                        body='''<li class="job-card-box"><a class="job-name" href="/job_detail/abc.html">Python实习生</a>
                            <span class="boss-name">测试公司</span><span class="company-location">北京</span>
                            <span class="job-salary">300-400元/天</span><ul class="tag-list"><li>实习</li></ul></li>
                            <li id="partial" class="job-card-box"><a class="job-name" href="/job_detail/partial.html">Python实习生</a>
                            <span class="boss-name">测试公司</span></li>
                            <button class="pagination-next">下一页</button>
                            <script>document.querySelector('button').addEventListener('click',()=>{
                              document.querySelector('.job-name').href='/job_detail/new.html';
                              document.querySelector('#partial').remove();
                              document.querySelector('button').remove();
                            });</script>'''
                    await request.fulfill(content_type='text/html; charset=utf-8',body=body)
                await context.route('https://www.zhipin.com/**',route)
                worker=context.service_workers[0] if context.service_workers else await context.wait_for_event('serviceworker')
                panel=await context.new_page()
                errors=[];panel.on('pageerror',lambda error:errors.append(str(error)))
                await panel.goto(f'chrome-extension://{worker.url.split("/")[2]}/panel.html')
                await panel.locator('#pair-file').set_input_files(str(pair))
                await panel.locator('#connection').filter(has_text='已连接本地服务').wait_for()
                await panel.locator('#city-checkboxes input[value="101010100"]').uncheck()
                await panel.locator('#city-search').fill('不存在的城市')
                assert await panel.locator('#city-search-results button').count() == 0
                await panel.locator('#city-search').fill(city_name)
                await panel.get_by_role('button', name=f'添加 {city_name}', exact=True).click()
                assert await panel.get_by_role('button', name=f'{city_name}（已选择）', exact=True).is_disabled()
                await panel.locator('#save-settings').click()
                await panel.locator('#settings-status').filter(has_text='已保存').wait_for()
                await panel.reload()
                await panel.locator('#connection').filter(has_text='已连接本地服务').wait_for()
                assert await panel.locator(f'#city-checkboxes input[value="{city_code}"]').is_checked()
                assert await panel.locator(f'#city-checkboxes input[value="{city_code}"]').count() == 1
                await panel.locator('#queries').fill('Python 实习')
                await panel.locator('#limit').fill('1')
                await panel.locator('#search').click()
                await panel.locator('#progress').filter(has_text='采集完成，共读取 1 条').wait_for(timeout=25000)
                assert '跳过 1 条历史岗位' in await panel.locator('#progress').inner_text()
                assert len(details)==2 and '/partial.html' in details[0] and '/new.html' in details[1]
                assert '复查 1 条旧岗位' in await panel.locator('#progress').inner_text()
                assert bridge.report.jobs['boss:new'].metadata['search_city']==city_name
                assert set(bridge.report.jobs)=={'boss:abc','boss:new','boss:partial'}
                # The requested 100 rows are a maximum, not a promise of 100 available jobs.
                await panel.locator('#limit').fill('100')
                await panel.locator('#search').click()
                await panel.locator('#progress').filter(has_text='采集完成，共读取 0 条').wait_for(timeout=25000)
                message=await panel.locator('#progress').inner_text()
                assert '跳过 3 条历史岗位' in message
                assert '不代表平台没有更多岗位' in message
                assert bridge.search_settings()['limit']==100
                assert len(details)==2
                assert not bridge.history.is_applied('boss:new')
                assert not errors,errors
            finally:await context.close()
    finally:server.shutdown();server.server_close();thread.join();bridge.close()
