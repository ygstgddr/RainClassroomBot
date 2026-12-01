"""Check the glass progress ring in Edge against fictional task snapshots."""
import asyncio
from io import BytesIO
from math import cos, floor, sin, tau

from PIL import Image
from playwright.async_api import async_playwright, expect

from tests.test_task_overview_frontend import task
from tests.test_tools_frontend import display_snapshot, open_page


def test_task_overview_ring_paints_distinct_translucent_arc_and_track():
    async def scenario():
        state = display_snapshot()
        state['window'] = {'native_controls': True, 'desktop_glass': True}
        state['tasks'] = [task('first', 'video', 'pending'), task('second', 'video', 'pending')]
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, state, [])
                await page.emulate_media(reduced_motion='reduce')
                apply_snapshot = 'state => window.RainUI.applySnapshot(state)'
                overview = page.locator('#task-overview-arc')
                track = page.locator('.task-overview-track')
                label = page.locator('#task-overview-percent')
                stops = overview.locator('stop')

                await expect(label).to_have_text('0%')
                await expect(overview).to_have_css('--overview-progress', '0%')
                await expect(track).to_have_css('stroke-width', '13px')
                await expect(stops.first).to_have_css('animation-name', 'none')

                state['tasks'][0]['status'] = 'completed'
                await page.evaluate(apply_snapshot, state)
                await expect(label).to_have_text('50%')
                await expect(overview).to_have_css('--overview-progress', '50%')
                assert await stops.evaluate_all("""nodes => {
                    const colors = nodes.map(node => getComputedStyle(node).stopColor);
                    return new Set(colors).size === nodes.length && nodes.every(node => {
                        const alpha = Number(getComputedStyle(node).stopOpacity);
                        return alpha > .4 && alpha < .9;
                    });
                }""")
                await page.emulate_media(reduced_motion='no-preference')
                await expect(stops.first).to_have_css('animation-name', 'task-overview-liquid-flow')
                assert await stops.first.evaluate("""(stop, state) => {
                    const [flow] = stop.getAnimations();
                    flow.pause();
                    flow.currentTime = 0;
                    const base = getComputedStyle(stop).stopColor;
                    flow.currentTime = 1088;
                    const light = getComputedStyle(stop).stopColor;
                    window.RainUI.applySnapshot(state);
                    return base !== light && stop.getAnimations()[0] === flow && flow.currentTime === 1088;
                }""", state)

                await page.emulate_media(reduced_motion='reduce')
                await expect(stops.first).to_have_css('animation-name', 'none')
                state['tasks'][1]['status'] = 'completed'
                await page.evaluate(apply_snapshot, state)
                await expect(label).to_have_text('100%')
                await expect(overview).to_have_css('--overview-progress', '100%')
            finally:
                await browser.close()
    asyncio.run(scenario())


def ring_pixels(png):
    image = Image.open(BytesIO(png)).convert('RGB')
    width, height = image.size
    return [image.getpixel((
        round(width * (.5 + .42 * sin(tau * angle / 100))),
        round(height * (.5 - .42 * cos(tau * angle / 100))),
    )) for angle in range(100)]


def test_task_overview_ring_stays_anchored_through_snapshot_changes():
    async def scenario():
        state = display_snapshot()
        state['window'] = {'native_controls': True, 'desktop_glass': True}
        state['tasks'] = [task(str(index), 'video', 'pending') for index in range(100)]
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, state, [])
                await page.evaluate("document.documentElement.style.background = '#26384d'")
                await page.emulate_media(reduced_motion='reduce')
                overview = page.locator('#task-overview-arc')
                clip = await overview.bounding_box()
                assert clip and clip['width'] >= 90
                baseline = ring_pixels(await page.screenshot(clip=clip))

                async def set_progress(target):
                    for index, item in enumerate(state['tasks']):
                        item['status'] = 'completed' if index < target else 'pending'
                    await page.evaluate('state => window.RainUI.applySnapshot(state)', state)

                async def check_frame():
                    progress = await overview.evaluate("""el =>
                        parseFloat(getComputedStyle(el).getPropertyValue('--overview-progress'))""")
                    snapshot = ring_pixels(await page.screenshot(clip=clip))
                    painted = [max(abs(before - after) for before, after in zip(base, pixel)) > 35
                               for base, pixel in zip(baseline, snapshot)]
                    if progress == 0:
                        assert not any(painted)
                    elif progress == 100:
                        assert all(painted)
                    else:
                        # The cap at twelve extends slightly onto the last few samples.
                        guaranteed = floor(progress) + (1 if progress <= 82 else -3)
                        assert all(painted[:guaranteed]), (progress, painted)
                        assert not any(painted[floor(progress) + 4:96]), (progress, painted)
                        if progress == 98:
                            assert not painted[98]
                        if progress == 99:
                            assert painted[98] and not painted[99]
                    return progress

                await set_progress(73)
                assert await check_frame() == 73
                await page.clock.install(time=0)
                await page.clock.pause_at(1000)
                await page.emulate_media(reduced_motion='no-preference')
                await set_progress(74)
                await page.clock.run_for(80)
                growing = await check_frame()
                assert 73 < growing < 74

                await set_progress(74)
                assert await check_frame() == growing
                await page.clock.run_for(64)
                reversal_start = await check_frame()
                assert growing < reversal_start < 74
                await set_progress(21)
                assert await check_frame() == reversal_start
                for _ in range(3):
                    await page.clock.run_for(96)
                    shrinking = await check_frame()
                    assert 21 < shrinking < reversal_start
                    reversal_start = shrinking
                await page.clock.run_for(500)
                assert await check_frame() == 21

                await set_progress(100)
                await page.clock.run_for(272)
                assert 21 < await check_frame() < 100
                await page.clock.run_for(500)
                assert await check_frame() == 100

                await set_progress(0)
                await page.clock.run_for(272)
                assert 0 < await check_frame() < 100
                await page.clock.run_for(500)
                assert await check_frame() == 0

                await set_progress(98)
                await page.clock.run_for(272)
                assert 0 < await check_frame() < 98
                await page.emulate_media(reduced_motion='reduce')
                assert await check_frame() == 98
                await set_progress(99)
                assert await check_frame() == 99
                await set_progress(100)
                assert await check_frame() == 100
            finally:
                await browser.close()
    asyncio.run(scenario())
