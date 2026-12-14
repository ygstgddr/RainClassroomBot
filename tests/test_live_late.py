"""Late submission ported from course_helper. Offline: every request is answered here."""
import asyncio
import json
import time

from playwright.async_api import async_playwright

from browser import live_late
from browser.live_classroom import LiveClassroom, _Room
from browser.live_interaction import ClassroomActions
from core import live_auto
from core.live_monitor import LiveMonitor
from gui import live_panel
from tests.test_live_panel import ready

ORIGIN = 'https://www.yuketang.cn'
LESSON = '/lesson/fullscreen/v3/test-session'
PROBLEM = {'problemId': 'demo', 'problemType': 1, 'body': '<p>选出偶数</p>',
           'options': [{'key': 'A', 'value': '2'}, {'key': 'B', 'value': '3'}]}
CLOSED = """<section class="problem" data-problem-id="demo"><span class="status">已截止</span>
<h2>选出偶数</h2><label><input type="radio" name="q">2</label>
<label><input type="radio" name="q">3</label><button disabled>提交答案</button></section>"""


def room_with_problem():
    room = _Room('test-session')
    room.problems['demo'] = {'id': 'demo', 'type': 1, 'options': (('A', '2'), ('B', '3')),
                             'blanks': 0, 'body': '<p>选出偶数</p>'}
    return room


def question_card():
    return {'type': 'single', 'title': '选出偶数', 'labels': ['A. 2', 'B. 3'],
            'multiline': False, 'problem': 'demo', 'mode': 'late', 'media': False}


def test_payload_matches_the_reference_submission():
    assert live_late.build_payload('demo', 1, ['A'], 1700000000000) == {
        'problems': [{'problemId': 'demo', 'dt': 1700000000000, 'problemType': 1,
                      'result': ['A'], 'retry_times': None}]}
    assert live_late.build_payload('demo', 1, ['A'], 1700000000000, retry=False) == {
        'problemId': 'demo', 'dt': 1700000000000, 'problemType': 1, 'result': ['A']}
    meta = {'id': 'demo', 'type': 2, 'options': (('A', '2'), ('B', '3')), 'blanks': 0, 'body': '<p>题</p>'}
    assert live_late.option_keys(meta, 2) == ['A', 'B']
    assert live_late.option_keys(meta, 3) == []
    assert live_late.result_for(1, [1], ['A', 'B']) == ['B']
    assert live_late.result_for(2, [0, 1], ['A', 'B']) == ['A', 'B']
    assert live_late.result_for(4, ['第一空', '第二空'], []) == ['第一空', '第二空']
    assert live_late.result_for(5, ['说明理由'], []) == {
        'content': '说明理由', 'pics': [{'pic': '', 'thumb': ''}], 'videos': []}
    for bad in ([], [3], ['x']):
        try:
            live_late.result_for(1, bad, ['A', 'B'])
        except ValueError:
            continue
        raise AssertionError(bad)


def test_question_is_readable_after_the_page_stops_showing_the_form():
    meta = {'id': 'demo', 'type': 1, 'options': (('A', '2'), ('B', '3')), 'blanks': 0,
            'body': '<p>选出&nbsp;偶数</p>'}
    question = live_late.question_from_problem(meta)
    assert (question['type'], question['title'], question['labels']) == (
        'single', '选出 偶数', ['A. 2', 'B. 3'])
    assert question['problem'] == 'demo' and question['mode'] == 'late'
    blank = live_late.question_from_problem({'id': 'b', 'type': 4, 'blanks': 2, 'body': '填空'})
    assert (blank['type'], blank['labels'], blank['multiline']) == (
        'text', ['第 1 空', '第 2 空'], False)
    assert live_late.question_from_problem({'id': 'c', 'type': 5, 'body': '简答'})['multiline'] is True
    assert live_late.question_from_problem({'id': 'd', 'type': 1, 'body': '无选项'}) is None


def test_late_submit_uses_the_page_and_posts_the_problem_time_once():
    now = int(time.time() * 1000)
    posted = []

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge')
            page = await browser.new_page()

            async def serve(route):
                url = route.request.url
                if url == ORIGIN + LESSON:
                    return await route.fulfill(content_type='text/html',
                                               body='<!doctype html><meta charset="utf-8">' + CLOSED)
                if url == ORIGIN + '/v2/web':
                    return await route.fulfill(content_type='text/html',
                                               body='<!doctype html><meta charset="utf-8">')
                if url.endswith(live_late.RETRY_PATH):
                    posted.append(json.loads(route.request.post_data))
                    return await route.fulfill(json={'code': 0, 'msg': 'success', 'data': None})
                return await route.fulfill(status=404, body='')

            await page.route('**/*', serve)
            await page.goto(ORIGIN + LESSON)
            room = room_with_problem()
            room.consume(json.dumps({'op': 'unlockproblem', 'problem': {'prob': 'demo', 'limit': 30, 'dt': now}}))
            actions = ClassroomActions()
            try:
                reply = await actions.late_submit(page, room, question_card(), [0])
                assert reply['ok'], reply
                assert reply['message'] == '接口已接受延时提交。'
                assert posted == [{'problems': [{'problemId': 'demo', 'dt': room.problem_dt,
                                                 'problemType': 1, 'result': ['A'],
                                                 'retry_times': None}]}]
                assert room.problem_dt == now
                # An answer must never be replayed for the same problem.
                assert not (await actions.late_submit(page, room, question_card(), [0]))['ok']
                await page.goto(ORIGIN + '/v2/web')
                other = room_with_problem()
                other.consume(json.dumps({'op': 'unlockproblem', 'problem': {'prob': 'demo', 'limit': 30,
                                                                            'dt': now + 60000}}))
                assert (await actions.late_submit(page, other, question_card(), [0]))['stale']
                assert len(posted) == 1
            finally:
                await browser.close()

    asyncio.run(scenario())


def test_late_submit_falls_back_when_the_retry_route_is_unknown():
    now = int(time.time() * 1000)
    posted = []

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge')
            page = await browser.new_page()

            async def serve(route):
                url = route.request.url
                if url == ORIGIN + LESSON:
                    return await route.fulfill(content_type='text/html',
                                               body='<!doctype html><meta charset="utf-8">' + CLOSED)
                if url.endswith(live_late.RETRY_PATH):
                    posted.append(('retry', json.loads(route.request.post_data)))
                    return await route.fulfill(status=404, body='')
                if url.endswith(live_late.ANSWER_PATH):
                    posted.append(('answer', json.loads(route.request.post_data)))
                    return await route.fulfill(json={'code': 0, 'msg': 'success'})
                return await route.fulfill(status=404, body='')

            await page.route('**/*', serve)
            await page.goto(ORIGIN + LESSON)
            room = room_with_problem()
            room.consume(json.dumps({'op': 'unlockproblem', 'problem': {'prob': 'demo', 'limit': 30, 'dt': now}}))
            try:
                reply = await ClassroomActions().late_submit(page, room, question_card(), [1])
                assert reply['ok'], reply
                assert [name for name, _ in posted] == ['retry', 'answer']
                assert posted[1][1] == {'problemId': 'demo', 'dt': room.problem_dt,
                                        'problemType': 1, 'result': ['B']}
            finally:
                await browser.close()

    asyncio.run(scenario())


def test_a_rejected_late_answer_is_reported_not_hidden():
    now = int(time.time() * 1000)

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge')
            page = await browser.new_page()

            async def serve(route):
                if route.request.url == ORIGIN + LESSON:
                    return await route.fulfill(content_type='text/html',
                                               body='<!doctype html><meta charset="utf-8">' + CLOSED)
                return await route.fulfill(json={'code': 500, 'msg': '答题已结束'})

            await page.route('**/*', serve)
            await page.goto(ORIGIN + LESSON)
            room = room_with_problem()
            room.consume(json.dumps({'op': 'unlockproblem', 'problem': {'prob': 'demo', 'limit': 30, 'dt': now}}))
            try:
                reply = await ClassroomActions().late_submit(page, room, question_card(), [0])
                assert not reply['ok']
                assert '接口未接受延时提交' in reply['message'] and '答题已结束' in reply['message']
            finally:
                await browser.close()

    asyncio.run(scenario())


def test_closed_page_is_answered_from_lesson_data_and_submitted_late(tmp_path, monkeypatch):
    ui = ready(tmp_path)
    ui.live._notify = lambda *_: None
    ui.embedded_browser.layout = lambda *_: None
    for module in (live_panel, live_auto):
        monkeypatch.setattr(module, 'load_key', lambda root: 'demo-only-key')
    monkeypatch.setattr(live_auto, '_request_json', lambda *a, **kw: {'answers': [1]})
    monitor = LiveMonitor(ui.store, dict(base_url=ORIGIN, login_session='login-1',
                                         credential_root=str(tmp_path)))
    auto = live_auto.AutoQuiz(monitor)
    posted = []

    async def serve(route):
        url = route.request.url
        if url == ORIGIN + LESSON:
            return await route.fulfill(content_type='text/html', body='<!doctype html><meta charset="utf-8">'
                                       + CLOSED)
        if url.startswith(ORIGIN + '/api/v3/lesson/presentation/fetch'):
            return await route.fulfill(json={'code': 0, 'data': {'slides': [
                {'index': 1, 'problem': PROBLEM}]}})
        if url.endswith(live_late.RETRY_PATH):
            posted.append(json.loads(route.request.post_data))
            return await route.fulfill(json={'code': 0, 'msg': 'success'})
        return await route.fulfill(json={'code': 0, 'data': {'onLessonClassrooms': [
            dict(lessonId='test-session', role=3, courseName='数学', classroomName='一班')]}})

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge')
            page = await browser.new_page()
            await page.route('**/*', serve)
            try:
                await page.goto(ORIGIN + LESSON)
                await monitor.tick(page)
                await page.evaluate("fetch('/api/v3/lesson/presentation/fetch?presentation_id=deck')")
                room = monitor.feed.rooms['test-session']
                for _ in range(40):
                    await monitor.tick(page)
                    if room.problems:
                        break
                    await asyncio.sleep(.1)
                assert room.problems['demo']['type'] == 1
                when = time.time() - 60
                room.consume(json.dumps({'op': 'unlockproblem',
                                         'problem': {'prob': 'demo', 'limit': 30, 'dt': int(when * 1000)}}))
                assert room.deadline < time.time()
                scope = monitor.scope
                assert ui.action('live_auto', dict(scope=scope, lesson='test-session', enabled=True))['ok']
                await auto.tick(page)
                assert auto.job
                await asyncio.wait_for(asyncio.shield(auto.job), 15)
                assert posted == [{'problems': [{'problemId': 'demo', 'dt': room.problem_dt,
                                                 'problemType': 1, 'result': ['A'],
                                                 'retry_times': None}]}]
                assert auto.status['history'][0]['message'] == '接口已接受延时提交。'
                assert ui.snapshot()['live']['auto']['history'][0]['message'] == '接口已接受延时提交。'
            finally:
                await auto.cancel()
                await monitor.close()
                await browser.close()

    asyncio.run(scenario())
