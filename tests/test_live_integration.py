"""Desktop bridge -> course page -> live feed -> preview and export, all offline."""
import asyncio
from pathlib import Path

from playwright.async_api import async_playwright, expect
from PIL.PdfParser import PdfParser

from core.live_monitor import LiveMonitor
from gui.web_assets import load_document
from tests.test_live_panel import ready


def test_classroom_from_desktop_to_pdf(tmp_path, monkeypatch):
    ui = ready(tmp_path)
    assert ui.action('live_settings', dict(enabled=False, notify=False, sound=False))['ok']
    ui.embedded_browser.layout = lambda *args: None
    navigations = []
    ui.embedded_browser.command = lambda cmd, url: navigations.append(url)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    origin = 'https://www.yuketang.cn'
    monitor = LiveMonitor(ui.store, dict(base_url=origin, login_session='login-1'))
    lesson = 'demo-A'
    target = '/lesson/fullscreen/v3/' + lesson

    async def serve(route):
        url = route.request.url
        if url == origin + '/api/v3/classroom/on-lesson-upcoming-exam':
            return await route.fulfill(json={'code': 0, 'data': {'onLessonClassrooms': [
                dict(lessonId=lesson, classroomId=10, isV3=True, role=3,
                     courseName='信号与系统', classroomName='演示班级')]}})
        if url == origin + target:
            return await route.fulfill(content_type='text/html', body="""<!doctype html>
                <meta charset="utf-8"><figure data-slide-page="1">
                <canvas width="720" height="400"></canvas></figure>
                <script>
                const ctx=document.querySelector('canvas').getContext('2d');
                function draw(index){
                    document.querySelector('figure').dataset.slidePage=index;
                    ctx.fillStyle='#eaf3fa';ctx.fillRect(0,0,720,400);
                    ctx.fillStyle='#163750';ctx.font='bold 35px Microsoft YaHei';
                    ctx.fillText('信号与系统    /    0'+index,52,84);
                    ctx.strokeStyle='#0089ac';ctx.lineWidth=5;ctx.beginPath();
                    for(let x=0;x<616;x++)ctx.lineTo(x+52,240+70*Math.sin(index*x/50));
                    ctx.stroke();
                }
                draw(1);
                </script><button>扫码签到</button>""")
        return await route.fulfill(content_type='text/html', body='<p>Demo</p>')

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge')
            study = await browser.new_page()
            desk = await browser.new_page(viewport={'width': 1264, 'height': 811})
            errors = []
            desk.on('pageerror', lambda error: errors.append(str(error)))
            desk.set_default_timeout(8000)
            try:
                await study.route('**/*', serve)
                await study.goto(origin + '/v2/web')
                await desk.expose_function('testSnapshot', ui.snapshot)
                await desk.expose_function('testAction', ui.action)
                setup = '<script>window.pywebview={api:{snapshot:testSnapshot,action:testAction}};</script>'
                await desk.set_content(load_document().replace('<head>', '<head>' + setup, 1))
                await desk.locator('.navigation [data-page="live"]').click()
                await desk.locator('#live-monitor').click()
                await expect(desk.locator('#live-monitor')).to_have_attribute('aria-checked', 'true')
                await monitor.tick(study)
                await desk.locator('[data-action="live_open"]').click()
                await expect(desk.locator('#browser-return-live')).to_be_visible()
                assert navigations == [origin + target]
                await study.goto(navigations[0])
                await monitor.tick(study)
                await desk.locator('#browser-return-live').click()
                await expect(desk.locator('#live-slide-image')).to_be_visible()
                await study.evaluate('draw(2)')
                await monitor.tick(study)
                await expect(desk.locator('#live-events')).to_contain_text('扫码签到')
                await expect(desk.locator('#live-thumbnails button')).to_have_count(2)
                await expect(desk.locator('#live-slide-image')).to_have_attribute('alt', '第 2 页课件')
                await study.evaluate('draw(1)')
                await monitor.tick(study)
                assert ui.snapshot()['live']['current'] == 1
                await desk.locator('#live-save-all').click()
                await expect(desk.locator('#live-monitor')).to_be_enabled()
                folder = tmp_path / 'Downloads' / '雨课堂课件'
                with PdfParser(filename=str(next(folder.glob('*.pdf')))) as pdf:
                    assert len(pdf.pages) == 2
                await desk.locator('#live-monitor').click()
                await expect(desk.locator('#live-monitor')).to_have_attribute('aria-checked', 'false')
                await monitor.tick(study)
                assert not errors and not monitor.feed
            finally:
                await monitor.close()
                await browser.close()
    asyncio.run(scenario())
