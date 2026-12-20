"""Exercise live classroom controls in Edge with a local desktop-bridge fixture."""
import asyncio
import base64
from copy import deepcopy
from io import BytesIO
import time

from PIL import Image
from playwright.async_api import async_playwright, expect

from gui.web_assets import load_document
from tests.test_tools_frontend import display_snapshot


def image_url(color):
    buffer = BytesIO()
    Image.new('RGB', (32, 18), color).save(buffer, 'JPEG')
    return 'data:image/jpeg;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')


def classroom():
    now = time.time()
    return {
        'available': True, 'enabled': True, 'notify': True, 'sound': False, 'scope': 'first',
        'title': '光的干涉和衍射', 'current': 1, 'deadline': now + 89,
        'lessons': [{'id': 'a1', 'name': '干涉与衍射', 'class_name': '物理一班', 'can_open': True}],
        'slides': [{'index': 1, 'text': '双缝干涉现象'}, {'index': 3, 'text': '波程差与光程差'}],
        'events': [{'id': 'e1', 'kind': 'start', 'title': '开始上课', 'time': now},
                   {'id': 'e2', 'kind': 'pick', 'title': '<b>课堂点名</b>', 'time': now + 1}],
        'ai': {'busy': False, 'answer': '', 'error': ''},
    }


async def open_classroom(browser, snapshot, actions, *, wait_for_first_image=None):
    page = await browser.new_page(viewport={'width': 1280, 'height': 850})
    images = {'first': image_url('#414897'), 'second': image_url('#138953')}

    async def command(name, payload):
        actions.append((name, payload))
        live = snapshot['live']
        if name == 'live_settings':
            live.update(payload)
            if not live['enabled']:
                live.update(scope='', lessons=[], slides=[], events=[], deadline=None, title='', ai={})
        elif name == 'live_open':
            return {'ok': True, 'navigate': 'browser'}
        elif name == 'live_image':
            if wait_for_first_image and payload['scope'] == 'first':
                await wait_for_first_image.wait()
            return {'ok': True, 'image': images[payload['scope']]}
        elif name == 'live_ask':
            live['ai']['answer'] = '用相位差解释双缝干涉。'
        elif name == 'live_export':
            return {'ok': True, 'message': '已导出课件'}
        return {'ok': True}

    await page.expose_function('testSnapshot', lambda: deepcopy(snapshot))
    await page.expose_function('testAction', command)
    setup = ('<script>window.completedFixtureImages=[];'
             'window.pywebview={api:{snapshot:()=>window.testSnapshot(),'
             'action:async(name,payload)=>{const result=await window.testAction(name,payload);'
             'if(name==="live_image")window.completedFixtureImages.push(payload.scope);return result}}};</script>')
    await page.set_content(load_document().replace('<head>', '<head>' + setup, 1))
    await page.get_by_role('button', name='实时课堂', exact=True).click()
    await expect(page.get_by_role('heading', name='实时课堂', exact=True)).to_be_visible()
    return page, images


def test_live_classroom_uses_scoped_bridge_actions_and_renders_at_common_sizes(tmp_path):
    async def scenario():
        snapshot = display_snapshot()
        snapshot['browser'] = {'enabled': True, 'phase': 'ready', 'can_navigate': True}
        snapshot['live'] = {'available': True, 'enabled': False, 'notify': True, 'sound': False}
        snapshot['assessment'] = {'available': True, 'has_key': True}
        actions = []
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page, _ = await open_classroom(browser, snapshot, actions)
                monitor = page.get_by_role('switch', name='课堂监测')
                await expect(page.get_by_text('课堂监测已关闭')).to_be_visible()
                await monitor.click()
                await expect(monitor).to_be_checked()
                assert ('live_settings', {'enabled': True, 'notify': True, 'sound': False}) in actions
                sound = page.get_by_role('switch', name='声音')
                await sound.check()
                await expect(sound).to_be_checked()
                await page.get_by_role('switch', name='课堂提醒').uncheck()
                await expect(sound).to_be_disabled()
                assert ('live_settings', {'enabled': True, 'notify': False, 'sound': True}) in actions

                snapshot['live'].update(classroom())
                await page.evaluate('snapshot => RainUI.applySnapshot(snapshot)', snapshot)
                image = page.locator('#live-slide-image')
                await expect(image).to_be_visible()
                await page.wait_for_function('document.querySelector("#live-slide-image").naturalWidth === 32')
                await expect(page.get_by_text('<b>课堂点名</b>', exact=True)).to_be_visible()
                await expect(page.locator('#live-events b')).to_have_count(0)
                await expect(page.get_by_role('timer')).to_contain_text('01:')
                await expect(page.get_by_text('物理一班')).to_be_visible()

                for width in (1440, 1050, 900, 780):
                    await page.set_viewport_size({'width': width, 'height': 760})
                    assert await page.locator('#page-live').evaluate('el => el.scrollWidth <= el.clientWidth')
                    assert not await page.evaluate('document.documentElement.scrollWidth > innerWidth')
                await page.set_viewport_size({'width': 1280, 'height': 850})
                await page.wait_for_function('!RainUI.getState().pending')
                await page.screenshot(path=tmp_path / 'live-classroom.png', animations='disabled')

                await page.get_by_role('button', name='下一页').click()
                await expect(page.locator('#live-slide-text')).to_have_text('波程差与光程差')
                await expect(page.get_by_role('button', name='跟随教师')).to_have_attribute('aria-pressed', 'false')
                await page.evaluate('snapshot => RainUI.applySnapshot(snapshot)', snapshot)
                await expect(page.locator('#live-slide-position')).to_have_text('3 / 3')
                await page.get_by_role('button', name='跟随教师').click()
                await expect(page.locator('#live-slide-position')).to_have_text('1 / 3')
                await page.get_by_role('button', name='放大当前页').click()
                await expect(page.get_by_role('dialog', name='课件预览 · 第 1 页')).to_be_visible()
                await page.keyboard.press('Escape')
                await expect(page.get_by_role('dialog')).to_be_hidden()

                await page.get_by_role('button', name='本页 JPG').click()
                await page.get_by_role('button', name='本页 PDF').click()
                await page.get_by_role('button', name='整套 PDF').click()
                await page.get_by_role('textbox', name='课堂问题').fill('什么是相位差？')
                await page.get_by_role('button', name='发送提问').click()
                await expect(page.locator('#live-ai-answer')).to_have_text('用相位差解释双缝干涉。')
                await page.get_by_role('button', name='生成课堂笔记').click()
                assert ('live_ask', {'scope': 'first', 'index': 1, 'question': '什么是相位差？'}) in actions
                assert any(name == 'live_ask' and payload['scope'] == 'first' and payload['index'] == 0
                           for name, payload in actions)
                assert [payload for name, payload in actions if name == 'live_export'] == [
                    {'scope': 'first', 'index': 1, 'format': 'jpg'},
                    {'scope': 'first', 'index': 1, 'format': 'pdf'},
                    {'scope': 'first', 'index': 0, 'format': 'pdf'},
                ]

                await page.get_by_role('button', name='打开课堂 干涉与衍射').click()
                await expect(page.locator('#page-browser')).to_be_visible()
                await expect(page.locator('#browser-assessment-tools')).to_be_hidden()
                assert ('live_open', {'scope': 'first', 'id': 'a1'}) in actions
                await page.get_by_role('button', name='返回实时课堂').click()
                await expect(monitor).to_be_visible()
                await monitor.click()
                await expect(page.get_by_text('课堂监测已关闭')).to_be_visible()
                assert await image.get_attribute('src') is None
                await expect(page.locator('#live-thumbnails img')).to_have_count(0)
            finally:
                await browser.close()

    asyncio.run(scenario())


def test_live_classroom_discards_a_delayed_preview_after_scope_change():
    async def scenario():
        snapshot = display_snapshot()
        snapshot['live'] = classroom()
        release = asyncio.Event()
        actions = []
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page, images = await open_classroom(browser, snapshot, actions, wait_for_first_image=release)
                await expect(page.locator('#live-slide-stage')).to_have_attribute('aria-busy', 'true')
                await page.get_by_role('textbox', name='课堂问题').fill('上一堂课的草稿')
                snapshot['live'].update(scope='second', title='薄膜干涉', deadline=time.time() - 1)
                await page.evaluate('snapshot => RainUI.applySnapshot(snapshot)', snapshot)
                await expect(page.locator('#live-slide-image')).to_have_attribute('src', images['second'])
                await expect(page.get_by_role('textbox', name='课堂问题')).to_have_value('')
                await expect(page.get_by_role('timer')).to_have_text('00:00')
                await expect(page.locator('#live-countdown-title')).to_contain_text('补交以课堂页面为准')
                await expect(page.locator('#live-read')).to_be_enabled()
                release.set()
                await page.wait_for_function('window.completedFixtureImages.includes("first")')
                await expect(page.locator('#live-slide-image')).to_have_attribute('src', images['second'])
                assert [payload['scope'] for name, payload in actions if name == 'live_image'] == ['first', 'second']
            finally:
                release.set()
                await browser.close()

    asyncio.run(scenario())
