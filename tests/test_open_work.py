import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from contextlib import asynccontextmanager

from playwright.async_api import async_playwright

from browser import open_work


def test_open_work_uses_pro_for_answer_and_review(monkeypatch):
    calls = []
    def model(key, messages, **options):
        calls.append((options, messages))
        return {'text': '{"action":"reply","text":"氨"}'}
    monkeypatch.setattr(open_work, 'run_agent', model)
    prefs = dict(model='deepseek-flash', effort='high', web_search=False)
    reply = open_work.draft_reply('微生物学', '生物固氮', '', [{'role':'tutor','text':'产物是什么？'}],
                                  'test', prefs, lambda: False)
    assert reply == ('reply', '氨')
    assert [opts['model'] for opts, _ in calls] == ['deepseek-v4-pro'] * 2
    assert 'candidate' in calls[1][1][-1]['content']
    assert prefs['model'] == 'deepseek-flash'


def test_rendered_receipt_preserves_turn_order_and_answer_content():
    before = [{'role':'tutor', 'text':'第一题'}]
    reply = {'role':'student', 'text':'结果如下：\n\n① 12.5\n\n② -3'}
    following = [*before, reply, {'role':'tutor', 'text':'第二题'}]
    match = open_work.sent_message_matches
    assert match(before, following, '结果如下：\n① 12.5\r\n② -3')
    assert not match(before, following, '结果如下：\n① 12.5\n② 3')
    assert not match(before, following, '结果如下：\n① 12.5')
    assert not match([{'role':'tutor', 'text':'其他题'}], following, reply['text'])
    assert not match(before, [*before, {'role':'tutor', 'text':reply['text']}], reply['text'])
    assert not match([], [reply], reply['text'], opening=True)


def test_allow_only_same_task_adding_one_node():
    source = 'https://study.invalid/ai-workspace/lms-graph/11/exercise/22?mode=1'
    added = source + '&node_id=77'
    assert open_work._same_exercise(source, added)
    for other in (added.replace('22', '23'), added.replace('mode=1', 'mode=2'),
                  added.replace('study.', 'other.'), added + '&node_id=78', added + 'x'):
        assert not open_work._same_exercise(source, other)
    assert not open_work._same_exercise(added, added.replace('77', '78'))


def test_preview_shows_only_visible_tutor_or_instructions(monkeypatch):
    from playwright.sync_api import sync_playwright
    from browser.agent_browser import AgentBrowser
    import pytest
    site = 'https://study.invalid'
    root = '/ai-workspace/lms-graph/11/exercise/22'
    landing = '/v2/web/iframe-exercise/11/22'
    wrapper = '/v2/web/cloud/student/exercise/openWorkAgent/11/22/33'
    inner = '/ai-workspace/open-work-agent'
    pages = {
        root: f'<iframe width=600 height=400 src="{landing}"></iframe>',
        landing: '<div class="problem-body open-work-problem-body"><span class="xuetangx-com-encrypted-font">乱字</span></div>'
                 '<div class="agent-card"><div class="agent-actions"><button onclick="window.clicked=true">去对话</button></div></div>',
        wrapper: f'<iframe src="{inner}"></iframe>',
        inner: '<div class="open-work-view-action"><div class="receive-box-inner">'
               '<div class="chat-window-top-wrapper"><div class="mdit">回复开始考核</div></div></div>'
               '<div class="prompt-send-box"><textarea>个人草稿</textarea></div></div>'}
    with sync_playwright() as engine, engine.chromium.launch(channel='msedge') as browser:
        page = browser.new_page()
        page.route(site + '/**', lambda r: r.fulfill(content_type='text/html; charset=utf-8',
                   body=pages[r.request.url[len(site):]]))
        page.goto(site + root)
        a = AgentBrowser(page, site, lambda:False)
        monkeypatch.setattr(open_work, 'read_messages', lambda images, cancelled:['本机识别的文字'])
        q, warnings, _ = a.read_assessment_page()
        assert q[0]['stem'] == '本机识别的文字' and warnings
        assert not page.frames[1].evaluate('window.clicked')
        page.frames[1].goto(site + wrapper)
        frame = page.frames[-1]
        assert a.read_assessment_page()[0][0]['stem'] == '回复开始考核'
        frame.locator('.receive-box-inner').evaluate("""el=>el.insertAdjacentHTML('beforeend',
          '<div class="msg-item"><div class="user-received-item"><div class="user-received-message">'+
          '<div class="message-content"><p class="ai-text-message">第二题</p></div></div></div></div>')""")
        with pytest.raises(ValueError, match='生成'):
            a.read_assessment_page()
        frame.locator('.msg-item').evaluate("""el=>el.insertAdjacentHTML('beforeend',
          '<span class="chat-received-bar"><i class="icon-fuzhi1"></i></span>')""")
        q, warnings, _ = a.read_assessment_page()
        assert q[0]['stem'] == '第二题' and not warnings and a.capture is None
        assert frame.locator('textarea').input_value() == '个人草稿'
        frame.locator('.ai-text-message').evaluate("el=>el.classList.add('xuetangx-com-encrypted-font')")
        assert a.read_assessment_page()[0][0]['stem'] == '本机识别的文字'
        frame.locator('.receive-box-inner').evaluate("""el=>el.insertAdjacentHTML('beforeend',
          '<div class="msg-item"><div class="user-sent-message"><p class="ai-text-message-send">已答</p></div></div>')""")
        with pytest.raises(ValueError, match='下一问'):
            a.read_assessment_page()


def test_open_work_enters_chat_types_once_and_reads_score(monkeypatch, tmp_path):
    from core.store import Store
    async def run():
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge')
            try:
                page = await browser.new_page()
                site = 'https://study.invalid'
                exercise = '/ai-workspace/lms-graph/11/exercise/22'
                landing = '/v2/web/iframe-exercise/11/22'
                wrapper = '/v2/web/cloud/student/exercise/openWorkAgent/11/22/33'
                inner = '/ai-workspace/open-work-agent'
                tutor = ('<div class="msg-item"><div class="user-received-item"><div class="user-received-message">'
                         '<div class="message-content"><p class="ai-text-message">请回答</p></div>'
                         '<div class="chat-received-bar"><i class="icon-fuzhi1"></i></div></div></div></div>')
                pages = {
                    exercise: f'<b class="learning-space-header__primary">统计学</b><iframe src="{landing}"></iframe>',
                    landing: f'<div class="agent-card"><div class="agent-actions"><button onclick="location.href=\'{wrapper}\'">继续作答</button></div></div>',
                    wrapper: f'<iframe src="{inner}"></iframe>',
                    inner: ('<div class="chatbot-window-web__header">问答</div><div class="history_session_item is-active">进行中</div>'
                            '<div class="open-work-view-action"><div class="receive-box-inner">' + tutor +
                            '</div><div class="prompt-send-box"><textarea></textarea><button class="prompt-send-btn">发送</button></div></div>'
                            '<script>window.sends=0;document.querySelector("button").onclick=()=>{sends++;'
                            'document.querySelector(".receive-box-inner").insertAdjacentHTML("beforeend",'
                            '\'<div class="msg-item"><div class="user-sent-message"><p class="ai-text-message-send"></p></div></div>\');'
                            'document.querySelector(".ai-text-message-send").textContent=document.querySelector("textarea").value;'
                            'document.querySelector(".history_session_item").innerHTML=\'<span class="score-value">8分</span>\';'
                            'document.querySelector(".prompt-send-box").remove();};</script>')
                }
                await page.route(site + '/**', lambda r: r.fulfill(content_type='text/html; charset=utf-8',
                    body=pages.get(r.request.url[len(site):], '')))
                await page.goto(site + exercise)
                @asynccontextmanager
                async def attached():
                    yield SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)))
                monkeypatch.setattr(open_work, 'async_playwright', attached)
                answers = []
                def answer(course, title, rules, rows, *_):
                    answers.append((course, title, rows[-1]['text']))
                    return 'reply', '答案'
                monkeypatch.setattr(open_work, 'draft_reply', answer)
                args = dict(key='test', options={}, cancelled=lambda: False, event=lambda _:None,
                            store=Store(tmp_path), account='tester')
                result = await open_work.run_dialogue('', page.url, site, **args)
                assert '确认发送 1 轮' in result['text'] and '8分' in result['text']
                await open_work.run_dialogue('', page.url, site, **args)
                assert answers == [('统计学','问答','请回答')]
                assert await page.frames[-1].evaluate('window.sends') == 1
            finally:
                await browser.close()
    asyncio.run(run())


def test_two_turns_with_paragraphs_and_replaced_composer(monkeypatch, tmp_path):
    from core.store import Store
    async def run():
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge')
            try:
                page = await browser.new_page()
                site = 'https://study.invalid'
                exercise = '/ai-workspace/lms-graph/11/exercise/22'
                landing = '/v2/web/iframe-exercise/11/22'
                wrapper = '/v2/web/cloud/student/exercise/openWorkAgent/11/22/33'
                inner = '/ai-workspace/open-work-agent'
                pages = {
                    exercise: '<b class="learning-space-header__primary">课程</b><iframe></iframe>'
                              '<script>setTimeout(()=>{history.replaceState(null,"","?node_id=77");'
                              f'document.querySelector("iframe").outerHTML=\'<iframe width="700" height="600" src="{landing}"></iframe>\';'
                              '},100)</script>',
                    landing: '<div class="container-problem"><div class="item-body"><div class="problem-body open-work-problem-body">介绍</div></div></div>'
                             f'<div class="agent-card"><div class="agent-actions"><button onclick="location.href=\'{wrapper}\'">去对话</button></div></div>',
                    wrapper: f'<iframe width="600" height="500" src="{inner}"></iframe>',
                    inner: r"""<div class="chatbot-window-web__header">问答</div><div class="history_session_item is-active">进行中</div>
                    <div class="open-work-view-action"><div class="chat-window-top-wrapper">
                    <div class="mdit">回复“开始考核”进入第1题。</div>
                    <div class="prompt-list"><div class="prompt-item">开始考核</div></div></div>
                    <div class="receive-box-inner"></div>
                    <div class="prompt-send-box"><textarea></textarea><button class="prompt-send-btn">发送</button></div></div>
                    <script>
                    const list=document.querySelector('.receive-box-inner');
                    function add(text, extra=''){
                      list.insertAdjacentHTML('beforeend','<div class="msg-item"><div class="user-received-item"><div class="user-received-message">'+
                        '<div class="message-content"><p class="ai-text-message '+extra+'">'+text+'</p></div>'+
                        '<div class="chat-received-bar"><i class="icon-fuzhi1"></i></div></div></div></div>');
                    }
                    window.sends=[];
                    document.querySelector('button').onclick=()=>{
                      const input=document.querySelector('textarea');
                      sends.push(input.value);
                      list.insertAdjacentHTML('beforeend','<div class="msg-item"><div class="user-sent-message"><div class="ai-text-message-send">'+
                        input.value.split('\n').map(s=>'<p>'+s+'</p>').join('')+'</div></div></div>');
                      input.replaceWith(document.createElement('textarea'));
                      if(sends.length===1)add('第一问');
                      else if(sends.length===2)add('乱码','xuetangx-com-encrypted-font');
                      else document.querySelector('.history_session_item').innerHTML='<span class="score-value">已评分</span>';
                    };</script>"""}
                await page.route(site+'/**',lambda r:r.fulfill(content_type='text/html; charset=utf-8',
                                 body=pages[r.request.url[len(site):]]))
                await page.goto(site+exercise)
                @asynccontextmanager
                async def attached():
                    yield SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)))
                monkeypatch.setattr(open_work, 'async_playwright', attached)
                monkeypatch.setattr(open_work, 'read_messages', lambda images, cancelled:['第二问'])
                received = []
                def draft(course, title, rules, rows, *_):
                    received.append(rows[-1]['text'])
                    return 'reply', '第一行\n第二行\n第三行' if len(received)==1 else '另一条'
                monkeypatch.setattr(open_work,'draft_reply',draft)
                result = await asyncio.wait_for(open_work.run_dialogue('', page.url, site, key='test',
                    options={}, cancelled=lambda:False, event=lambda _:None, store=Store(tmp_path), account='test'),15)
                assert received == ['第一问','第二问'], result
                assert '已确认发送 2 轮' in result['text']
                assert await page.frames[-1].evaluate('window.sends') == ['开始考核','第一行\n第二行\n第三行','另一条']
            finally:
                await browser.close()
    asyncio.run(run())
