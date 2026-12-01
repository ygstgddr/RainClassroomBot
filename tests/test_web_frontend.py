"""Real Edge rendering and bridge interactions using fictional data only."""
import asyncio
import pytest
from playwright.async_api import async_playwright, expect
from core.store import Store
from gui.web_assets import load_document
from gui.web_interface import WebInterface
from main import demo_data


@pytest.mark.parametrize('viewport', [(1264, 811), (900, 660)])
@pytest.mark.parametrize('phase', ['idle', 'loading_courses'])
def test_more_menu_above_cards_and_below_settings(tmp_path, viewport, phase):
    """Blurred cards must not intercept the menu, including during loading."""
    async def scenario():
        store = Store(tmp_path); demo_data(store)
        store.set('desired', 'catalog' if phase == 'loading_courses' else 'idle')
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page, _ = await open_ui(browser, store)
                await page.set_viewport_size(dict(zip(('width', 'height'), viewport)))
                await page.locator('#more-trigger').click()
                # Wait for the real entrance animation, then test actual hit targets.
                await page.locator('#more-menu').evaluate(
                    'el => Promise.all(el.getAnimations().map(a => a.finished))')
                rows = await page.locator('#more-menu button').evaluate_all('''items => items.map(el => {
                    const r = el.getBoundingClientRect();
                    return {action: el.dataset.action, hit: el.contains(document.elementFromPoint(
                        r.x + r.width / 2, r.y + r.height / 2)), inside: r.bottom <= innerHeight};
                })''')
                assert len(rows) == 5
                assert all(row['hit'] and row['inside'] for row in rows), rows
                # Capture clicks before the bridge: never open real browser/log windows.
                await page.evaluate('''() => {
                    window.menuClicks = [];
                    document.querySelector('#more-menu').addEventListener('click', e => {
                        const button = e.target.closest('button');
                        if (button) { window.menuClicks.push(button.dataset.action); e.stopPropagation(); }
                    }, true);
                }''')
                for button in await page.locator('#more-menu button:enabled').all():
                    action = await button.get_attribute('data-action')
                    await button.click(timeout=1500)
                    assert await page.evaluate('window.menuClicks.at(-1)') == action
                await page.keyboard.press('Escape')
                assert await page.locator('#more-menu').is_hidden()
                await page.locator('#more-trigger').click()
                await page.locator('.breadcrumb').click()
                assert await page.locator('#more-menu').is_hidden()
                await page.locator('#more-trigger').click()
                await page.locator('[data-action="settings"]').first.click()
                assert await page.locator('#more-menu').is_hidden()
                dialog = page.locator('#settings-overlay')
                assert await dialog.is_visible()
                assert await dialog.evaluate('''el => {
                    const r = document.querySelector('.hero-actions').getBoundingClientRect();
                    return el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
                }''')
                await page.keyboard.press('Escape')
                assert await dialog.is_hidden()
            finally:
                await browser.close()
    asyncio.run(scenario())


async def open_ui(browser, store):
    bridge = WebInterface(store)
    page = await browser.new_page(viewport={'width': 1280, 'height': 850})
    await page.expose_function('testSnapshot', bridge.snapshot)
    await page.expose_function('testAction', bridge.action)
    bootstrap = '<script>window.pywebview={api:{snapshot:()=>window.testSnapshot(),action:(n,p)=>window.testAction(n,p)}};</script>'
    await page.set_content(load_document().replace('<head>', '<head>' + bootstrap, 1), wait_until='load')
    await page.wait_for_function("window.RainUI && document.querySelectorAll('.course-card').length===2")
    return page, bridge


def test_web_selection_primary_pause_and_search(tmp_path):
    async def scenario():
        store = Store(tmp_path); demo_data(store); store.set('desired', 'idle')
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page, bridge = await open_ui(browser, store)
                bulk = page.locator('#course-bulk')
                bulk_menu = page.locator('#course-bulk-menu')
                await bulk.press('Enter')
                await bulk_menu.locator('[data-action=select_clear]').click()
                await page.wait_for_function('window.RainUI.getState().snapshot.counts.selected===0')
                assert await bulk_menu.is_hidden()
                assert await bulk.evaluate('el => document.activeElement === el')
                await bulk.press('ArrowDown')
                await bulk_menu.locator('[data-action=select_all]:enabled').wait_for()
                await page.keyboard.press('Home')
                await page.keyboard.press('ArrowDown')
                await page.keyboard.press('Enter')
                await page.wait_for_function('window.RainUI.getState().snapshot.counts.selected===2')
                card = page.locator('.course-card').first
                await expect(card.get_by_role('checkbox')).to_be_enabled()
                await card.click()
                await page.wait_for_function('window.RainUI.getState().snapshot.counts.selected===1')
                assert len(store.selected_courses()) == 1
                await page.locator('#primary-button').click()
                await page.wait_for_function("window.RainUI.getState().snapshot.state.primary.action==='pause'")
                assert store.get('desired') == 'run'
                await page.locator('#primary-button').click()
                await page.wait_for_function("window.RainUI.getState().snapshot.state.phase==='paused'")
                assert store.get('desired') == 'paused'
                await page.locator('[data-page="tasks"]').click()
                await page.locator('#task-search').fill('不存在的任务名称')
                await page.wait_for_function("document.querySelectorAll('[data-testid=task-row]').length===0")
                await page.locator('#task-search').fill('')
                await page.wait_for_function("document.querySelectorAll('[data-testid=task-row]').length===1")
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_glass_navigation_motion_and_safe_text(tmp_path):
    async def scenario():
        store = Store(tmp_path); demo_data(store); store.set('desired', 'idle')
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page, bridge = await open_ui(browser, store)
                errors = []; page.on('pageerror', lambda error: errors.append(str(error)))
                await page.wait_for_timeout(400)
                rail = await page.locator('.sidebar').evaluate('el=>({background:getComputedStyle(el).backgroundColor,blur:getComputedStyle(el).backdropFilter})')
                assert 'rgba' in rail['background'] and 'blur' in rail['blur']
                card = page.locator('.course-card').first
                before = await card.evaluate('el=>getComputedStyle(el).transform')
                await card.hover(); await page.wait_for_timeout(250)
                assert before != await card.evaluate('el=>getComputedStyle(el).transform')
                snapshot = bridge.snapshot()
                attack = '<img src=x onerror="window.BAD_UI=true">'
                snapshot['courses'][0]['name'] = attack
                await page.evaluate('data=>window.RainUI.applySnapshot(data)', snapshot)
                assert attack in await page.locator('.course-card').first.inner_text()
                assert not await page.evaluate('!!window.BAD_UI')
                search = page.locator('#course-search'); await search.fill('img')
                await page.evaluate('window.keptSearch=document.querySelector("#course-search")')
                snapshot['state']['message'] = '状态已更新'
                await page.evaluate('data=>window.RainUI.applySnapshot(data)', snapshot)
                assert await search.input_value() == 'img'
                assert await page.evaluate('window.keptSearch===document.querySelector("#course-search")')
                await page.emulate_media(reduced_motion='reduce')
                motion = await page.locator('.orb').first.evaluate('el=>({name:getComputedStyle(el).animationName,seconds:parseFloat(getComputedStyle(el).animationDuration),iterations:getComputedStyle(el).animationIterationCount})')
                assert motion['name'] == 'none' or (motion['seconds'] < .02 and motion['iterations'] == '1')
                await page.set_viewport_size({'width': 900, 'height': 660})
                assert not await page.evaluate('document.documentElement.scrollWidth>innerWidth')
                assert not errors
            finally:
                await browser.close()
    asyncio.run(scenario())
