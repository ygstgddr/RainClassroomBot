"""No live network or account. Smoke-test a hidden desk and an active Edge page."""
import asyncio
import io
import json
import threading
import time

from playwright.async_api import async_playwright, expect
import pytest

from core import live_auto, assessment_model
from core.live_monitor import LiveMonitor
from gui import live_panel
from gui import live_ocr
from gui.web_assets import load_document
from tests.test_live_interaction import FORM, LESSON, ORIGIN
from tests.test_live_panel import ready


def key_stub(monkeypatch):
    for mod in (live_panel, live_auto):
        monkeypatch.setattr(mod, 'load_key', lambda root: 'demo-only-key')


@pytest.mark.parametrize('answers', [[], [True], [0], ['1'], [1, 2], [4]])
def test_invalid_or_uncertain_output_does_not_submit(monkeypatch, answers):
    key_stub(monkeypatch)
    monkeypatch.setattr(live_auto, '_request_json', lambda *a, **kw: {'answers': answers})
    with pytest.raises(ValueError):
        live_auto.solve(None, '测试', dict(type='single', title='请单选', labels=['一','二','三']))


def test_background_auto_in_edge(tmp_path, monkeypatch):
    ui = ready(tmp_path)
    ui.live._notify = lambda *_: None
    ui.embedded_browser.layout = lambda *_: None
    monitor = LiveMonitor(ui.store, dict(base_url=ORIGIN, login_session='login-1',credential_root=str(tmp_path)))
    auto = live_auto.AutoQuiz(monitor)
    calls, waiting, release = [], threading.Event(), threading.Event()
    key_stub(monkeypatch)
    def transport(request, *, timeout):
        data = json.loads(request.data)
        assert request.full_url == assessment_model.API_URL
        assert data['model'] == 'deepseek-flash' and data['reasoning_effort']=='high'
        assert 'demo-only-key' not in str(data)
        material = json.loads(data['messages'][1]['content'])
        calls.append(material)
        if '等候' in material['题干']:
            waiting.set()
            release.wait(5)
        values = ['第一空', '第二空'] if material['题型']=='text' else [1,3]
        choice = {'finish_reason':'stop','message':{'content':json.dumps({'answers':values})}}
        response = io.BytesIO(json.dumps({'choices':[choice]}).encode())
        response.headers = {}
        return response
    monkeypatch.setattr(assessment_model._OPENER,'open', transport)
    monkeypatch.setattr(assessment_model,'record_usage', lambda _: None)

    async def route(req):
        if req.request.url == ORIGIN + LESSON:
            return await req.fulfill(content_type='text/html',body='<!doctype html><meta charset=utf-8>'
                '<script>window.clicks=0</script>'+FORM)
        return await req.fulfill(json={'code':0,'data':{'onLessonClassrooms':[
            dict(lessonId='test-session',role=3,courseName='数学', classroomName='一班')]}})

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge')
            page = await browser.new_page()
            desk = await browser.new_page()
            desk.set_default_timeout(6000)
            await page.route('**/*', route)
            await page.goto(ORIGIN+LESSON)
            await monitor.tick(page)
            async def attempt():
                await auto.tick(page)
                if auto.job:
                    await asyncio.wait_for(asyncio.shield(auto.job), 7)
            try:
                await desk.expose_function('testSnapshot', ui.snapshot)
                await desk.expose_function('testAction', ui.action)
                setup = '<script>window.pywebview={api:{snapshot:testSnapshot,action:testAction}};</script>'
                await desk.set_content(load_document().replace('<head>', '<head>'+setup, 1))
                await desk.locator('.navigation [data-page=live]').click()
                await expect(desk.locator('#live-auto')).to_be_enabled()
                assert not await desk.locator('[data-action="live_scan"]').count()
                await desk.locator('#live-auto').check()
                await expect(desk.locator('#live-auto')).to_be_checked()
                await expect(desk.locator('#live-auto-status')).to_be_visible()
                await desk.close()  # No render loop / JS polling for any subsequent question.
                await attempt()
                await attempt()
                assert await page.evaluate('window.clicks') == 1, (auto.status, calls)
                assert len(calls)==1 and calls[0]['课程']=='数学'
                assert ui.snapshot()['live']['auto']['history'][0]['message']=='官方页面已显示提交成功。'
                await page.evaluate("""()=>document.body.innerHTML='<form><legend>补充两空</legend><textarea></textarea>'+
                    '<input type=text><button type=button onclick="window.clicks++;this.innerText=\\'提交成功\\'">提交</button></form>'""")
                await attempt()
                assert await page.locator('input').input_value()=='第二空'
                assert await page.evaluate('window.clicks')==2
                await page.evaluate('html=>document.body.innerHTML=html', FORM.replace('选出偶数','等候换题'))
                await auto.tick(page)
                assert await asyncio.to_thread(waiting.wait, 3)
                await page.evaluate('html=>document.body.innerHTML=html', FORM.replace('选出偶数','已换题'))
                release.set()
                await auto.job
                assert await page.evaluate('window.clicks')==2
                assert await page.locator(':checked').count()==0
                waiting.clear()
                release.clear()
                await page.evaluate('html=>document.body.innerHTML=html', FORM.replace('选出偶数','等候关闭'))
                await auto.tick(page)
                assert await asyncio.to_thread(waiting.wait, 3)
                assert ui.action('live_auto',dict(enabled=False))['ok']
                release.set()
                await auto.job
                assert await page.evaluate('window.clicks')==2
                assert not ui.snapshot()['live']['auto']['enabled']
                config = dict(scope=monitor.scope,lesson='test-session',enabled=True)
                assert ui.action('live_auto',config)['ok']
                await page.evaluate('html=>document.body.innerHTML=html',
                    FORM.replace('选出偶数','无回执').replace("this.textContent='已提交'",''))
                await attempt()
                assert '未见成功回执' in ui.snapshot()['live']['auto']['history'][0]['message']
                await page.evaluate('html=>document.body.innerHTML=html', FORM.replace('选出偶数','无回执'))
                await attempt()
                assert await page.evaluate('window.clicks')==3
                room = monitor.feed.rooms['test-session']
                monkeypatch.setattr(live_ocr, 'recognize', lambda files: [files[0].name])
                for index in [1, 2]:
                    room.current = index
                    monitor.feed.cache[room.lesson,room.deck,index] = (dict(index=index,file=f'{index}.jpg'),None,0)
                    await page.evaluate('html=>document.body.innerHTML=html',FORM.replace('选出偶数','')
                                        .replace('data-problem-id="demo"',''))
                    await attempt()
                    assert calls[-1]['课件文字（本机识别）'] == f'{index}.jpg'
                assert await page.evaluate('window.clicks')==5
                room.question({'prob':'demo','limit':30},time.time())
                await page.evaluate("""html=>{
                    document.body.innerHTML = '<div data-problem-id="other"><button>去答题</button></div>'+
                        '<section class="problem"><button>开始考试</button><button>展开题目</button></section>';
                    const buttons = document.querySelectorAll('button');
                    buttons[0].onclick = buttons[1].onclick = ()=>window.clicks+=100;
                    buttons[2].onclick = ()=>document.body.innerHTML=html;
                }""", FORM.replace('选出偶数','展开后的随堂题'))
                await attempt()
                await attempt()
                assert await page.evaluate('window.clicks')==6
                await page.evaluate('html=>document.body.innerHTML=html',FORM.replace('选出偶数','超时题').replace('<button','<button disabled'))
                room.deadline = time.time()-1
                before = len(calls)
                await attempt()
                assert await page.evaluate('window.clicks')==6
                assert len(calls)==before
                await page.evaluate('html=>document.body.innerHTML=html', FORM.replace('选出偶数','超时题')
                                    .replace('提交答案','补交').replace('已提交','已补交'))
                await attempt()
                await attempt()
                assert await page.evaluate('window.clicks')==7
                assert len(calls)==before+1
                assert '延时提交成功' in auto.status['history'][0]['message']
                # The teacher's clock runs out during inference. Only the action button is replaced.
                for blocked in (False, True):
                    room.deadline = time.time()+30
                    waiting.clear()
                    release.clear()
                    await page.evaluate('html=>document.body.innerHTML=html',FORM.replace('选出偶数',f'等候补交{blocked}'))
                    await auto.tick(page)
                    assert await asyncio.to_thread(waiting.wait, 3)
                    room.deadline = time.time()-1
                    await auto.tick(page)
                    await page.locator('button').evaluate("""(b,blocked)=>{
                        const late=b.cloneNode(true);
                        late.textContent='延时提交';
                        late.disabled=blocked;
                        b.replaceWith(late);
                    }""",blocked)
                    release.set()
                    await auto.job
                    if blocked:
                        assert await page.evaluate('window.clicks')==8
                        assert await page.locator(':checked').count()==0
                        await page.locator('button').evaluate('b=>b.disabled=false')
                        await attempt()
                    assert '延时提交成功' in auto.status['history'][0]['message']
                assert await page.evaluate('window.clicks')==9
                assert len(calls)==before+3
                # A late button must not cause a second click after an uncertain result.
                await page.evaluate('html=>document.body.innerHTML=html', FORM.replace('选出偶数','无回执').replace('提交答案','补交'))
                await attempt()
                assert await page.evaluate('window.clicks')==9
                denied = FORM.replace('选出偶数','被拒绝的补交').replace('提交答案','补交').replace(
                    "this.textContent='已提交'", "this.textContent='补交失败'")
                await page.evaluate('html=>document.body.innerHTML=html',denied)
                await attempt()
                assert '未接受本次延时提交' in auto.status['history'][0]['message']
                await page.evaluate('html=>document.body.innerHTML=html',denied)
                await attempt()
                assert await page.evaluate('window.clicks')==10
                await page.evaluate('html=>document.body.innerHTML=html',denied.replace('demo','other').replace(
                    '被拒绝的补交','过期的旧题'))
                await attempt()
                assert len(calls)==before+4
                await page.goto(ORIGIN + '/v2/web')
                await auto.tick(page)
                assert not ui.store.get('live_auto')
            finally:
                release.set()
                await auto.cancel()
                await monitor.close()
                await browser.close()
    asyncio.run(run())
