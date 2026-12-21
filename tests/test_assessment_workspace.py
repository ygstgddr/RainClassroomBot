import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright
from playwright.async_api import async_playwright

from browser import assessment_ocr
from browser.agent_browser import AgentBrowser
from browser.edge_manager import EdgeManager
from browser.open_work import open_chat
from core.errors import AdaptationRequired
from core.store import Store
from task.assessment_scan import open_assessment
from gui.assessment_panel import AssessmentPanel
from gui.assessment_tools import BrowserAgentTools


SITE = 'https://www.yuketang.cn'
FRAME = '/v2/web/iframe-exercise/11/22'
WORKSPACE = '/ai-workspace/lms-graph/11/exercise/22'


def test_ordinary_exercise_opens_in_workspace_and_waits_for_editor():
    async def run():
        async with async_playwright() as engine:
            edge = await engine.chromium.launch(channel='msedge')
            try:
                b = EdgeManager({'base_url': SITE})
                b.page = await edge.new_page()
                bodies = {
                    WORKSPACE: f'<iframe src="{FRAME}"></iframe>',
                    FRAME: """<div class=container-problem><div class=subject-item>
                        <div class=item-body><div class=problem-body>请说明</div>
                        <div class=edui-editor-iframeholder><iframe></iframe></div></div></div></div>
                        <script>setTimeout(()=>document.querySelector('iframe').contentDocument.body.contentEditable=true,350)</script>"""
                }
                await b.page.route('**/*', lambda r: r.fulfill(
                    content_type='text/html; charset=utf-8', body=bodies[r.request.url[len(SITE):]]))
                task = dict(kind='homework', leaf_type=6, classroom_id='11', leaf_id='22', title='普通作业')
                await b.open_task(task, entry_allowed=lambda: True)
                assert b.page.url == SITE + WORKSPACE
                assert await b.start_assessment(task, SITE+'/course', lambda: True)
                assert await b.page.frames[-1].evaluate('document.body.isContentEditable')
                assert await asyncio.wait_for(open_chat(b.page, b.page.url, SITE, lambda: False), 2) is None
                with pytest.raises(AdaptationRequired):
                    await b.start_assessment(dict(task, leaf_id='33'), SITE+'/course', lambda: True)
            finally:
                await edge.close()
    asyncio.run(run())


def test_open_work_unmarked_catalog_and_wrong_task():
    async def run():
        async with async_playwright() as engine, await engine.chromium.launch(channel='msedge') as edge:
            b = EdgeManager({'base_url': SITE})
            b.page = await edge.new_page()
            wrapper = '/v2/web/cloud/student/exercise/openWorkAgent/11/22/33'
            inner = '/ai-workspace/open-work-agent'
            bodies = {
                WORKSPACE: f'<iframe src="{FRAME}"></iframe>',
                FRAME: '<div class="open-work-problem-body">说明</div><div class="agent-card">'
                       f'<div class="agent-actions"><button onclick="location.href=\'{wrapper}\'">去对话</button></div></div>',
                wrapper: f'<iframe src="{inner}"></iframe>',
                inner: '<div class="open-work-view-action">问答</div>'}
            await b.page.route('**/*', lambda r: r.fulfill(
                content_type='text/html; charset=utf-8', body=bodies[r.request.url[len(SITE):]]))
            task = dict(kind='homework', leaf_type=6, classroom_id='11', leaf_id='22', title='对话')
            await b.open_task(task, entry_allowed=lambda: True)
            await b.page.frame_locator('iframe').get_by_text('去对话').wait_for(timeout=3000)
            with pytest.raises(AdaptationRequired):
                await b.start_assessment(dict(task, open_work=True, leaf_id='33'), SITE, lambda: True)
            assert b.page.frames[-1].url == SITE + FRAME
            assert await b.start_assessment(task, SITE, lambda: True)
            assert b.page.frames[-1].url == SITE + inner
    asyncio.run(run())


def test_stale_completed_entry_leaves_inventory_without_opening(tmp_path):
    store = Store(tmp_path)
    store.set('desired', 'assessment_open')
    store.set('assessment_inventory', {'account':'u', 'tasks':[dict(id='11:22', state='manual')]})
    store.set('assessment_entry', dict(account='u', task_id='11:22', phase='queued', start_authorized=True))
    class Adapter:
        async def account(self):
            return {'id':'u'}

        async def scan_course(self, course, *, assessments_only):
            return [dict(leaf_id='22', state='completed')]
    asyncio.run(open_assessment(Adapter(), None, store))
    assert '已完成' in store.get('assessment_entry')['message']
    assert store.get('assessment_inventory')['tasks'][0]['state'] == 'completed'


def test_exercise_reader_and_bound_controls_in_edge(monkeypatch):
    html = """<meta charset="utf-8"><style>body{font:18px sans-serif}input[type=text]{width:40px}</style>
        <aside class="subject-item J_order">1</aside>
        <main class="container-problem">
          <div class="subject-item"><div class="item-body">
            <div class="problem-body"><span class="xuetangx-com-encrypted-font">乱字</span></div>
            <label><input type=radio name=q><span class="xuetangx-com-encrypted-font">乱甲</span></label>
            <label><input type=radio name=q><span class="xuetangx-com-encrypted-font">乱乙</span></label>
          </div></div>
          <div class="subject-item"><div class="item-body"><div class="problem-body">多选</div>
            <label><input type=checkbox>甲</label><label><input type=checkbox>乙</label>
          </div></div>
          <div class="subject-item"><div class="item-body"><div class="problem-body">
            <span class="xuetangx-com-encrypted-font">乱一</span><input type=text>
            <span class="xuetangx-com-encrypted-font">乱二</span><input type=text>
          </div></div></div>
          <div class="subject-item"><div class="item-body"><div class="problem-body">判断</div>
            <label><input type=radio name=j>对</label><label><input type=radio name=j>错</label>
          </div></div>
          <div class="subject-item"><div class="item-body"><div class="subject-answer-container">
            <div class="problem-body">论述题</div><div class="edui-editor-iframeholder">
              <iframe srcdoc='<body contenteditable="true"></body>'></iframe>
            </div>
          </div></div></div>
        </main><button onclick="window.sent=true">提交</button>"""
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge') as edge:
        page = edge.new_page()
        page.route('**/*', lambda r: r.fulfill(content_type='text/html; charset=utf-8',
            body=html if r.request.url.endswith(FRAME) else f'<iframe width="800" height="600" src="{FRAME}"></iframe>'))
        page.goto(SITE + WORKSPACE)
        agent = AgentBrowser(page, SITE, lambda: False)
        tool = BrowserAgentTools(agent, '', fill=False, cancelled=lambda: False, on_event=lambda _: None)
        paths = []
        def recognize(files):
            paths.extend(files)
            assert len(files) == 5 and all(path.is_file() for path in files)
            return ['选 择 题', '选 项 甲', '选 项 乙', '第 一 空', '第 二 空']
        monkeypatch.setattr(assessment_ocr, 'recognize', recognize)
        result = tool.execute('read_questions', {'start': 0})
        assert result['total'] == 6 and '乱' not in str(result)
        assert paths and not any(path.exists() for path in paths)
        q = result['questions']
        assert [x['kind'] for x in q] == ['single','multiple','text','text','single','text']
        assert q[0]['stem'] == '选择题' and q[0]['options'][1]['text'] == '选项乙'
        assert '第一空【空1】第二空【空2】' in q[2]['stem'] and '第 2 / 2 空' in q[3]['stem']
        assert q[-1]['response_mode'] == 'written'
        assert not any(s['occupied'] for s in agent.assessment_question_states(tool.capture).values())
        answers = {'1':'2', '2':['1','2'], '3':'a', '4':'b', '5':'1', '6':'正文'}
        filled = agent.fill_assessment_answers(tool.capture, answers, cancelled=lambda: False)
        assert set(filled['filled']) == set(answers)
        assert agent.verify_assessment_answers(tool.capture, answers) == set(answers)
        assert not page.frames[1].evaluate('window.sent')
        page.frames[1].locator('.problem-body').first.evaluate('el=>el.innerText="替换题目"')
        with pytest.raises(ValueError, match='变化'):
            agent.revalidate_assessment_page(tool.capture)
        monkeypatch.setattr(assessment_ocr, 'recognize', lambda _: [])
        unreadable, _, _ = agent.read_assessment_page()
        assert unreadable[0]['issues'] and '乱甲' not in str(unreadable)


def test_local_preview_is_not_sent_to_chat(monkeypatch):
    questions = [{'id': '1', 'kind': 'single', 'stem': '本地专属内容',
                  'options': [{'id':'1','text':'选项文字'}], 'issues':[]}]
    reader = SimpleNamespace(read_assessment_page=lambda: (questions, [], 1))
    embedded = SimpleNamespace(agent_session=lambda _: nullcontext(reader))
    owner = SimpleNamespace(embedded_browser=embedded, demo=False, watchdog=True,
                            _busy=lambda: False, _alive=lambda: True, closing=False)
    panel = AssessmentPanel(owner)
    monkeypatch.setattr(panel, '_start', lambda op, work, done: done(work()))
    panel.action('assessment_preview', {})
    assert '选项文字' in panel.history[-1]['text']
    sent = []
    monkeypatch.setattr('gui.assessment_panel.run_agent',
                        lambda key, messages, **kwargs: sent.extend(messages) or {'text':'ok'})
    panel.key = 'test'
    panel.action('assessment_chat', dict(text='普通聊天', read_page=False,
                                        model='deepseek-flash', effort='high', web_search=False))
    assert sent and '本地专属内容' not in str(sent)
