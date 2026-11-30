"""A delivered thumbnail can be verified without downloading its original bytes."""
import pytest
from playwright.async_api import async_playwright
from tests.test_resume_live_layout import SOURCE, MARKUP


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['delivered','read','failed','old_image','wrong_shape','multiple'])
async def test_receipt_belongs_to_this_upload(mode):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        try:
            page=await browser.new_page()
            await page.route('**/*',lambda route:route.fulfill(content_type='text/html; charset=utf-8',body=MARKUP))
            await page.goto('https://www.zhipin.com/web/geek/chat')
            await page.add_script_tag(content=SOURCE)
            resume=await page.evaluate('''async mode=>{
                const canvas=document.createElement('canvas');canvas.width=100;canvas.height=140;
                canvas.getContext('2d').fillRect(0,0,100,140);
                const data_url=canvas.toDataURL('image/png');
                const bytes=await (await fetch(data_url)).arrayBuffer();
                const sha256=[...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(n=>n.toString(16).padStart(2,'0')).join('');
                const fetchOriginal=window.fetch.bind(window);
                window.fetch=(url,...args)=>String(url).startsWith('blob:') ? Promise.reject(new TypeError('thumbnail CORS')) : fetchOriginal(url,...args);
                // The test exercises states, not production waiting time.
                const timer=window.setTimeout.bind(window);
                window.setTimeout=(fn,ms,...args)=>timer(fn,Math.min(ms,20),...args);
                const input=document.querySelector('.btn-sendimg input');
                if(mode==='old_image'){
                    const old=outgoing();const img=new Image();img.src=URL.createObjectURL(new Blob([bytes],{type:'image/png'}));old.append(img);
                    old.insertAdjacentHTML('beforeend','<i class="message-status status-delivery">送达</i>');
                    // Keep the existing message but remove the fixture's upload handler.
                    input.replaceWith(input.cloneNode(true));
                }else input.addEventListener('change',()=>{
                    const content=document.querySelector('.im-list li:last-child .message-content');
                    const status=document.createElement('i');status.className='message-status '+(mode==='read'?'status-read':'status-delivery');status.textContent=mode==='read'?'已读':'送达';content.append(status);
                    if(mode==='failed')content.insertAdjacentHTML('beforeend','<i class="send-fail"></i>');
                    if(mode==='wrong_shape'){
                        canvas.width=140;canvas.height=100;
                        canvas.toBlob(blob=>content.querySelector('img').src=URL.createObjectURL(blob));
                    }
                    if(mode==='multiple'){
                        const other=outgoing();const img=new Image();img.src=URL.createObjectURL(input.files[0]);other.append(img);
                    }
                });
                return {name:'resume.png',mime:'image/png',data_url,sha256};
            }''',mode)
            job=dict(company='测试公司',title='Python实习生',url='https://www.zhipin.com/job_detail/abc.html')
            result=await page.evaluate('([job,resume])=>sendResumeImage(job,resume)',[job,resume])
            if mode in ('delivered','read'):
                assert result['status']=='image_submitted'
                assert result['resume_verification']=='new_image_delivery_receipt'
                greeting=await page.evaluate('job=>sendGreeting(job,"您好，期待沟通。")',job)
                assert greeting['status']=='submitted'
                assert await page.evaluate('window.events')==['image','text']
            else:
                assert result['status']=='pending_review'
                assert 'text' not in await page.evaluate('window.events')
        finally:await browser.close()
