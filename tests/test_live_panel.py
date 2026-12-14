"""Desktop integration using a temporary site store and classroom screenshots."""
import asyncio
import base64
from pathlib import Path
import time
from types import SimpleNamespace

from PIL import Image
from PIL.PdfParser import PdfParser

from core.live_monitor import LiveMonitor
from gui.web_interface import WebInterface
from tests.test_web_bridge import FakeDog, ready_store


def ready(tmp_path):
    store = ready_store(tmp_path)
    ui = WebInterface(store, watchdog=FakeDog({}))
    ui._login_session = 'login-1'
    store.set('authenticated_session', ui._login_session)
    ui.embedded_browser = SimpleNamespace(
        command=lambda *args: None, allow_input=lambda *args: None,
        snapshot=lambda: {'phase': 'ready'})
    assert ui.action('live_settings', dict(enabled=True, sound=False, notify=True))['ok']
    return ui


def test_live_session_dedup_and_ownership(tmp_path, monkeypatch):
    from browser import live_classroom
    ui = ready(tmp_path)
    notices = []
    monkeypatch.setattr(ui.live, '_notify', lambda msg, sound: notices.append(msg))
    result = dict(lessons=[], title='教学演示', events=[], current=1, slides=[], deck_id='a')

    class Feed:
        def __init__(self, url, cache):
            self.cache = cache

        async def poll(self, page, catalog):
            return result.copy()

        async def close(self):
            pass

    async def scenario():
        monkeypatch.setattr(live_classroom, 'LiveClassroom', Feed)
        monitor = LiveMonitor(ui.store, {'base_url': 'https://www.yuketang.cn', 'login_session': 'login-1'})
        page = SimpleNamespace(is_closed=lambda: False)
        await monitor.tick(page)
        cache = monitor.feed.cache
        assert ui.snapshot()['live']['enabled']
        result['lessons'].append(dict(id='12', name='微生物学', path='/lesson/fullscreen/v3/12'))
        await monitor.tick(page)
        scope = ui.snapshot()['live']['scope']
        assert notices == ['微生物学 开始上课']
        result['events'].append(dict(kind='pick', id='evt1', title='课堂点名', time=time.time()))
        await monitor.tick(page)
        live = ui.snapshot()['live']
        assert live['lessons'][0]['can_open']
        assert ui.snapshot()['live']['events'] == live['events']
        assert notices == ['微生物学 开始上课', '课堂点名']
        command = dict(id='12', scope=scope)
        ui.store.set('desired', 'run')
        assert not ui.action('live_open', command)['ok']
        ui.store.set('desired', 'idle')
        assert ui.action('live_open', command)['navigate'] == 'browser'
        result['deck_id'] = 'b'
        await monitor.tick(page)
        assert not ui.action('live_open', command)['ok']
        ui.store.set('account', {'id': 'b'})
        assert not ui.snapshot()['live']['enabled']
        assert not ui.snapshot()['live']['events']
        await monitor.tick(page)
        assert not cache.exists()
        assert ui.store.get('live_report') == {}
        ui.store.set('account', {'id': 'a'})
        await monitor.tick(page)
        assert not ui.snapshot()['live']['enabled']
        assert monitor.feed is None
    asyncio.run(scenario())


def test_slide_export_and_shutdown(tmp_path, monkeypatch):
    ui = ready(tmp_path)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    folder = ui.store.path.parent / 'live-example'
    folder.mkdir()
    slides = []
    for index in (2, 5):
        path = folder / f'{index}.jpg'
        Image.new('RGB', (120, 70), '#596576').save(path)
        slides.append(dict(index=index, file=path.name, text=f'授课第 {index} 页'))
    run = ui.store.get('live_settings')['run']
    report = dict(run=run, scope='deck', cache=folder.name, slides=slides, title='课件 / 试用')
    ui.store.set('live_report', report)
    live = ui.snapshot()['live']
    assert 'file' not in live['slides'][0] and 'cache' not in live
    image = ui.action('live_image', dict(scope='deck', index=2))
    assert base64.b64decode(image['image'].split(',')[1]) == (folder / '2.jpg').read_bytes()
    assert not ui.action('live_image', dict(scope='deck', index=3))['ok']
    assert ui.action('live_export', dict(scope='deck', index=0, format='pdf'))['ok']
    assert ui.action('live_export', dict(scope='deck', index=2, format='jpg'))['ok']
    dest = tmp_path / 'Downloads' / '雨课堂课件'
    with PdfParser(filename=str(next(dest.glob('*.pdf')))) as pdf:
        assert len(pdf.pages) == 2
    assert next(dest.glob('*.jpg')).read_bytes() == (folder / '2.jpg').read_bytes()
    slides[0]['file'] = '../other.jpg'
    ui.store.set('live_report', report)
    assert not ui.action('live_image', dict(scope='deck', index=2))['ok']
    assert ui.action('live_settings', dict(enabled=False, sound=False, notify=True))['ok']
    assert not ui.action('live_image', dict(scope='deck', index=5))['ok']
    assert ui.snapshot()['live']['slides'] == []
