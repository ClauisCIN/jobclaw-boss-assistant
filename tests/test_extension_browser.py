"""Full extension in an isolated test Chromium, with local pages and mocked LLM."""
import json
import base64
import hashlib
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright
from jobclaw.extension_bridge import Bridge, create_server
from jobclaw.models import Match
from tests.test_workflow import profile_fixture


@pytest.mark.asyncio
@pytest.mark.parametrize('delivery_mode', ['captcha_resume', 'captcha_stop', 'manual', 'manual_image_failure', 'automatic', 'automatic_delayed', 'image_failure', 'wrong_recipient'])
async def test_extension_collect_score_and_preview(tmp_path, delivery_mode):
    extension=Path(__file__).resolve().parents[1]/'chrome-extension'
    matcher=SimpleNamespace(match=AsyncMock(return_value=Match(job_id='boss:abc',score=.87,
        reasoning=['Python技能匹配'],matched_skills=['Python'],greeting='您好，对贵司Python实习岗位感兴趣。')))
    bridge=Bridge(tmp_path,profile_fixture(),matcher_factory=lambda:matcher)
    png='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a3XcAAAAASUVORK5CYII='
    bridge.resume_image=lambda:dict(name='resume.png',mime='image/png',data_url='data:image/png;base64,'+png,
                                   sha256=hashlib.sha256(base64.b64decode(png)).hexdigest())
    server=create_server(bridge,0)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    pair=tmp_path/'pairing.json'
    pair.write_text(json.dumps({'endpoint':f'http://127.0.0.1:{server.server_port}','token':bridge.token}),encoding='utf-8')
    errors=[]
    try:
        async with async_playwright() as pw:
            context=await pw.chromium.launch_persistent_context(str(tmp_path/'browser'),headless=True,channel='chromium',
                args=[f'--disable-extensions-except={extension}',f'--load-extension={extension}'])
            try:
                async def route(request):
                    if '/job_detail/' in request.request.url:
                        body='''<h1>Python实习生</h1><div class="company-name">测试公司</div>
                        <div class="job-location">北京·海淀</div><div class="salary">300-400元/天</div>
                        <div class="job-sec-text">使用Python和SQL开发工具。实习岗位。</div>
                        <a href="#" onclick="document.querySelector('#chat').hidden=false">立即沟通</a>
                        <div id="chat" hidden><div class="chat-header">测试公司 Python实习生</div><textarea id="chat-input"></textarea>
                        <input type="file" accept="image/*">
                        <script>document.querySelector('input[type=file]').addEventListener('change',function(){window.sendOrder=['image'];let n=document.createElement('div');n.className='message-item is-self';let img=document.createElement('img');img.src=URL.createObjectURL(this.files[0]);n.append(img);document.body.append(n);});</script>
                        <button onclick="(window.sendOrder ||= []).push('text');let n=document.createElement('div');n.className='message-item is-self';let t=document.createElement('span');t.className='text';t.textContent=document.querySelector('#chat-input').value;n.append(t);document.body.append(n)">发送</button></div>'''
                        if delivery_mode in ('image_failure','manual_image_failure'):
                            body=body.replace('image/*','application/pdf')
                        if delivery_mode=='wrong_recipient':
                            body=body.replace('class="chat-header">测试公司 Python实习生','class="chat-header">另一家公司 Python实习生')
                        if delivery_mode=='automatic_delayed':
                            body=body.replace("document.querySelector('#chat').hidden=false", "document.querySelector('#chat').hidden=false;let header=document.querySelector('.chat-header');header.textContent='';setTimeout(()=>header.textContent='测试公司 Python实习生',7000)")
                    else:
                        body='''<a onclick="this.remove()">登录/注册</a><li class="job-card-box"><a href="/job_detail/abc.html" class="job-name">Python实习生</a>
                        <span class="boss-name">测试公司</span><span class="company-location">北京·海淀</span>
                        <span class="job-salary">300-400元/天</span><ul class="tag-list"><li>实习</li></ul></li>'''
                    if delivery_mode.startswith('captcha_') and '/job_detail/' not in request.request.url:
                        body=body.replace('登录/注册','已登录')+'<div id="captcha" style="width:300px;height:200px">请完成安全验证</div>'
                    await request.fulfill(content_type='text/html; charset=utf-8',body=body)
                await context.route('https://www.zhipin.com/**',route)
                worker=context.service_workers[0] if context.service_workers else await context.wait_for_event('serviceworker')
                extension_id=worker.url.split('/')[2]
                panel=await context.new_page()
                panel.on('pageerror',lambda error:errors.append(str(error)))
                await panel.goto(f'chrome-extension://{extension_id}/panel.html')
                await panel.locator('#pair-file').set_input_files(str(pair))
                await panel.get_by_text('已连接本地服务',exact=True).wait_for()
                await panel.locator('#queries').fill('Python 实习')
                await panel.locator('#limit').fill('1')
                await panel.locator('#search').click()
                await panel.locator('#resume').wait_for(state='visible')
                assert not bridge.snapshot()['items']
                search_page = next(p for p in context.pages if '/web/geek/jobs' in p.url)
                if delivery_mode.startswith('captcha_'):
                    await panel.locator('#open-paused').click()
                    if delivery_mode=='captcha_stop':
                        await panel.locator('#stop').click()
                        await panel.locator('#progress').filter(has_text='已停止').wait_for()
                        assert not bridge.report.jobs
                        assert not search_page.is_closed()
                        return
                    await panel.locator('#resume').click()
                    await panel.locator('#resume').wait_for(state='visible')
                    assert not bridge.report.jobs
                    await search_page.evaluate("document.querySelector('#captcha').style.visibility='hidden'")
                else:
                    await search_page.get_by_text('登录/注册',exact=True).click()
                await panel.locator('#resume').click()
                try:
                    await panel.get_by_text('采集完成，共读取',exact=False).wait_for(timeout=20000)
                except Exception:
                    print('PANEL_STATUS:', await panel.locator('#progress').inner_text())
                    print('ERRORS:', errors)
                    print('PAGES:', [p.url for p in context.pages])
                    raise
                await panel.locator('#results-details > summary').click()
                await panel.get_by_text('匹配分数 87%',exact=True).wait_for(timeout=10000)
                await panel.locator('.job-details > summary').click()
                assert await panel.get_by_text('您好，对贵司Python实习岗位感兴趣。',exact=True).count()==1
                assert not bridge.history.is_applied('boss:abc')
                assert len(bridge.snapshot()['items'])==1
                if delivery_mode=='captcha_resume':
                    assert not bridge.report.applications
                    return
                preview = Path(__file__).resolve().parents[1] / 'work' / 'extension-preview.png'
                preview.parent.mkdir(exist_ok=True)
                await panel.screenshot(path=str(preview), full_page=True)
                if delivery_mode.startswith('manual'):
                    panel.once('dialog', lambda dialog: dialog.dismiss())
                    await panel.get_by_text('投递此岗位：先图片后招呼语',exact=True).click()
                    assert not bridge.history.is_applied('boss:abc')
                    panel.once('dialog', lambda dialog: dialog.accept())
                    await panel.get_by_text('投递此岗位：先图片后招呼语',exact=True).click()
                    if delivery_mode=='manual':
                        await panel.locator('#progress').filter(has_text='已验证发送的消息。').wait_for(timeout=20000)
                        assert bridge.history.status('boss:abc') == 'submitted'
                        detail=next(p for p in context.pages if '/job_detail/' in p.url)
                        assert await detail.evaluate('window.sendOrder')==['image','text']
                        assert bridge.report.applications[-1].extra['resume_verified']
                    else:
                        await panel.locator('#progress').filter(has_text='投递已暂停').wait_for(timeout=30000)
                        assert bridge.history.status('boss:abc') == 'pending_review'
                        for page in context.pages:
                            if 'www.zhipin.com' in page.url:
                                assert await page.locator('.message-item.is-self').count()==0
                else:
                    panel.on('dialog', lambda dialog: (_ for _ in ()).throw(AssertionError('Auto mode must not ask per job')))
                    await panel.locator('.job-select').check()
                    await panel.locator('#auto-send').click()
                    expected='本批投递结束' if delivery_mode.startswith('automatic') else '自动投递已暂停'
                    try:
                        await panel.locator('#progress').filter(has_text=expected).wait_for(timeout=25000)
                    except Exception:
                        print('DELIVERY_STATUS:', await panel.locator('#progress').inner_text())
                        print('ERRORS:',errors)
                        for candidate in context.pages:
                            if '/job_detail/' in candidate.url:
                                print('IMAGES:',await candidate.evaluate('''async()=>Promise.all([...document.querySelectorAll('.message-item img')].map(async img=>({complete:img.complete,width:img.naturalWidth,visible:!!img.getClientRects().length,hash:[...new Uint8Array(await crypto.subtle.digest('SHA-256',await (await fetch(img.src)).arrayBuffer()))].map(n=>n.toString(16).padStart(2,'0')).join('')})))'''))
                        raise
                    detail=next(p for p in context.pages if '/job_detail/' in p.url)
                    if delivery_mode.startswith('automatic'):
                        assert bridge.history.status('boss:abc')=='submitted'
                        assert await detail.evaluate('window.sendOrder')==['image','text']
                    else:
                        assert bridge.history.status('boss:abc')=='pending_review'
                        assert await detail.locator('.message-item.is-self .text').count()==0
                        assert await detail.locator('.message-item.is-self img').count()==0
                        assert '测试公司' in await panel.locator('#progress').inner_text()
                await panel.route('**/results', lambda route: route.abort())
                await panel.locator('#refresh').click()
                await panel.locator('#connection').filter(has_text='无法连接本地评分服务').wait_for()
                await panel.unroute('**/results')
                await panel.locator('#refresh').click()
                await panel.locator('#connection').filter(has_text='已连接本地服务').wait_for()
                if delivery_mode=='manual':
                    await panel.locator('#diagnose-chat').click()
                    await panel.locator('#diagnose-status').filter(has_text='检查失败').wait_for()
                    chat=await context.new_page()
                    await chat.goto('https://www.zhipin.com/web/geek/chat')
                    await panel.locator('#diagnose-chat').click()
                    await panel.locator('#diagnose-status').filter(has_text='检查成功').wait_for()
                    assert (tmp_path/'work/chat-diagnostics.json').exists()
                    await panel.locator('#city-checkboxes input[value="101020100"]').check()
                    await panel.locator('#salary-floor').fill('250')
                    await panel.locator('#score-floor').fill('80')
                    await panel.locator('#save-settings').click()
                    await panel.locator('#settings-status').filter(has_text='已保存').wait_for()
                    assert bridge.search_settings()['minimum_daily_salary']==250
                    assert bridge.search_settings()['cities']==['101010100','101020100']
                    await panel.reload()
                    await panel.locator('#connection').filter(has_text='已连接本地服务').wait_for()
                    await panel.wait_for_function("document.querySelector('#salary-floor').value==='250'")
                    assert await panel.locator('#city-checkboxes input[value="101020100"]').is_checked()
                    assert not await panel.locator('#results-details').evaluate('(e)=>e.open')
                    await panel.screenshot(path=str(extension.parent/'work/settings-preview.png'),full_page=True)
                assert not errors,errors
            finally:await context.close()
    finally:
        server.shutdown();server.server_close();thread.join();bridge.close()
