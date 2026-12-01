"""Offline execution proof: no credentials, provider calls or real assignments."""
import asyncio
from contextlib import contextmanager
import json
from threading import RLock
from types import SimpleNamespace

from playwright.async_api import async_playwright
from playwright.sync_api import sync_playwright
import pytest

from browser.agent_browser import AgentBrowser
from browser.assessment_page import question_script, fill_script, verify_fill_script
from core import assessment_agent
from gui.assessment_tools import BrowserAgentTools
from gui import assessment_panel, assessment_tools


def test_model_must_try_tools_before_finishing_an_execution(monkeypatch):
    calls = []
    def response(_key, payload):
        calls.append(list(payload['input']))
        if len(calls) == 1:
            return [{'type': 'message', 'content': [{'type': 'output_text', 'text': '答案是 2。'}]}]
        if len(calls) == 2:
            return [{'type': 'function_call', 'call_id': 'read-1', 'name': 'read_questions',
                     'arguments': '{"start":0}'}]
        return [{'type': 'message', 'content': [{'type': 'output_text', 'text': '完成读取。'}]}]
    monkeypatch.setattr(assessment_agent, '_request_response', response)
    used = []
    result = assessment_agent.run_agent('fake-key', [{'role':'user', 'content':'执行模拟任务'}],
        model='deepseek-flash', effort='high', web_search=False,
        tools=[{'type':'function', 'name':'read_questions'}],
        execute=lambda name, args: used.append((name, args)) or {'questions':[]},
        cancelled=lambda:False, completion_hint=lambda: '请实际读取题页。' if not used else None)
    assert used == [('read_questions', {'start': 0})]
    assert len(calls) == 3 and result['text'] == '完成读取。'


def test_finish_leaves_all_reviewed_answers_for_manual_submission(monkeypatch):
    questions = [dict(id='1', kind='single', stem='1+1?', issues=[], options=[dict(id='1', text='2')])]
    class Browser:
        navigation_revision = 1
        submissions = 0
        def read_assessment_page(self): return questions, [], 1
        def revalidate_assessment_page(self, _capture): pass
        def fill_assessment_answers(self, _capture, answers, **kwargs):
            return {'filled': list(answers), 'errors': {}}
        def submit_assessment_answers(self, _capture, _answers, **kwargs):
            self.submissions += 1
            self.navigation_revision += 1  # The real site navigates to /cover/id.
            return {'state':'submitted', 'message':'提交成功'}
    monkeypatch.setattr(assessment_tools, 'review_questions', lambda *a, **kw: [
        {'id':'1', 'status':'reviewed', 'answer':'1'}])
    browser = Browser()
    agent = BrowserAgentTools(browser, 'fake', fill=True, cancelled=lambda:False, on_event=lambda _:None)
    assert agent.execute('submit_checked_answers', {}).get('error')
    assert not browser.submissions
    agent.execute('read_questions', {'start':0})
    agent.execute('fill_reviewed_answers', {'answers':[{'id':'1', 'answer':'1'}]})
    assert agent.finish()['submission']['state'] == 'awaiting_review'
    assert agent.finish()['submission']['state'] == 'awaiting_review'
    assert 'submit_checked_answers' not in {t['name'] for t in agent.specs()}
    assert agent.execute('submit_checked_answers', {}).get('error')
    assert not browser.submissions and not agent.stopped()
    readonly = BrowserAgentTools(browser, 'fake', fill=False, cancelled=lambda:False, on_event=lambda _:None)
    assert 'submit_checked_answers' not in {t['name'] for t in readonly.specs()}
    assert readonly.execute('submit_checked_answers', {}).get('error')


def test_disputes_are_not_resampled_and_defer_blocks_finish(monkeypatch):
    questions = [dict(id='1', kind='single', stem='Question', issues=[],
                      options=[dict(id='1', text='Choice')])]
    reviews = []
    class Browser:
        navigation_revision = 1
        def read_assessment_page(self): return questions, [], 1
        def revalidate_assessment_page(self, _capture): pass
        def submit_assessment_answers(self, *args, **kwargs):
            raise AssertionError('A disputed or deferred task must never submit')
    def review(rows, *args, **kwargs):
        reviews.append(rows)
        return [{'id':'1', 'status':'withheld', 'answer':None, 'reason':'Disagreement'}]
    monkeypatch.setattr(assessment_tools, 'review_questions', review)
    agent = BrowserAgentTools(Browser(), 'fake', fill=True, cancelled=lambda:False, on_event=lambda _:None)
    agent.execute('read_questions', {'start':0})
    for _ in range(3):
        assert agent.execute('fill_reviewed_answers', {'answers':[{'id':'1','answer':'1'}]})['withheld'] == ['1']
    assert len(reviews) == 1
    assert agent.finish()['submission']['state'] == 'blocked'
    agent.execute('defer_task', {'reason':'Unresolved ambiguity'})
    assert agent.finish()['submission']['message'] == 'Unresolved ambiguity'


def test_adjudication_requires_source_evidence_and_valid_answer(monkeypatch):
    from core import assessment_model
    import pytest
    question = dict(id='1', kind='single', stem='Question', issues=[],
                    material='The evidence comes directly from this reading passage.',
                    options=[dict(id='1', text='Choice')])
    calls = []
    def response(*args, **kwargs):
        calls.append(kwargs)
        return {'answer':'1', 'confidence':'high', 'reason':'Supported by the passage'}
    monkeypatch.setattr(assessment_model, '_request_json', response)
    with pytest.raises(assessment_model.AssessmentModelError):
        assessment_model.resolve_conflict(question, '1', 'This quote does not exist in the passage.', 'fake')
    assert not calls
    result = assessment_model.resolve_conflict(question, '1', 'The evidence comes directly from this reading passage.', 'fake')
    assert result['status'] == 'reviewed'
    assert calls[0]['model'] == 'deepseek-v4-pro'


def test_user_can_edit_after_fill_and_no_submission_in_edge():
    async def scenario():
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            page = await browser.new_page()
            sent = []
            html = '''<meta charset="utf-8"><form onsubmit="event.preventDefault(); window.clicks++; document.querySelector('dialog').showModal()">
              <fieldset><legend>1+1?</legend><label><input type=radio name=q>2</label><label><input type=radio name=q>3</label></fieldset>
              <fieldset><legend>选择偶数</legend><label><input type=checkbox>2</label><label><input type=checkbox>4</label></fieldset>
              <fieldset><legend>填写数字</legend><textarea></textarea></fieldset>
              <button type=submit>交卷</button></form>
              <dialog><p>确认交卷？</p><button onclick="confirmSubmit()">确定</button></dialog>
              <script>window.clicks=0;window.confirms=0;
              async function confirmSubmit(){window.confirms++;document.querySelector('dialog').close();
                const r=await fetch('/save',{method:'POST'});if(r.ok){
                  const s=document.createElement('div');s.setAttribute('role','status');s.textContent='提交成功';document.body.append(s)}}
              </script>'''
            async def route(request):
                if request.request.method == 'POST':
                    sent.append(request.request.url)
                    await request.fulfill(status=200, body='{}')
                else:
                    await request.fulfill(content_type='text/html', body=html)
            await page.route('https://study.test/**', route)
            try:
                await page.goto('https://study.test/fixture')
                expected = await page.evaluate(question_script('https://study.test'))
                answers = {'1':'1','2':['1','2'],'3':'2'}
                result = await page.evaluate(fill_script('https://study.test', '_rain_assessment_v1', None, expected, answers))
                verified = await page.evaluate(verify_fill_script('https://study.test', '_rain_assessment_v1', None, expected, answers))
                assert verified['filled'] == ['1','2','3'] and not result['errors']
                assert not sent and await page.evaluate('[clicks,confirms]') == [0,0]
                await page.locator('textarea').fill('my edit')
                verified = await page.evaluate(verify_fill_script('https://study.test', '_rain_assessment_v1', None, expected, answers))
                assert verified['filled'] == ['1','2'] and not sent
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_review_receipt_locates_and_retries_only_its_original_question(monkeypatch):
    source = 'https://study.test/fixture'
    options = dict(model='deepseek-v4-pro', effort='high', web_search=False)
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge', headless=True) as edge:
        page = edge.new_page(viewport={'width': 800, 'height': 600})
        page.route(source, lambda route: route.fulfill(content_type='text/html', body='''
            <meta charset="utf-8"><style>fieldset {margin-bottom: 480px}</style>
            <form onsubmit="window.submitted = true; event.preventDefault()">
              <fieldset><legend>第一题</legend><textarea></textarea></fieldset>
              <fieldset><legend>第二题</legend><textarea></textarea></fieldset>
              <fieldset><legend>第三题</legend><textarea readonly></textarea></fieldset>
              <fieldset><legend>第四题</legend><textarea></textarea></fieldset>
              <fieldset><legend>第五题</legend><textarea>手填内容</textarea></fieldset>
              <fieldset><legend>第六题 &#57344;</legend><textarea></textarea></fieldset>
              <button type="submit">交卷</button>
            </form>
        '''))
        page.goto(source)
        fields = page.locator('textarea')

        class Embedded:
            navigation_revision = 1
            interactive = True
            rect = (0, 0, 800, 600)

            def snapshot(self):
                return {'phase': 'ready', 'url': page.url}

            @contextmanager
            def agent_session(self, cancelled):
                # A fresh browser-tool session mirrors reattaching to WebView2.
                yield AgentBrowser(page, source, cancelled)

        embedded = Embedded()
        owner = SimpleNamespace(embedded_browser=embedded, demo=False, watchdog=True,
                                _busy=lambda: False, _alive=lambda: True, _lock=RLock(), closing=False)
        panel = assessment_panel.AssessmentPanel(owner)
        panel.key = 'fixture'
        monkeypatch.setattr(panel, '_start', lambda _operation, work, done: done(work()))
        provider_batches = []
        review_batches = []

        def review(rows, *_args, **_kwargs):
            ids = [row['id'] for row in rows]
            review_batches.append(ids)
            if ids == ['2']:
                return [dict(id='2', status='reviewed', answer='重试答案')]
            return [dict(id='1', status='reviewed', answer='第一题答案'),
                    dict(id='2', status='withheld', answer=None, reason='复核分歧'),
                    dict(id='3', status='reviewed', answer='第三题答案'),
                    dict(id='5', status='reviewed', answer='手填内容')]

        def agent(_key, _messages, *, tools, execute, **kwargs):
            if not tools:
                return {'text': '一般聊天'}
            assert kwargs['model'] == options['model'] and kwargs['effort'] == options['effort']
            batch = execute('read_questions', {'start': 0})
            ids = [row['id'] for row in batch['questions']]
            provider_batches.append(ids)
            if ids == ['2']:
                assert {tool['name'] for tool in tools} == {
                    'read_questions', 'fill_reviewed_answers', 'resolve_answer_conflict', 'defer_task'}
                assert execute('fill_reviewed_answers', {'answers': [dict(id='1', answer='不得改写')]})['error']
                proposals = [dict(id='2', answer='重试答案')]
            else:
                proposals = [dict(id=qid, answer='候选') for qid in ['1', '2', '3', '5']]
            execute('fill_reviewed_answers', {'answers': proposals})
            return {'text': '模型答复'}

        monkeypatch.setattr(assessment_tools, 'review_questions', review)
        monkeypatch.setattr(assessment_panel, 'run_agent', agent)
        panel.action('assessment_run_current', options)
        receipt = panel._review_snapshot()
        receipt_id = receipt['receipt_id']
        assert [row['status'] for row in receipt['items']] == [
            'filled', 'withheld', 'failed', 'missing', 'manual', 'manual']
        assert receipt['page_save']['state'] == 'unverified'
        assert receipt['submission']['state'] == 'blocked'
        assert receipt['items'][0]['answer_preview'] == '第一题答案'
        assert '手填内容' not in json.dumps(receipt, ensure_ascii=False)
        panel.action('assessment_chat', {**options, 'text': '普通聊天', 'read_page': False})
        assert panel._review_snapshot() == receipt

        panel.action('assessment_locate_question', {'id': '4', 'receipt_id': receipt_id})
        fourth = page.locator('fieldset').nth(3).get_by_text('第四题')
        assert fourth.evaluate('el => el.getBoundingClientRect().top < innerHeight && el.getBoundingClientRect().top > 0')
        with pytest.raises(ValueError, match='回执已过期'):
            panel.action('assessment_retry_question', {'id': '2', 'receipt_id': 'old', **options})
        panel.action('assessment_retry_question', {'id': '2', 'receipt_id': receipt_id, **options})
        assert provider_batches == [['1', '2', '3', '4', '5', '6'], ['2']]
        assert review_batches == [['1', '2', '3', '5'], ['2']]
        assert fields.evaluate_all('nodes => nodes.map(el => el.value)') == [
            '第一题答案', '重试答案', '', '', '手填内容', '']
        updated = panel._review_snapshot()
        assert updated['receipt_id'] == receipt_id and updated['items'][1]['status'] == 'filled'
        assert updated['items'][1]['answer_preview'] == '重试答案'
        assert updated['items'][:1] + updated['items'][2:] == receipt['items'][:1] + receipt['items'][2:]
        assert not page.evaluate('Boolean(window.submitted)')

        # The old receipt cannot retarget a replacement node on the same URL.
        fields.nth(3).evaluate('el => el.replaceWith(el.cloneNode(true))')
        with pytest.raises(ValueError, match='控件已变化'):
            panel.action('assessment_retry_question', {'id': '4', 'receipt_id': receipt_id, **options})
        assert panel._review_snapshot()['stale']
        assert len(provider_batches) == 2


def test_single_question_retry_keeps_manual_answer_entered_during_review(monkeypatch):
    source = 'https://study.test/fixture'
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge', headless=True) as edge:
        page = edge.new_page()
        page.route(source, lambda route: route.fulfill(content_type='text/html', body='''
            <meta charset="utf-8">
            <fieldset><legend>填空</legend><textarea></textarea></fieldset>
            <script>window.edits = 0;
            document.querySelector('textarea').addEventListener('input', () => { window.edits++; });</script>
        '''))
        page.goto(source)
        browser = AgentBrowser(page, source, lambda: False)
        capture = browser.read_assessment_page()
        panel = assessment_panel.AssessmentPanel(None)

        def review(_rows, *_args, **_kwargs):
            page.locator('textarea').fill('相同答案')
            return [dict(id='1', status='reviewed', answer='相同答案')]

        def agent(_key, _messages, *, execute, **_kwargs):
            execute('read_questions', {'start': 0})
            result = execute('fill_reviewed_answers', {'answers': [dict(id='1', answer='相同答案')]})
            assert not result['filled']
            return {'text': '模型答复'}

        monkeypatch.setattr(assessment_tools, 'review_questions', review)
        monkeypatch.setattr(assessment_panel, 'run_agent', agent)
        result, _ = panel._retry_question(browser, capture, '1', 'fixture', {}, lambda: False)
        assert result['status'] == 'manual' and not result['can_retry']
        assert page.locator('textarea').input_value() == '相同答案'
        assert page.evaluate('window.edits') == 1


def test_review_preview_uses_choice_text_and_separate_multiblank_values(monkeypatch):
    source = 'https://study.test/fixture'
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge', headless=True) as edge:
        page = edge.new_page()
        page.route(source, lambda route: route.fulfill(content_type='text/html', body='''
            <meta charset="utf-8">
            <fieldset><legend>选择</legend>
              <label><input name="q" type="radio">选项甲</label>
              <label><input name="q" type="radio">选项乙</label>
            </fieldset>
            <div data-question-id="blank">
              <div data-question-stem>区域<input type="text">点位<input type="text"></div>
            </div>
        '''))
        page.goto(source)
        browser = AgentBrowser(page, source, lambda: False)
        tools = BrowserAgentTools(browser, 'fixture', fill=True, cancelled=lambda: False, on_event=lambda _: None)
        tools.execute('read_questions', {'start': 0})
        answers = {'1': '2', '2': '第一个空', '3': '第二个空'}
        monkeypatch.setattr(assessment_tools, 'review_questions', lambda rows, *_a, **_kw: [
            dict(id=row['id'], status='reviewed', answer=answers[row['id']]) for row in rows])
        tools.execute('fill_reviewed_answers', {'answers': [dict(id=qid, answer=answer) for qid, answer in answers.items()]})
        embedded = SimpleNamespace(navigation_revision=1)
        panel = assessment_panel.AssessmentPanel(SimpleNamespace(embedded_browser=embedded, _lock=RLock()))
        panel._publish_review(browser, tools, tools.finish(), embedded, 1, lambda: False)
        items = panel._review_snapshot()['items']
        assert [item['answer_preview'] for item in items] == ['选项乙', '第一个空', '第二个空']
        assert all(item['status'] == 'filled' for item in items)
        assert '第 1 / 2 空' in items[1]['stem'] and '第 2 / 2 空' in items[2]['stem']

        page.locator('input[type=text]').first.fill('用户改写')
        panel._publish_review(browser, tools, tools.finish(), embedded, 1, lambda: False)
        edited = panel._review_snapshot()['items'][1]
        assert edited['status'] == 'manual' and 'answer_preview' not in edited


@pytest.mark.parametrize('announcement,confirmed', [
    ('page', True), ('preexisting', False), ('other-question', False),
    ('autosave-copy', False), ('unverified-write', False),
])
def test_current_page_save_requires_new_page_feedback_from_a_verified_write(announcement, confirmed):
    source = 'https://study.test/fixture'
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge', headless=True) as edge:
        page = edge.new_page()
        page.route(source, lambda route: route.fulfill(content_type='text/html', body='''
            <meta charset="utf-8">
            <fieldset id="q1"><legend>作答</legend><textarea></textarea></fieldset>
            <fieldset id="q2"><legend>其它题</legend><textarea></textarea></fieldset>
        '''))
        page.goto(source)
        page.evaluate('''announcement => {
          const notify = (scope, text) => {
            const toast = document.createElement('div');
            toast.setAttribute('role', 'status');
            toast.textContent = text;
            scope.append(toast);
          };
          const input = document.querySelector('#q1 textarea');
          if (announcement === 'preexisting') notify(document.body, '答案保存成功');
          input.addEventListener('input', () => {
            if (announcement === 'preexisting') return;
            const scope = announcement === 'other-question' ? document.querySelector('#q2') : document.body;
            notify(scope, announcement === 'autosave-copy' ? '答案将自动保存' : '答案保存成功');
            if (announcement === 'unverified-write') input.value = '';
          });
        }''', announcement)
        browser = AgentBrowser(page, source, lambda: False)
        capture = browser.read_assessment_page()
        result = browser.fill_assessment_answers(capture, {'1': '答案'}, cancelled=lambda: False)
        assert ('page_save' in result) == confirmed
        if confirmed:
            assert result['page_save'] == {'state': 'confirmed', 'message': '答案保存成功'}
            assert result['filled'] == ['1']
