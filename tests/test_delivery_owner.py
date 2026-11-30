"""Two open assistant panels cannot race the same browser conversation."""
from pathlib import Path

import pytest
from playwright.async_api import async_playwright


@pytest.mark.asyncio
async def test_only_one_panel_owns_delivery_and_close_releases_it(tmp_path):
    extension=Path(__file__).resolve().parents[1]/'chrome-extension'
    async with async_playwright() as pw:
        context=await pw.chromium.launch_persistent_context(str(tmp_path/'browser'),headless=True,channel='chromium',
            args=[f'--disable-extensions-except={extension}',f'--load-extension={extension}'])
        try:
            worker=context.service_workers[0] if context.service_workers else await context.wait_for_event('serviceworker')
            first=await context.new_page();second=await context.new_page()
            url=f'chrome-extension://{worker.url.split("/")[2]}/panel.html'
            await first.goto(url);await second.goto(url)
            async def call(page,kind):
                return await page.evaluate('type=>chrome.runtime.sendMessage({type})',kind)
            assert (await call(first,'delivery-acquire'))['ok']
            assert not (await call(second,'delivery-acquire'))['ok']
            # A non-owner release cannot unlock somebody else's send.
            await call(second,'delivery-release')
            assert not (await call(second,'delivery-acquire'))['ok']
            await first.close()
            assert (await call(second,'delivery-acquire'))['ok']
            await call(second,'delivery-release')
        finally:
            await context.close()
