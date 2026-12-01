"""Edge regressions for the task overview and its queue shortcuts."""
import asyncio

from playwright.async_api import async_playwright, expect

from tests.test_tools_frontend import display_snapshot, open_page


def task(identifier, kind, status, **fields):
    return dict(id=identifier, title=f'演示任务 {identifier}', course_name='演示课程',
                type=kind, status=status, progress=0, **fields)


def test_overview_opens_exact_unfinished_queue_and_resets_filters():
    async def scenario():
        state, actions = display_snapshot(), []
        state['filters'] = {'task_type': 'video', 'unfinished_only': False}
        state['tasks'] = [
            task('pending', 'video', 'pending'),
            task('running', 'article', 'running'),
            task('failed', 'slides', 'failed'),
            task('paused', 'video', 'paused'),
            task('manual', 'homework', 'manual'),
            task('adapter', 'video', 'needs_adapter'),
            task('locked-exam', 'exam', 'locked'),
            task('unknown', 'exam', 'future_status'),
            task('complete', 'video', 'completed'),
            task('locked-homework', 'homework', 'locked'),
            task('hidden', 'exam', 'locked', hidden_until_open=True),
        ]
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, state, actions)
                rows = page.locator('#task-list .task-row')
                await expect(page.locator('#metric-tasks')).to_have_text('9')
                await expect(page.locator('#task-overview-remaining')).to_have_text('8')
                await expect(page.locator('#task-overview-percent')).to_have_text('11%')
                await expect(page.locator('#task-overview-automatic-count')).to_have_text('4')
                await expect(page.locator('#task-overview-manual-count')).to_have_text('4')
                await expect(page.locator('.task-overview')).not_to_contain_text('服务器已确认')

                await page.locator('[data-page=tasks]').click()
                await expect(page.locator('#task-tab-automatic')).to_have_attribute('aria-selected', 'true')
                await expect(rows).to_have_count(3)
                await page.locator('#task-search').fill('旧筛选')
                await expect(rows).to_have_count(0)
                await page.locator('[data-page=courses]').click()
                await expect(page.locator('#page-courses')).to_be_visible()

                await page.locator('#task-overview-all').press('Enter')
                await expect(page.locator('#tasks-title')).to_be_focused()
                await expect(page.locator('#task-search')).to_have_value('')
                await expect(page.locator('#task-type')).to_have_value('all')
                await expect(page.locator('#unfinished-only')).to_be_checked()
                await expect(page.locator('#task-tab-all')).to_have_attribute('aria-selected', 'true')
                assert await rows.evaluate_all('items => items.map(row => row.dataset.id)') == [
                    'pending', 'running', 'failed', 'paused', 'manual', 'adapter', 'locked-exam', 'unknown']
                await expect(rows.first).to_be_in_viewport()
                await page.wait_for_function('!window.RainUI.getState().pending')
                assert actions == [('task_filter', {'type': 'all', 'unfinished_only': True})]

                await page.locator('#task-overview-manual').click()
                await expect(page.locator('#task-tab-manual')).to_have_attribute('aria-selected', 'true')
                await expect(page.locator('#task-selection-bar')).to_be_hidden()
                assert await rows.evaluate_all('items => items.map(row => row.dataset.id)') == [
                    'manual', 'adapter', 'locked-exam', 'unknown']

                await page.locator('#task-overview-automatic').click()
                await expect(page.locator('#task-tab-automatic')).to_have_attribute('aria-selected', 'true')
                assert await rows.evaluate_all('items => items.map(row => row.dataset.id)') == [
                    'pending', 'running', 'failed', 'paused']
                await page.locator('#task-tab-automatic').press('ArrowLeft')
                await expect(page.locator('#task-tab-all')).to_be_focused()
                await expect(rows).to_have_count(8)
                await page.locator('#unfinished-only').press('Space')
                await expect(rows).to_have_count(9)
                await expect(page.locator('#task-overview-remaining')).to_have_text('8')
                await page.locator('#task-type').select_option('video')
                await page.locator('#task-overview-all').press('Enter')
                await expect(rows).to_have_count(8)
                await page.wait_for_function('!window.RainUI.getState().pending')
                assert actions[-1] == ('task_filter', {'type': 'all', 'unfinished_only': True})
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_overview_animates_snapshot_changes_and_respects_reduced_motion():
    async def scenario():
        state = display_snapshot()
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, state, [])
                strip = page.locator('.workspace-summary')
                overview = page.locator('.task-overview')
                arc = page.locator('#task-overview-arc')
                ring = page.locator('.task-overview-ring')
                shortcut = page.locator('#task-overview-all')
                await expect(page.locator('#task-overview-percent')).to_have_text('—')
                await expect(shortcut).to_be_disabled()

                await page.emulate_media(reduced_motion='no-preference')
                state['tasks'] = [task('finished', 'video', 'completed'),
                                  task('remaining', 'article', 'pending')]
                await page.evaluate('state => window.RainUI.applySnapshot(state)', state)
                await page.wait_for_function("""() => {
                    const progress = parseFloat(getComputedStyle(document.querySelector('#task-overview-arc'))
                        .getPropertyValue('--overview-progress'));
                    return progress > 0 && progress < 50;
                }""")
                await expect(arc).to_have_css('--overview-progress', '50%')
                await expect(page.locator('#task-overview-percent')).to_have_text('50%')
                await shortcut.hover()
                await expect(ring).to_have_css('scale', '1.065')

                for dark in (False, True):
                    state['window'] = {'native_controls': dark, 'desktop_glass': dark}
                    await page.evaluate("""state => {
                        window.RainUI.applySnapshot(state);
                        document.documentElement.style.background = state.window.desktop_glass ? '#26384d' : '';
                    }""", state)
                    assert await page.locator('html').evaluate("el => el.classList.contains('desktop-glass')") == dark
                    for width, height in [(900, 660), (1280, 850)]:
                        await page.set_viewport_size(dict(width=width, height=height))
                        bounds = await strip.bounding_box()
                        assert bounds and bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width
                        assert bounds['height'] <= 124
                        assert await overview.evaluate('el => el.scrollWidth <= el.clientWidth')
                        assert await strip.evaluate("el => getComputedStyle(el).backgroundColor.startsWith('rgba')")

                await page.emulate_media(reduced_motion='reduce')
                await shortcut.hover()
                await expect(ring).to_have_css('scale', 'none')
                state['tasks'][1]['status'] = 'completed'
                await page.evaluate('state => window.RainUI.applySnapshot(state)', state)
                assert await arc.evaluate("el => getComputedStyle(el).getPropertyValue('--overview-progress')") == '100%'
                await expect(arc).to_have_css('transition-property', 'none')
                await expect(page.locator('#task-overview-percent')).to_have_text('100%')
                await expect(shortcut).to_be_disabled()
            finally:
                await browser.close()
    asyncio.run(scenario())
