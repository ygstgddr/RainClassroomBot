import io
import json
import threading
import time

import pytest

from core import assessment_agent
from gui import live_notes


REDACTED_KEY = 'offline-fixture-key'
FEED = {
    'title': '植物生理',
    'events': [{'kind': '课件', 'title': '课件已推送', 'time': 3661}],
    'slides': [{'index': 1, 'text': '气孔导度'}, {'index': 2, 'text': '渗透势'}],
    'cookie': 'offline-fixture-cookie',
}
EMPTY = {'busy': False, 'answer': '', 'error': ''}


def _completed(notes, scope):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        state = notes.snapshot(scope)
        if not state['busy']:
            return state
        time.sleep(0.005)
    pytest.fail('课堂笔记线程未完成')


@pytest.fixture
def notes(tmp_path, monkeypatch):
    def load(root):
        assert root == tmp_path
        return REDACTED_KEY

    monkeypatch.setattr(live_notes, 'load_key', load)

    def unexpected_transport(*args, **kwargs):
        pytest.fail('测试未配置模拟 transport')

    monkeypatch.setattr(assessment_agent._OPENER, 'open', unexpected_transport)
    return live_notes.LiveNotes(credential_root=lambda: tmp_path)


def test_uses_existing_deepseek_transport_with_text_only_and_single_page(notes, monkeypatch):
    requests = []

    def open_response(request, *, timeout):
        requests.append(request)
        result = {'status': 'completed', 'output': [
            {'type': 'reasoning', 'content': [{'type': 'reasoning_text', 'text': '不展示'}]},
            {'type': 'message', 'content': [
                {'type': 'output_text', 'text': f'渗透势描述溶质对水势的影响。{REDACTED_KEY}'},
            ]},
        ]}
        return io.BytesIO(json.dumps(result).encode())

    monkeypatch.setattr(assessment_agent._OPENER, 'open', open_response)

    assert notes.ask('site/account/lesson', '第 2 页是什么？', 2, FEED) is None
    result = _completed(notes, 'site/account/lesson')
    assert result == {'busy': False, 'answer': '渗透势描述溶质对水势的影响。[已隐藏]', 'error': ''}

    request, = requests
    assert request.full_url == assessment_agent.API_URL
    assert request.get_header('Authorization') == f'Bearer {REDACTED_KEY}'
    payload = json.loads(request.data)
    assert payload['model'] == live_notes.MODEL
    assert 'tools' not in payload
    context = json.loads(payload['input'][-1]['content'])
    assert context['课堂资料'] == {'课名': '植物生理', '课件页码': 2, '课件正文': '渗透势'}
    assert context['学习请求'] == '第 2 页是什么？'
    assert REDACTED_KEY not in str(payload)
    assert FEED['cookie'] not in str(payload)


def test_whole_class_includes_visible_material_and_labels_missing_text(notes, monkeypatch):
    requests = []

    def respond(key, payload):
        requests.append(json.loads(payload['input'][-1]['content']))
        return [{'type': 'message', 'content': [{'type': 'output_text', 'text': '课堂推送了课件。'}]}]

    monkeypatch.setattr(live_notes, '_request_response', respond)
    notes.ask('lesson', '', 0, FEED)
    assert _completed(notes, 'lesson')['answer'] == '课堂推送了课件。'
    assert [page['摘录'] for page in requests[0]['课堂资料']['可见课件正文摘录']] == ['气孔导度', '渗透势']

    notes.ask('lesson', '', 0, {**FEED, 'slides': [{'index': 1, 'text': ''}]})
    assert _completed(notes, 'lesson')['answer'] == '尚未取得本课的课件正文。\n\n课堂推送了课件。'
    assert requests[1]['课堂资料']['课堂活动摘录'][0]['活动名称'] == '课件已推送'
    assert requests[1]['课堂资料']['课堂活动摘录'][0]['时间'] == '09:01:01'
    assert requests[1]['课堂资料']['可见课件正文摘录'] == []

    notes.ask('lesson', '', 1, {**FEED, 'slides': []})
    assert notes.snapshot('lesson') == {**EMPTY, 'answer': '尚未取得这一页的课件正文。'}
    assert len(requests) == 2


@pytest.mark.parametrize('reset', [False, True])
def test_blocking_request_cannot_publish_after_scope_changes_or_reset(notes, monkeypatch, reset):
    waiting = threading.Event()
    release = threading.Event()
    workers = []

    def respond(key, payload):
        question = json.loads(payload['input'][-1]['content'])['学习请求']
        if question == '原课堂':
            workers.append(threading.current_thread())
            waiting.set()
            assert release.wait(5)
        return [{'type': 'message', 'content': [{'type': 'output_text', 'text': question}]}]

    monkeypatch.setattr(live_notes, '_request_response', respond)
    original = 'site/account/lesson'
    next_scope = original if reset else 'other-site/other-account/lesson'
    notes.ask(original, '原课堂', 0, FEED)
    try:
        assert waiting.wait(3)
        assert notes.snapshot(original)['busy']
        assert notes.snapshot('other-site/other-account/lesson') == EMPTY
        with pytest.raises(ValueError, match='正在生成'):
            notes.ask(original, '重复请求', 0, FEED)
        if reset:
            notes.reset()
            assert notes.snapshot(original) == EMPTY
        notes.ask(next_scope, '新课堂', 0, FEED)
        assert _completed(notes, next_scope)['answer'] == '新课堂'
    finally:
        release.set()
        for worker in workers:
            worker.join(3)

    assert not workers[0].is_alive()
    assert notes.snapshot(next_scope) == {**EMPTY, 'answer': '新课堂'}
    if not reset:
        assert notes.snapshot(original) == EMPTY


def test_missing_key_and_transport_error_are_safe(notes, monkeypatch):
    with monkeypatch.context() as missing:
        missing.setattr(live_notes, 'load_key', lambda root: '')
        notes.ask('lesson', '知识点', 0, FEED)
        assert '保存 DeepSeek API Key' in _completed(notes, 'lesson')['error']

    def fail(key, payload):
        raise OSError(f'raw failure involving {key}')

    monkeypatch.setattr(live_notes, '_request_response', fail)
    notes.ask('lesson', '再试一次', 0, FEED)
    result = _completed(notes, 'lesson')
    assert result['answer'] == ''
    assert '课堂笔记生成失败' in result['error']
    assert REDACTED_KEY not in result['error']

    with pytest.raises(ValueError, match='有效的课件页'):
        notes.ask('lesson', '明确的知识点', True, FEED)


def test_ocr_is_local_and_limited_to_selected_slides(notes, monkeypatch):
    calls = []
    sent = []
    def respond(key, payload):
        sent.append(json.loads(payload['input'][-1]['content'])['课堂资料'])
        return [{'type': 'message', 'content': [{'type': 'output_text', 'text': '复习提纲'}]}]

    monkeypatch.setattr(live_notes, '_request_response', respond)
    monkeypatch.setattr(live_notes, 'recognize', lambda paths: calls.append(paths) or ['光程差'])
    feed = {'slides': [{'index': 1, 'text': '波速'}, {'index': 2}, {'index': 3}]}
    notes.ask('lesson', '', 2, feed, resolve_image=lambda row: f"private-{row['index']}.jpg")
    assert '本机识别 1 页' in _completed(notes, 'lesson')['answer']
    assert calls == [['private-2.jpg']]
    assert sent[0]['课件正文'] == '光程差'
    assert 'private-' not in str(sent)
    notes.ask('lesson', '', 1, feed, resolve_image=lambda _: pytest.fail('已有正文'))
    assert _completed(notes, 'lesson')['answer'] == '复习提纲'
