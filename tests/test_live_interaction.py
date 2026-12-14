"""Offline integration. Every HTTP request is served by the test itself."""
import asyncio
from contextlib import suppress
import multiprocessing
import threading
import time

from playwright.async_api import async_playwright, expect

from core.live_monitor import LiveMonitor
from gui.web_assets import load_document
from recovery.watchdog import Watchdog
from tests.test_live_panel import ready


ORIGIN = 'https://www.yuketang.cn'
LESSON = '/lesson/fullscreen/v3/test-session'
FORM = """<section class="problem" data-problem-id="demo"><h2>选出偶数</h2>
<label><input type="checkbox">2</label><label><input type="checkbox">3</label>
<label><input type="checkbox">4</label>
<button onclick="window.clicks++;this.textContent='已提交'">提交答案</button></section>"""


def test_live_actions_with_local_edge(tmp_path):
    ui = ready(tmp_path)
    ui.embedded_browser.layout = lambda *args: None
    dog = ui.watchdog
    dog.live_lock = threading.Lock()
    dog.stop_event = threading.Event()
    dog.live_pipe, child = multiprocessing.Pipe()
    dog.classroom_action = lambda command: Watchdog.classroom_action(dog, command)
    monitor = LiveMonitor(ui.store, dict(base_url=ORIGIN, login_session='login-1',live_pipe=child))
    ui.live._notify = lambda *args: None

    async def serve(route):
        path = route.request.url.removeprefix(ORIGIN)
        if path == '/api/v3/classroom/on-lesson-upcoming-exam':
            return await route.fulfill(json={'code':0,'data':{'onLessonClassrooms':[
                dict(lessonId='test-session',role=3,courseName='数学', classroomName='一班')]}})
        if path == LESSON:
            return await route.fulfill(content_type='text/html',body='<!doctype html><meta charset="utf-8">'
                '<script>window.clicks=0</script>' + FORM)
        return await route.fulfill(status=404,body='')

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge')
            study, desk = await browser.new_page(), await browser.new_page(viewport={'width':1264,'height':850})
            await study.route('**/*',serve)
            await study.goto(ORIGIN + LESSON)
            await monitor.tick(study)

            async def drain():
                while True:
                    await monitor.dispatch(study)
                    await asyncio.sleep(.015)

            async def action(name,payload):
                return await asyncio.to_thread(ui.action,name,payload)

            task = asyncio.create_task(drain())
            errors = []
            desk.on('pageerror', lambda exc: errors.append(str(exc)))
            desk.set_default_timeout(5000)
            try:
                await desk.expose_function('testSnapshot',ui.snapshot)
                await desk.expose_function('testAction',action)
                setup = '<script>window.pywebview={api:{snapshot:testSnapshot,action:testAction}};</script>'
                await desk.set_content(load_document().replace('<head>', '<head>' + setup, 1))
                await desk.locator('.navigation [data-page=live]').click()
                await desk.locator('#live-read').click()
                await expect(desk.locator('#live-stem')).to_contain_text('选出偶数')
                await desk.locator('#live-fields input').first.check()
                await desk.locator('#live-fields input').last.check()
                await desk.locator('#live-confirm').click()
                await expect(desk.locator('#live-confirm')).to_have_text('确认提交')
                assert await study.evaluate('window.clicks') == 0
                await desk.locator('#live-confirm').click()
                await expect(desk.locator('#live-quiz-status')).to_contain_text('已显示提交成功')
                assert await study.evaluate('window.clicks') == 1
                assert await study.locator('input').evaluate_all('nodes=>nodes.map(n=>n.checked)') == [True,False,True]
                scope = monitor.scope
                async def read():
                    return await action('live_question', {'scope':scope})

                async def submit(data, answers, confirmed=True):
                    return await action('live_submit',dict(scope=scope,answers=answers,confirmed=confirmed,
                                        token=data['question']['token']))

                await study.evaluate('html=>document.body.innerHTML=html',FORM.replace('checkbox','radio'))
                data = await read()
                assert data['question']['type']=='single'
                assert not (await submit(data,[0],False))['ok']
                assert not (await submit(data,[1,2]))['ok']
                await study.evaluate('html=>document.body.innerHTML=html',FORM.replace('checkbox','radio'))
                assert not (await submit(data,[0]))['ok']
                assert await study.evaluate('window.clicks')==1
                data = await read()
                assert (await submit(data,[2]))['ok']
                assert not (await submit(data,[2]))['ok']
                assert await study.evaluate('window.clicks')==2
                await study.evaluate("""()=>document.body.innerHTML='<form><legend>说明理由</legend><textarea></textarea>'+
                      '<input type=text><button type=button onclick="this.innerText=\\'提交成功\\'">提交</button></form>'""")
                data = await read()
                assert data['question']['type']=='text'
                assert not (await submit(data,['第一空','']))['ok']
                assert (await submit(data,['第一空','第二空']))['ok']
                assert await study.locator('textarea').input_value()=='第一空'
                assert await study.locator('input').input_value()=='第二空'
                await study.evaluate('html=>document.body.innerHTML=html',FORM)
                data = await read()
                monitor.feed.rooms['test-session'].deadline=time.time()-1
                await study.locator('button').evaluate('b=>b.disabled=true')
                assert not (await submit(data,[1]))['ok']
                assert await study.evaluate('window.clicks')==2
                assert await study.locator(':checked').count()==0
                assert not (await read())['ok']
                await study.evaluate('html=>document.body.innerHTML=html',FORM)
                await monitor.tick(study)
                await expect(desk.locator('#live-countdown-time')).to_have_text('00:00')
                await desk.locator('#live-read').click()
                await desk.locator('#live-fields input').first.check()
                await desk.locator('#live-confirm').click()
                await expect(desk.locator('#live-confirm')).to_have_text('确认延时提交')
                await desk.locator('#live-confirm').click()
                await expect(desk.locator('#live-quiz-status')).to_contain_text('延时提交成功')
                assert await study.evaluate('window.clicks')==3
                await study.evaluate('html=>document.body.innerHTML=html',FORM.replace('<h2>', '<span class="status">已截止</span><h2>'))
                assert not (await read())['ok']
                await study.locator('button').evaluate("b=>b.innerText='补交答案'")
                data = await read()
                assert data['question']['mode']=='late'
                await study.locator('button').evaluate("b=>b.setAttribute('aria-disabled','true')")
                assert not (await submit(data,[1]))['ok']
                assert await study.evaluate('window.clicks')==3
                assert not errors
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                await monitor.close()
                child.close()
                dog.live_pipe.close()
                await browser.close()

    asyncio.run(scenario())
