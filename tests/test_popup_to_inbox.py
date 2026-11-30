"""The first-contact popup changes to Continue before the full inbox opens."""
import base64
import hashlib
import json
import threading
from pathlib import Path

import pytest
from playwright.async_api import async_playwright
from jobclaw.extension_bridge import Bridge, create_server, normalize_job
from jobclaw.models import Match
from tests.test_extension_bridge import row
from tests.test_workflow import profile_fixture
from tests.test_resume_live_layout import MARKUP, PNG


@pytest.mark.asyncio
@pytest.mark.parametrize('inbox_mode', ['ready', 'wrong_job', 'blank', 'blank_wrong_job', 'ambiguous', 'inspect_only', 'inspect_no_chat', 'inspect_multiple', 'single_blank', 'single_focus', 'background_multiple', 'recover_empty', 'recover_existing', 'closed_refresh', 'closed_send', 'emergency_image', 'emergency_greeting'])
async def test_popup_transitions_to_inbox_without_reusing_old_conversation(tmp_path, inbox_mode):
    succeeds = inbox_mode in ('ready', 'blank', 'single_blank', 'single_focus', 'background_multiple', 'recover_empty')
    bridge=Bridge(tmp_path,profile_fixture())
    job=normalize_job(row());job.metadata['eligibility']='eligible'
    bridge.report.jobs[job.id]=job
    bridge.report.matches[job.id]=Match(job_id=job.id,score=.9,greeting='您好，期待沟通。')
    bridge.report.save()
    if inbox_mode.startswith(('inspect_', 'recover_')):bridge.history.mark_applied(job.id,'pending_review')
    bridge.resume_image=lambda:dict(name='resume.png',mime='image/png',data_url='data:image/png;base64,'+PNG,
        sha256=hashlib.sha256(base64.b64decode(PNG)).hexdigest())
    server=create_server(bridge,0)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    pair=tmp_path/'pair.json'
    pair.write_text(json.dumps({'endpoint':f'http://127.0.0.1:{server.server_port}','token':bridge.token}),encoding='utf-8')
    extension=Path(__file__).resolve().parents[1]/'chrome-extension'
    try:
        async with async_playwright() as pw:
            context=await pw.chromium.launch_persistent_context(str(tmp_path/'browser'),headless=True,channel='chromium',
                args=[f'--disable-extensions-except={extension}',f'--load-extension={extension}'])
            try:
                async def route(request):
                    if '/job_detail/' in request.request.url:
                        body='''<h1>Python实习生</h1><div>测试公司</div>
                        <a onclick="this.textContent='继续沟通';document.querySelector('#popup').hidden=false">立即沟通</a>
                        <div id="popup" hidden>王先生 测试公司<textarea></textarea><button disabled>发送</button></div>'''
                        if inbox_mode=='background_multiple':body=body.replace("this.textContent='继续沟通';","localStorage.setItem('new-contact','yes');this.textContent='继续沟通';")
                        if inbox_mode.startswith('closed_'):body='<div>该职位已关闭</div>'
                    else:
                        body=MARKUP.replace('Python实习生','另一岗位实习生') if 'wrong_job' in inbox_mode else MARKUP
                        if inbox_mode=='emergency_image':
                            body=body.replace("outgoing().append(img);","outgoing().append(img);img.closest('li').classList.add('sending');")
                        if inbox_mode=='emergency_greeting':
                            body=body.replace("classList.remove('disabled')","classList.add('disabled')")
                        if inbox_mode=='background_multiple':
                            body+="<script>if(!localStorage.getItem('new-contact'))document.querySelector('.chat-conversation').style.display='none';</script>"
                        if inbox_mode=='single_focus':
                            body=body.replace("window.events.push('image');", "if(document.activeElement!==document.querySelector('#chat-input'))return;window.events.push('image');")
                        if inbox_mode in ('blank','blank_wrong_job','ambiguous','inspect_only','single_blank','single_focus'):
                            body=body.replace('class="chat-conversation"','class="chat-conversation" style="display:none"')
                            contact='<div class="contact"><span>王先生</span><span>测试公司</span><div class="last-msg">您正在与Boss沟通</div></div>'
                            contacts=contact*2 if inbox_mode=='ambiguous' else contact
                            body+='''<div class="chat-user"><div class="chat-content"><div class="user-list">
                            <div class="contact"><span>测试公司分部</span><div class="last-msg"><span>测试公司</span></div></div>'''+contacts+'''</div></div></div>
                            <script>window.contactClicks=0;document.querySelectorAll('.contact').forEach(row=>row.querySelector('span:nth-child(2)')?.addEventListener('click',()=>{
                              window.contactClicks++;document.querySelector('.chat-conversation').style.display='block';
                            }));</script>'''
                    await request.fulfill(content_type='text/html; charset=utf-8',body=body)
                await context.route('https://www.zhipin.com/**',route)
                worker=context.service_workers[0] if context.service_workers else await context.wait_for_event('serviceworker')
                panel=await context.new_page()
                await panel.goto(f'chrome-extension://{worker.url.split("/")[2]}/panel.html')
                await panel.locator('#pair-file').set_input_files(str(pair))
                await panel.locator('#results-details > summary').click()
                if inbox_mode.startswith('emergency_'):
                    await panel.locator('.job-select').check()
                    await panel.locator('#auto-send').click()
                    stage='正在发送并核验简历图片' if inbox_mode=='emergency_image' else '正在发送招呼语'
                    await panel.locator('#auto-progress').filter(has_text=stage).wait_for(timeout=25000)
                    inbox=next(p for p in context.pages if '/web/geek/chat' in p.url)
                    await inbox.wait_for_function("window.events.includes('image')")
                    second=await context.new_page()
                    await second.goto(panel.url)
                    await second.locator('#emergency-stop').click()
                    await panel.locator('#emergency-status').filter(has_text='紧急停止已生效').wait_for()
                    await panel.locator('#stop-send[disabled]').wait_for(timeout=6000)
                    assert bridge.history.status(job.id)=='pending_review'
                    assert await inbox.evaluate('window.events')==['image']
                    assert not bridge.reservations
                    await second.reload()
                    await second.locator('#reset-emergency').wait_for()
                    assert not (await second.evaluate("chrome.runtime.sendMessage({type:'delivery-acquire'})"))['ok']
                    await second.locator('#reset-emergency').click()
                    await panel.locator('#emergency-status').filter(has_text='已解除停止').wait_for()
                    assert await inbox.evaluate('window.events')==['image']
                    return
                if inbox_mode.startswith('closed_'):
                    if inbox_mode=='closed_refresh':
                        await panel.locator('#check-status').click()
                        await panel.locator('#progress').filter(has_text='岗位状态检查完成').wait_for(timeout=20000)
                    else:
                        await panel.locator('.job-select').check()
                        await panel.locator('#auto-send').click()
                        await panel.locator('#auto-progress').filter(has_text='本批投递结束').wait_for(timeout=20000)
                    assert bridge.report.jobs[job.id].metadata['archived']
                    assert not bridge.report.applications
                    await panel.locator('#result-filter').select_option('archived')
                    await panel.get_by_text('岗位已关闭 · 已自动隐藏',exact=True).wait_for()
                    assert await panel.locator('.job-select').is_disabled()
                    return
                if inbox_mode in ('background_multiple','recover_empty','recover_existing'):
                    inboxes=[]
                    for _ in range(3):
                        inbox=await context.new_page()
                        await inbox.goto('https://www.zhipin.com/web/geek/chat')
                        inboxes.append(inbox)
                    # Hidden panel timeouts never run: orchestration must use the worker.
                    await panel.evaluate('window.setTimeout=()=>0')
                    if inbox_mode=='recover_existing':
                        for inbox in inboxes:
                            await inbox.evaluate("()=>{const n=document.createElement('span');n.className='text';n.textContent='已发送的招呼语';outgoing().append(n);}")
                    if inbox_mode.startswith('recover_'):
                        panel.once('dialog',lambda dialog:dialog.accept())
                        await panel.locator('.recover-delivery').click()
                        expected='已验证发送的消息' if succeeds else '已有己方消息或图片'
                        await panel.locator('#progress').filter(has_text=expected).wait_for(timeout=30000)
                        events=[await inbox.evaluate('window.events') for inbox in inboxes]
                        assert sum(e==['image','text'] for e in events)==int(succeeds)
                        assert len(context.pages)==5  # default page + panel + existing inboxes; no new contact
                        assert bridge.history.status(job.id)==('submitted' if succeeds else 'pending_review')
                        return
                if inbox_mode.startswith('inspect_'):
                    inboxes=[]
                    for _ in range({'inspect_only':1,'inspect_no_chat':0,'inspect_multiple':2}[inbox_mode]):
                        inbox=await context.new_page()
                        await inbox.goto('https://www.zhipin.com/web/geek/chat')
                        inboxes.append(inbox)
                    await panel.locator('.inspect-conversation').click()
                    expected={'inspect_only':'检查通过','inspect_no_chat':'未找到BOSS完整消息页','inspect_multiple':'检查通过'}[inbox_mode]
                    await panel.locator('.conversation-check-status').filter(has_text=expected).wait_for(timeout=15000)
                    await panel.locator('.inspect-conversation:not([disabled])').wait_for()
                    # The outcome remains next to the clicked button after a results refresh.
                    await panel.locator('#refresh').click()
                    await panel.locator('.conversation-check-status').filter(has_text=expected).wait_for()
                    for inbox in inboxes:assert await inbox.evaluate('window.events')==[]
                    if inbox_mode=='inspect_only':assert await inbox.evaluate('window.contactClicks')==1
                    assert bridge.history.status(job.id)=='pending_review'
                    assert await panel.locator('.job-select').is_disabled()
                    return
                if inbox_mode in ('single_blank','single_focus'):
                    panel.once('dialog',lambda dialog:dialog.accept())
                    await panel.get_by_text('投递此岗位：先图片后招呼语',exact=True).click()
                    await panel.locator('#progress').filter(has_text='已验证发送的消息').wait_for(timeout=30000)
                else:
                    await panel.locator('.job-select').check()
                    await panel.locator('#auto-send').click()
                    try:
                        await panel.locator('#auto-progress').filter(has_text='本批投递结束' if succeeds else '自动投递已暂停').wait_for(timeout=30000)
                    except Exception:
                        print(await panel.locator('#auto-progress').inner_text())
                        print(await panel.locator('#progress').inner_text())
                        raise
                if inbox_mode=='background_multiple':
                    events=[await inbox.evaluate('window.events') for inbox in inboxes]
                    assert events.count(['image','text'])==1 and events.count([])==2
                    assert len([p for p in context.pages if '/web/geek/chat' in p.url])==3
                inbox=next(p for p in context.pages if '/web/geek/chat' in p.url and (inbox_mode!='background_multiple' or p==inboxes[events.index(['image','text'])]))
                assert await inbox.evaluate('window.events')==(['image','text'] if succeeds else [])
                assert bridge.history.status(job.id)==('submitted' if succeeds else 'pending_review')
                if inbox_mode.startswith('blank') or inbox_mode in ('single_blank','single_focus'):
                    assert await inbox.evaluate('window.contactClicks')==(3 if inbox_mode=='blank_wrong_job' else 1)
                if inbox_mode=='ambiguous':
                    assert await inbox.evaluate('window.contactClicks')==0
                    assert '多位联系人' in await panel.locator('#auto-progress').inner_text()
                assert await panel.locator('.job-select').is_disabled()
                detail=next(p for p in context.pages if '/job_detail/' in p.url)
                assert await detail.get_by_text('继续沟通',exact=True).count()==1
            finally:await context.close()
    finally:server.shutdown();server.server_close();thread.join();bridge.close()
