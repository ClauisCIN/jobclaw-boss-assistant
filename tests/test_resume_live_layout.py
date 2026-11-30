"""Structure-only regression from the user's BOSS chat diagnostic; no live requests."""
import base64
import hashlib
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

EXTENSION = Path(__file__).resolve().parents[1] / 'chrome-extension'
SOURCE = '\n'.join((EXTENSION / name).read_text(encoding='utf-8').replace('export ', '')
                   for name in ('page.js', 'resume.js'))
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a3XcAAAAASUVORK5CYII='
RESUME = dict(name='resume.png', mime='image/png', data_url='data:image/png;base64,'+PNG,
              sha256=hashlib.sha256(base64.b64decode(PNG)).hexdigest())
MARKUP = '''<div class="chat-conversation">
 <div class="top-info-content"><div>测试公司 招聘者</div><div class="chat-position-content">Python实习生</div></div>
 <div class="message-content"><ul class="im-list"></ul></div>
 <div class="message-controls"><div class="chat-im chat-editor">
 <div class="chat-controls"><div class="toolbar-btn-content icon btn-sendimg"><input type="file" accept="image/gif,image/jpeg,image/jpg,image/png"></div></div>
 <div class="editor-container"><div id="chat-input" class="chat-input" contenteditable="true"></div>
 <div class="chat-op"><button class="btn-send disabled">发送</button></div></div></div></div></div>
 <div hidden><input type="file" accept="image/jpeg,application/pdf,.doc"><input type="file" accept="image/png,application/msword,.doc"></div>
 <script>
 window.events=[];
 function outgoing(){let li=document.createElement('li');li.className='message-item item-myself';let div=document.createElement('div');div.className='message-content';li.append(div);document.querySelector('.im-list').append(li);return div;}
 document.querySelector('.btn-sendimg input').addEventListener('change',function(){window.events.push('image');let img=new Image();img.src=URL.createObjectURL(this.files[0]);outgoing().append(img);});
 document.querySelector('#chat-input').addEventListener('input',()=>document.querySelector('.btn-send').classList.remove('disabled'));
 document.querySelector('.btn-send').addEventListener('click',()=>{window.events.push('text');let div=document.createElement('div');div.className='text';div.textContent=document.querySelector('#chat-input').textContent;let status=document.createElement('i');status.className='message-status status-read';status.textContent='已读';div.append(status);outgoing().append(div);});
 </script>'''


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['success', 'wrong_recipient', 'missing_image_input'])
async def test_actual_chat_structure(mode):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.route('**/*', lambda route: route.fulfill(content_type='text/html; charset=utf-8', body=MARKUP))
            await page.goto('https://www.zhipin.com/web/geek/chat')
            await page.add_script_tag(content=SOURCE)
            job = dict(company='测试公司', title='Python实习生', url='https://www.zhipin.com/job_detail/abc.html')
            if mode == 'wrong_recipient':
                job['company'] = '另一家公司'
            elif mode == 'missing_image_input':
                await page.locator('.btn-sendimg input').evaluate('(e)=>e.remove()')
            state = await page.evaluate('(job)=>conversationState(job)', job)
            if mode == 'success':
                assert state['ready']
            elif mode == 'wrong_recipient':
                assert not state.get('ready') and '不一致' in state['reason']
            else:
                assert not state.get('ready') and '上传入口' in state['reason']
            result = await page.evaluate('([job,resume])=>sendResumeImage(job,resume)', [job, RESUME])
            if mode != 'success':
                assert result['status'] == 'pending_review'
                assert await page.evaluate('window.events') == []
            else:
                assert result['resume_evidence'] == RESUME['sha256']
                greeting = '您好，期待沟通。'
                result = await page.evaluate('([job,text])=>sendGreeting(job,text)', [job,greeting])
                assert result == dict(status='submitted', evidence=greeting)
                assert await page.evaluate('window.events') == ['image','text']
        finally:
            await browser.close()
