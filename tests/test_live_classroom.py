import asyncio
from base64 import b64encode
from hashlib import sha1
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
import time
from urllib.parse import urlsplit

from PIL import Image
from playwright.async_api import async_playwright

from browser import live_classroom
from browser.live_classroom import LiveClassroom, _Room, _assets_from_response


def test_classroom_events_use_room_scope_server_time_and_1_based_indexes():
    room = _Room('one')
    now = int(time.time() * 1000)
    history = [{'type': 'slide', 'si': 2, 'pres': 'deck', 'dt': now},
               {'type': 'event', 'code': 'LESSON_START', 'dt': now - 1000},
               {'type': 'problem', 'prob': 'P1', 'limit': 40, 'dt': now}]
    hello = {'op': 'hello', 'lessonid': 'one', 'timeline': history}
    for _ in range(2):
        room.consume(json.dumps(hello))
        room.consume(json.dumps({'op': 'unlockproblem', 'problem': history[2]}))
    room.consume(json.dumps({'op': 'extendtime', 'problem': {'prob': 'other', 'extend': 8}}))
    room.consume(json.dumps({'op': 'extendtime', 'problem': {'prob': 'P1', 'extend': 5, 'dt': now + 1000}}))
    room.consume(json.dumps({'op': 'extendtime', 'problem': {'prob': 'P1', 'extend': 5, 'dt': now + 1000}}))
    room.consume(json.dumps({'op': 'slidenav', 'lessonId': 'another', 'slide': {'si': 3}}))
    assert (room.deck, room.current, room.deadline) == ('deck', 2, now / 1000 + 45)
    pick = {'code': 'RANDOM_PICK', 'title': '请同学回答', 'dt': now + 2000}
    room.consume(json.dumps({'op': 'callpaused', 'event': pick}))
    room.timeline_event({'type': 'event', **pick})
    room.consume(json.dumps({'op': 'notification', 'notifications': [{'content': '课堂通知', 'dt': now + 2000}]}))
    for index in (3, 3, 2):
        room.consume(json.dumps({'op': 'slidenav', 'slide': {'si': index}}))
    room.consume(json.dumps({'op': 'lessonfinished', 'event': {'dt': now + 3000}}))
    room.consume(json.dumps({'op': 'hello', 'message': 'lesson finished'}))
    assert room.current == 2
    assert room.deadline is None and room.ended
    assert [event['kind'] for event in room.events] == [
        'slide', 'start', 'question', 'question', 'pick', 'notice', 'slide', 'slide', 'end']
    another = _Room('two')
    another.timeline_event({'type': 'event', **pick})
    assert another.events[0]['id'] != next(event['id'] for event in room.events if event['kind'] == 'pick')


def test_asset_matching_uses_displayable_covers_and_discards_signed_queries():
    response = {'code': 0, 'data': {'slides': [
        {'index': 0, 'cover': 'https://assets.test/one.png?expires=1&signature=opaque', 'problem': {'answer': 'ignored'}},
        {'index': 1, 'thumbnail': 'https://assets.test/small.png', 'coverAlt': 'https://assets.test/two.png'},
        {'index': 2, 'thumbnail': 'https://assets.test/thumbnail.png'},
    ]}}
    assert _assets_from_response(response) == {1: ('https://assets.test/one.png',), 2: ('https://assets.test/two.png',)}


def test_live_classroom_observes_popups_frames_and_visible_jpeg_in_edge(tmp_path, monkeypatch):
    stopping, next_slide, finish = Event(), Event(), Event()
    requests = []
    course = {'lessonId': '42', 'courseId': '19', 'classroomId': '72', 'courseName': '动物生物学',
              'classroomName': '一班', 'role': 3, 'isV3': False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, status, content_type, raw):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def data(self, payload):
            self.send(200, 'application/json', json.dumps(payload, ensure_ascii=False).encode())

        def frame(self, data):
            raw = json.dumps(data).encode()
            length = bytes([len(raw)]) if len(raw) < 126 else b'\x7e' + len(raw).to_bytes(2, 'big')
            self.wfile.write(b'\x81' + length + raw)
            self.wfile.flush()

        def socket(self):
            nonce = self.headers['Sec-WebSocket-Key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
            self.send_response(101)
            self.send_header('Upgrade', 'websocket')
            self.send_header('Connection', 'Upgrade')
            self.send_header('Sec-WebSocket-Accept', b64encode(sha1(nonce.encode()).digest()).decode())
            self.end_headers()
            self.frame({'op': 'hello', 'lessonId': '42', 'presentation': 'ppt42', 'slideindex': 1})
            self.frame({'op': 'callpaused', 'event': {'code': 'RANDOM_PICK', 'title': '课堂随机点名'}})
            if next_slide.wait(12):
                self.frame({'op': 'slidenav', 'slide': {'si': 2}})
                self.frame({'op': 'unlockproblem', 'problem': {'limit': 90, 'prob': 'a'}})
                self.frame({'op': 'extendtime', 'problem': {'extend': 10, 'prob': 'a'}})
            if finish.wait(12):
                self.frame({'op': 'lessonfinished', 'event': {'code': 'LESSON_FINISH'}})
            stopping.wait(12)

        def do_GET(self):
            path = urlsplit(self.path).path
            requests.append(('GET', path))
            if path == '/v2/web':
                self.send(200, 'text/html', b'<button onclick="window.open(\'/lesson/fullscreen/42\')">Open</button>')
            elif path == '/api/v3/classroom/on-lesson':
                self.data({'code': 0, 'data': {'onLessonClassrooms': [course, {**course, 'lessonId': '55', 'role': 1}]}})
            elif path == '/lesson/fullscreen/42':
                html = '''<!doctype html><meta charset=utf-8><body>
                <figure style="margin:20px"><img width="320" height="220" src="/slide.svg">
                <figcaption>第一张可见课件</figcaption></figure>
                <div id="missing" style="position:relative;width:320px;height:220px" data-slide-page="2" hidden>
                <canvas width="320" height="220"></canvas>
                <span style="position:absolute;left:12px;top:16px">第二张可见课件</span>
                <span hidden>不显示的讲者备注</span></div>
                <script>
                  fetch('/api/v3/lesson/presentation/fetch?presentation_id=ppt42');
                  const live = new WebSocket('ws://' + location.host + '/wsapp/');
                  live.onmessage = ({data}) => {
                    if (JSON.parse(data).op !== 'slidenav') return;
                    document.querySelector('figure').hidden = true;
                    document.querySelector('#missing').hidden = false;
                    const canvas = document.querySelector('canvas');
                    const ctx = canvas.getContext('2d');
                    ctx.fillStyle = '#0777dd'; ctx.fillRect(0, 0, 320, 220);
                  };
                </script>'''
                self.send(200, 'text/html', html.encode())
            elif path == '/api/v3/lesson/presentation/fetch':
                base = f'http://{self.headers["Host"]}'
                self.data({'code': 0, 'data': {'slides': [
                    {'index': 1, 'cover': base + '/slide.svg?signature=placeholder'},
                    {'index': 2, 'cover': base + '/unrequested-slide.svg'},
                ]}})
            elif path == '/slide.svg':
                raw = b'<svg xmlns="http://www.w3.org/2000/svg" width="320" height="220"><rect width="320" height="220" fill="#e42c2c"/></svg>'
                self.send(200, 'image/svg+xml', raw)
            elif path == '/wsapp/':
                self.socket()
            else:
                self.send(404, 'text/plain', b'')

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f'http://127.0.0.1:{server.server_port}'
    downloads = tmp_path / 'session-one'

    async def eventually(reader, predicate):
        for _ in range(30):
            value = await reader()
            if predicate(value):
                return value
            await asyncio.sleep(.1)
        raise AssertionError(value)

    async def scenario():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel='msedge')
            first_context, second_context = await browser.new_context(), await browser.new_context()
            first, second = await first_context.new_page(), await second_context.new_page()
            await first.goto(base_url + '/v2/web')
            await second.goto(base_url + '/v2/web')
            feed = LiveClassroom(base_url, downloads)
            try:
                async def poll():
                    return await feed.poll(first, [])

                state = await poll()
                assert state['lessons_valid']
                assert state['lessons'] == [{'id': '42', 'name': '动物生物学', 'course_id': '19', 'classroom_id': '72',
                                              'class_name': '一班', 'path': '/lesson/fullscreen/42'}]
                async with first.expect_popup() as popup:
                    await first.get_by_role('button').click()
                opened = await popup.value
                await opened.wait_for_load_state('domcontentloaded')
                state = await eventually(poll, lambda value: len(value['slides']) == 1)
                assert state['title'] == '动物生物学'
                assert state['current'] == 1
                assert [row['kind'] for row in state['events']] == ['slide', 'pick']
                saved = downloads / state['slides'][0]['file']
                before = saved.stat().st_mtime_ns
                assert state['slides'][0]['text'] == '第一张可见课件'
                with Image.open(saved) as image:
                    assert image.format == 'JPEG' and image.size == (320, 220)
                    assert image.getpixel((30, 30))[0] > 200
                assert (await poll())['slides'] == state['slides']
                assert saved.stat().st_mtime_ns == before
                next_slide.set()
                state = await eventually(poll, lambda value: len(value['slides']) == 2 and
                                         (value['deadline'] or 0) > time.time() + 94)
                assert state['current'] == 2
                assert state['slides'][1]['text'] == '第二张可见课件'
                assert (await feed.poll(second, []))['slides'] == []
                finish.set()
                await eventually(poll, lambda value: any(row['kind'] == 'end' for row in value['events']))
                # No prefetch of an undisplayed cover, duplicate classroom connection, or write requests.
                assert ('GET', '/unrequested-slide.svg') not in requests
                assert requests.count(('GET', '/slide.svg')) == 1
                assert requests.count(('GET', '/wsapp/')) == 1
            finally:
                await feed.close()
                stopping.set()
                await browser.close()
            assert not feed.pages and not feed.sockets and not feed.pending

    try:
        asyncio.run(scenario())
    finally:
        stopping.set()
        next_slide.set()
        finish.set()
        server.shutdown()
        server.server_close()


def test_slide_cache_evicts_old_items_and_never_overwrites_a_saved_jpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(live_classroom, 'MAX_SLIDES', 2)
    monkeypatch.setattr(live_classroom, 'MAX_CACHE_BYTES', 14)
    feed = LiveClassroom('https://www.yuketang.cn', tmp_path)
    data = b'\xff\xd8ABC\xff\xd9'
    for index in range(1, 4):
        assert feed._cache_slide(('room', 'deck', index), 'source', '', data)
    assert [key[-1] for key in feed.cache] == [2, 3]
    assert len(list(tmp_path.glob('*.jpg'))) == 2
    old_name = feed.cache['room', 'deck', 2][0]['file']
    assert feed._cache_slide(('room', 'deck', 2), 'new-source', '', b'\xff\xd8XYZ\xff\xd9')
    assert feed.cache['room', 'deck', 2][0]['file'] != old_name
    assert not (tmp_path / old_name).exists()
