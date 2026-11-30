"""Editors requiring a click/focus and delayed button rendering must work unaided."""
import pytest
from playwright.async_api import async_playwright
from tests.test_resume_live_layout import SOURCE, MARKUP, RESUME


@pytest.mark.asyncio
@pytest.mark.parametrize('wrong_recipient',[False,True])
async def test_focus_and_async_send_button(wrong_recipient):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        try:
            page=await browser.new_page()
            await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=MARKUP))
            await page.goto('https://www.zhipin.com/web/geek/chat')
            await page.add_script_tag(content=SOURCE)
            await page.evaluate('''()=>{
                const old=document.querySelector('#chat-input');const input=old.cloneNode(true);old.replaceWith(input);
                window.editorClicks=0;
                input.addEventListener('click',()=>window.editorClicks++);
                input.addEventListener('input',()=>{
                    if(document.activeElement!==input || !window.editorClicks)return;
                    setTimeout(()=>{
                        const oldButton=document.querySelector('.btn-send');const button=oldButton.cloneNode(true);
                        button.classList.remove('disabled');oldButton.replaceWith(button);
                        button.addEventListener('click',()=>{
                            window.events.push('text');const node=document.createElement('span');node.className='text';
                            node.textContent=input.textContent;outgoing().append(node);
                        });
                    },1200);
                });
            }''')
            job=dict(company='另一家公司' if wrong_recipient else '测试公司',title='Python实习生',url='https://www.zhipin.com/job_detail/abc.html')
            ready=await page.evaluate('job=>focusChatEditor(job)',job)
            if wrong_recipient:
                assert not ready['ready']
                assert await page.evaluate('window.editorClicks')==0
                assert await page.evaluate('window.events')==[]
            else:
                assert ready['ready']
                assert await page.evaluate('window.events')==[]
                await page.evaluate('document.activeElement.blur()')
                result=await page.evaluate('job=>sendGreeting(job,"您好，期待沟通。")',job)
                assert result==dict(status='submitted',evidence='您好，期待沟通。')
                assert await page.evaluate('window.editorClicks')==2
                assert await page.evaluate('window.events')==['text']
        finally:await browser.close()


@pytest.mark.asyncio
async def test_loss_of_focus_does_not_block_a_verified_chat():
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        try:
            page=await browser.new_page()
            await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=MARKUP))
            await page.goto('https://www.zhipin.com/web/geek/chat')
            await page.add_script_tag(content=SOURCE)
            await page.evaluate('''()=>{const input=document.querySelector('#chat-input');input.addEventListener('focus',()=>input.blur());}''')
            job=dict(company='测试公司',title='Python实习生',url='https://www.zhipin.com/job_detail/abc.html')
            ready=await page.evaluate('job=>focusChatEditor(job)',job)
            assert ready['ready'] and not ready['focused']
            image=await page.evaluate('([job,resume])=>sendResumeImage(job,resume)',[job,RESUME])
            assert image['status']=='image_submitted'
            text=await page.evaluate('job=>sendGreeting(job,"您好，期待沟通。")',job)
            assert text['status']=='submitted'
            assert await page.evaluate('window.events')==['image','text']
        finally:await browser.close()
