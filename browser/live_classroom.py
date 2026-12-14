"""Read the live classroom shown by an existing, signed-in browser context."""

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
import time
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError


LIST_PATHS = ('/api/v3/classroom/on-lesson-upcoming-exam', '/api/v3/classroom/on-lesson')
PRESENTATION_PATH = '/api/v3/lesson/presentation/fetch'
CLASSROOM_PATH = re.compile(r'/lesson/fullscreen/(?:v3/)?([A-Za-z0-9_-]{1,96})/?')
LIST_INTERVAL = 15
MAX_FRAME_BYTES = 512 * 1024
MAX_PRESENTATION_BYTES = 4 * 1024 * 1024
MAX_PAGES = 24
MAX_ROOMS = 6
MAX_SOCKETS = 32
MAX_EVENTS = 256
MAX_SLIDES = 150
MAX_JPEG_BYTES = 2 * 1024 * 1024
MAX_CACHE_BYTES = 64 * 1024 * 1024
MAX_PROBLEMS = 24

LIST_SCRIPT = r"""async ({origin, paths}) => {
    if (location.origin !== origin) return null;
    for (const path of paths) {
        const response = await fetch(path, {method: 'GET', credentials: 'same-origin',
            redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(3500)}).catch(() => null);
        if (!response) continue;
        if (response.status === 401 || response.status === 403) return null;
        if (!response.ok || !response.body ||
            !response.headers.get('content-type')?.toLowerCase().includes('application/json')) continue;
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let size = 0;
        let body = '';
        while (true) {
            const {done, value} = await reader.read();
            if (done) break;
            size += value.byteLength;
            if (size > 524288) { await reader.cancel(); break; }
            body += decoder.decode(value, {stream: true});
        }
        if (size > 524288 || location.origin !== origin) return null;
        let payload;
        try { payload = JSON.parse(body + decoder.decode()); } catch { continue; }
        if (payload?.code !== 0 || !Array.isArray(payload.data?.onLessonClassrooms)) continue;
        return {path, rows: payload.data.onLessonClassrooms.slice(0, 200).map(row => row && ({
            lessonId: row.lessonId, courseId: row.courseId, classroomId: row.classroomId,
            courseName: row.courseName, classroomName: row.classroomName, role: row.role,
            isV3: row.isV3
        }))};
    }
    return null;
}"""

# The manifest identifies the displayed asset. An explicitly numbered board also
# works when the official page opened before the response listener was attached.
BOARD_SCRIPT = r"""({origin, pathname, asset, current}) => {
    if (location.origin !== origin || location.pathname !== pathname) return null;
    const cssVisible = node => {
        for (let parent = node; parent; parent = parent.parentElement) {
            const style = getComputedStyle(parent);
            if (parent.hidden || parent.getAttribute('aria-hidden') === 'true' ||
                style.display === 'none' || style.visibility !== 'visible' || +style.opacity === 0) return false;
        }
        return node.getClientRects().length > 0;
    };
    const inView = r => r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;
    const readText = (scope, clip) => {
        if (!scope) return '';
        const result = [];
        const range = document.createRange();
        const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
        for (let text = walker.nextNode(), i = 0; text && i < 300; text = walker.nextNode(), ++i) {
            if (!text.data.trim() || !cssVisible(text.parentElement)) continue;
            range.selectNodeContents(text);
            const shown = Array.from(range.getClientRects()).some(r => r.width > 0 && r.height > 0 && inView(r) &&
                (!clip || r.left >= clip.left && r.right <= clip.right && r.top >= clip.top && r.bottom <= clip.bottom));
            if (shown) result.push(text.data.slice(0, 240));
        }
        return result.join(' ').slice(0, 2000);
    };
    const visible = [];
    const nodes = document.querySelectorAll('img, canvas');
    for (let i = 0; i < Math.min(800, nodes.length); ++i) {
        const node = nodes[i];
        const image = node instanceof HTMLImageElement;
        if (image && (!node.complete || !node.naturalWidth)) continue;
        let src = '';
        if (image) {
            const url = new URL(node.currentSrc || node.src, location.href);
            if (url.protocol === 'https:' || url.protocol === 'http:') src = url.origin + url.pathname;
        }
        const marker = node.closest('[data-slide-index], [data-slide-page], [data-ppt-page]');
        const pageAttr = marker?.getAttribute('data-slide-page') || marker?.getAttribute('data-ppt-page') ||
            marker?.getAttribute('data-slide-index');
        const index = /^[1-9][0-9]{0,3}$/.test(pageAttr || '') ? +pageAttr : null;
        const matched = !!src && asset.includes(src);
        const numbered = !!index && (!current || index === current);
        if (!matched && (!numbered || (image && asset.length))) continue;
        const r = node.getBoundingClientRect();
        if (r.width < 180 || r.height < 100 || r.width > 2048 || r.height > 1536 ||
            !inView(r) || !cssVisible(node)) continue;
        const topmost = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        if (topmost !== node && !node.contains(topmost) && !marker?.contains(topmost)) continue;
        const figure = node.closest('figure');
        const text = [readText(marker || figure, r), readText(figure?.querySelector('figcaption'))]
            .filter(Boolean).join(' ').slice(0, 2000);
        visible.push({src, index: matched ? current : index, text,
            clip: {x: r.left, y: r.top, width: r.width, height: r.height}});
        if (visible.length > 1) return null;
    }
    return visible[0] || null;
}"""


# Only read visible labels. No location request or QR contents.
ATTENDANCE_SCRIPT = r"""({origin, pathname}) => {
    if (location.origin !== origin || location.pathname !== pathname) return '';
    const labels = document.querySelectorAll(
        'button,[role="button"],[role="dialog"] h2,[role="dialog"] h3,[role="status"],' +
        '[class*="check-in"],[class*="checkIn"],[class*="signin"],[class*="sign-in"]');
    for (const node of Array.from(labels).slice(0, 120)) {
        if (!node.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) continue;
        const r = node.getBoundingClientRect();
        if (r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) continue;
        const text = (node.innerText || '').trim();
        if (/^(已签到|签到成功|签到已结束|签到结束)$/.test(text)) return text;
        if (/^(请|请先|立即|去)?(动态二维码|二维码|扫码|位置|定位)?签到(进班)?$/.test(text)) return text;
    }
    return '';
}"""


def _site(url, websocket=False):
    try:
        value = urlsplit(url)
        scheme = {'ws': 'http', 'wss': 'https'}.get(value.scheme) if websocket else value.scheme
        host = value.hostname
        if scheme not in ('https', 'http') or not host or value.username is not None or value.password is not None:
            return ''
        host = f'[{host}]' if ':' in host else host
        default_port = 443 if scheme == 'https' else 80
        port = value.port
        return f'{scheme}://{host}' + (f':{port}' if port is not None and port != default_port else '')
    except (TypeError, ValueError):
        return ''


def _identifier(value):
    if type(value) is int:
        value = str(value)
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,96}', value) else ''


def _text(value, length=240):
    return ' '.join(value[:length * 4].split())[:length] if isinstance(value, str) else ''


def _digest(*values):
    return sha256(json.dumps(values, ensure_ascii=True).encode('ascii')).hexdigest()[:24]


def _positive(value, maximum=9999):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,6}', value):
        value = int(value)
    return value if type(value) is int and 0 < value <= maximum else None


def _event_time(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{9,13}', value):
        value = int(value)
    if type(value) not in (int, float):
        return None
    if 946684800000 <= value < 4102444800000:
        value /= 1000
    return value if 946684800 <= value < 4102444800 else None


def _object(value):
    return value if isinstance(value, dict) else {}


def _assets_from_response(payload):
    if not isinstance(payload, dict) or payload.get('code') not in (None, 0):
        return {}
    data = _object(payload.get('data')) if 'data' in payload else payload
    slides = data.get('slides')
    if not isinstance(slides, list):
        return {}
    rows = [slide for slide in slides[:9999] if isinstance(slide, dict)]
    zero_based = any(type(slide.get('index')) is int and slide['index'] == 0 for slide in rows)
    assets = {}
    for offset, slide in enumerate(rows, 1):
        raw = slide.get('index')
        index = _positive(raw + int(zero_based)) if type(raw) is int else _positive(raw)
        keys = []
        for field_name in ('cover', 'coverAlt'):
            url = slide.get(field_name)
            if isinstance(url, str) and (site := _site(url)):
                keys.append(site + urlsplit(url).path)
        if keys:
            assets[index or offset] = tuple(dict.fromkeys(keys))
    return assets


def _problems_from_response(payload):
    """Problem identity, type and options the lesson data already carries.

    The classroom page receives this before any form is drawn, so it stays
    available after the exercise stops accepting answers.
    """
    if not isinstance(payload, dict) or payload.get('code') not in (None, 0):
        return {}
    data = _object(payload.get('data')) if 'data' in payload else payload
    slides = data.get('slides')
    if not isinstance(slides, list):
        return {}
    problems = {}
    for slide in slides[:9999]:
        if not isinstance(slide, dict):
            continue
        problem = _object(slide.get('problem'))
        problem_id = _identifier(problem.get('problemId'))
        problem_type = _positive(problem.get('problemType'), 99)
        if not problem_id or problem_type is None:
            continue
        options = []
        rows = problem.get('options')
        for option in (rows if isinstance(rows, list) else [])[:32]:
            option = _object(option)
            key, value = _text(option.get('key'), 8), _text(option.get('value'), 400)
            if key:
                options.append((key, value))
        blanks = problem.get('blanks')
        problems[problem_id] = {'id': problem_id, 'type': problem_type, 'options': tuple(options),
                                'blanks': len(blanks) if isinstance(blanks, list) else 0,
                                'body': str(problem.get('body') or '')[:4000]}
    return problems


@dataclass
class _Room:
    lesson: str
    title: str = ''
    deck: str = ''
    current: int | None = None
    from_board: bool = False
    attendance: str = ''
    deadline: float | None = None
    active_problem: str = ''
    problem_time: float = 0
    problem_dt: int | None = None
    ended: bool = False
    events: deque = field(default_factory=lambda: deque(maxlen=MAX_EVENTS))
    seen: OrderedDict = field(default_factory=OrderedDict)
    manifests: OrderedDict = field(default_factory=OrderedDict)
    problems: OrderedDict = field(default_factory=OrderedDict)
    slide_sequence: int = 0
    last_extension: tuple = ('', 0)

    def problem(self, problem=''):
        """Lesson data for the active or named problem, empty when unknown."""
        return self.problems.get(problem or self.active_problem) or {}

    def record(self, kind, title, when, identity, *, index=None):
        key = _digest(self.lesson, kind, when, *identity)
        if key in self.seen:
            return False
        self.seen[key] = None
        if len(self.seen) > MAX_EVENTS * 4:
            self.seen.popitem(last=False)
        entry = {'id': key, 'kind': kind, 'title': title, 'time': when or time.time()}
        if index is not None:
            entry['index'] = index
        self.events.append(entry)
        return True

    def show(self, deck, index, when=None, *, replay=False, from_board=False):
        deck = deck or self.deck
        if index is None:
            if deck != self.deck:
                self.slide_sequence += 1
                self.record('slide', '切换课件', when, (deck, self.slide_sequence))
                self.deck, self.current = deck, None
                self.from_board = False
            return
        if when:
            self.record('slide', f'切换到第 {index} 页', when, (deck, index), index=index)
        elif not replay and (deck, index) != (self.deck, self.current):
            self.slide_sequence += 1
            self.record('slide', f'切换到第 {index} 页', None, (deck, index, self.slide_sequence), index=index)
        if not replay:
            self.deck, self.current = deck, index
            self.from_board = from_board

    def question(self, data, when):
        limit = _positive(data.get('limit'), 86400)
        problem = _identifier(data.get('prob') or data.get('sid'))
        if self.record('question', _text(data.get('title')) or '课堂答题', when, (problem,)) and not self.ended:
            start = when or time.time()
            if start >= self.problem_time:
                self.deadline = start + limit if limit else None
                self.active_problem, self.problem_time = problem, start
                self.problem_dt = int(round(start * 1000))

    def extension(self, data, when):
        amount = _positive(data.get('extend'), 86400)
        problem = _identifier(data.get('prob') or data.get('sid')) or self.active_problem
        if not amount or self.deadline is None or (self.active_problem and problem != self.active_problem):
            return
        if when and when < self.problem_time:
            return
        signature = _digest(problem, amount, when)
        last_signature, last_time = self.last_extension
        current_time = time.time()
        if not when and signature == last_signature and current_time - last_time < 3:
            return
        identity = (signature,) if when else (signature, current_time)
        if self.record('question', f'答题延时 {amount} 秒', when, identity):
            self.deadline += amount
            self.last_extension = (signature, current_time)

    def timeline_event(self, data):
        data = _object(data)
        kind, code = data.get('type'), data.get('code')
        when = _event_time(data.get('dt'))
        title = _text(data.get('title') or data.get('content'))
        if kind == 'slide':
            self.show(_identifier(data.get('pres')), _positive(data.get('si')), when, replay=True)
        elif kind == 'problem':
            self.question(data, when)
        elif code == 'RANDOM_PICK' or kind == 'randompick':
            self.record('pick', title or '随机点名', when, ('RANDOM_PICK', title))
        elif code == 'LESSON_FINISH':
            self.finish(title, when)
        elif code == 'LESSON_START':
            self.record('start', title or '课堂开始', when, ('LESSON_START',))
        elif code == 'SHOW_FINISH':
            self.record('notice', title or '课件放映结束', when, ('SHOW_FINISH',))
        elif kind == 'notification':
            self.notification(data, when)

    def finish(self, title='', when=None):
        if not self.ended:
            self.record('end', title or '课堂已结束', when, ('LESSON_FINISH',))
        self.ended, self.deadline = True, None

    def notification(self, data, when):
        title = _text(data.get('content') or data.get('title'))
        if title:
            self.record('notice', title, when, (_identifier(data.get('code')), title))

    def consume(self, message):
        if not isinstance(message, (str, bytes)) or len(message) > MAX_FRAME_BYTES:
            return
        try:
            value = _object(json.loads(message))
        except (ValueError, RecursionError):
            return
        op = value.get('op')
        # A browser page can maintain more than one course-related connection.
        reported_lesson = _identifier(value.get('lessonid') or value.get('lessonId'))
        if reported_lesson and reported_lesson != self.lesson:
            return
        when = _event_time(value.get('dt'))
        event = _object(value.get('event'))
        event_time = _event_time(event.get('dt')) or when
        if op in ('hello', 'showpresentation'):
            timeline = value.get('timeline')
            last_slide = {}
            if isinstance(timeline, list):
                for entry in timeline[-MAX_EVENTS:]:
                    self.timeline_event(entry)
                    if isinstance(entry, dict) and entry.get('type') == 'slide' and _positive(entry.get('si')):
                        last_slide = entry
            deck = _identifier(value.get('presentation') or last_slide.get('pres'))
            index = _positive(value.get('slideindex')) or _positive(last_slide.get('si'))
            if op == 'hello' and _identifier(last_slide.get('pres')):
                deck, index = _identifier(last_slide['pres']), _positive(last_slide['si'])
            last_matches = (deck, index) == (_identifier(last_slide.get('pres')), _positive(last_slide.get('si')))
            if last_slide and last_matches:
                self.deck, self.current = deck, index
                self.from_board = False
            else:
                self.show(deck, index, when)
            if value.get('message') == 'lesson finished':
                self.finish(when=when)
        elif op in ('slide', 'slidenav'):
            slide = _object(value.get('slide'))
            self.show(_identifier(value.get('presentation') or slide.get('pres')),
                      _positive(value.get('slideindex') or slide.get('si')), _event_time(slide.get('dt')) or when)
        elif op == 'unlockproblem':
            data = _object(value.get('problem'))
            if data and not self.ended:
                self.question(data, _event_time(data.get('dt')) or when)
        elif op == 'extendtime' and not self.ended:
            data = _object(value.get('problem'))
            self.extension(data, _event_time(data.get('dt')) or when)
        elif op == 'callpaused' and event.get('code') == 'RANDOM_PICK':
            self.timeline_event({**event, 'dt': event_time})
        elif op == 'showfinished' and event.get('code') == 'SHOW_FINISH':
            self.timeline_event({**event, 'dt': event_time})
        elif op == 'lessonfinished':
            self.finish(_text(event.get('title')), event_time)
        elif op == 'notification' and isinstance(value.get('notifications'), list):
            for item in value['notifications'][:MAX_EVENTS]:
                if isinstance(item, dict):
                    self.notification(item, _event_time(item.get('dt')) or when)


class LiveClassroom:
    def __init__(self, base_url, cache_dir):
        self.origin = _site(base_url)
        self.cache_dir = cache_dir
        self.context = None
        self.pages = {}
        self.sockets = {}
        self.pending = set()
        self.rooms = OrderedDict()
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.active_lesson = ''
        self.lessons = {}
        self.list_valid = False
        self.next_listing = 0
        self.list_paths = LIST_PATHS
        self.closed = False

    def _lesson_id(self, url):
        if _site(url) == self.origin and self.origin:
            path = urlsplit(url).path
            if path.rstrip('/') == '/lesson/fullscreen/v3':
                return ''
            match = CLASSROOM_PATH.fullmatch(path)
            if match:
                return match[1]
        return ''

    def _room(self, lesson_id):
        room = self.rooms.get(lesson_id)
        if room is None:
            room = self.rooms[lesson_id] = _Room(lesson_id)
        self.rooms.move_to_end(lesson_id)
        if len(self.rooms) > MAX_ROOMS:
            self.rooms.popitem(last=False)
        return room

    def _attach(self, page):
        if self.closed or page in self.pages or page.is_closed() or len(self.pages) >= MAX_PAGES:
            return
        def on_socket(socket):
            self._attach_socket(page, socket)

        def on_navigate(frame):
            if frame == page.main_frame and (lesson_id := self._lesson_id(frame.url)):
                self.active_lesson = lesson_id
                self._room(lesson_id)

        def on_close():
            self._detach(page)

        self.pages[page] = listeners = {'websocket': on_socket, 'framenavigated': on_navigate, 'close': on_close}
        for name, listener in listeners.items():
            page.on(name, listener)
        if lesson_id := self._lesson_id(page.url):
            self.active_lesson = lesson_id
            self._room(lesson_id)

    def _detach(self, page):
        for name, listener in self.pages.pop(page, {}).items():
            page.remove_listener(name, listener)
        for socket, (owner, *_callbacks) in list(self.sockets.items()):
            if owner == page:
                self._detach_socket(socket)

    def _attach_socket(self, page, socket):
        if (self.closed or not self.origin or _site(socket.url, websocket=True) != self.origin
                or urlsplit(socket.url).path.rstrip('/') != '/wsapp' or len(self.sockets) >= MAX_SOCKETS):
            return
        lesson = self._lesson_id(page.url)
        if not lesson:
            return

        def receive(data):
            if not self.closed and self._lesson_id(page.url) == lesson:
                self._room(lesson).consume(data)

        def on_close(*_):
            self._detach_socket(socket)

        self.sockets[socket] = (page, receive, on_close)
        socket.on('framereceived', receive)
        socket.on('close', on_close)

    def _detach_socket(self, socket):
        listeners = self.sockets.pop(socket, None)
        if listeners:
            _, receive, on_close = listeners
            socket.remove_listener('framereceived', receive)
            socket.remove_listener('close', on_close)

    def _on_response(self, response):
        if self.closed or len(self.pending) >= 4 or _site(response.url) != self.origin or response.status != 200:
            return
        parts = urlsplit(response.url)
        if parts.path.rstrip('/') != PRESENTATION_PATH or response.request.method != 'GET':
            return
        match = re.search(r'(?:^|&)presentation_id=([A-Za-z0-9_-]{1,96})(?:&|$)', parts.query)
        if not match:
            return
        try:
            page = response.frame.page
        except PlaywrightError:
            return
        lesson = self._lesson_id(page.url)
        if page not in self.pages or not lesson or _site(response.frame.url) != self.origin:
            return
        task = asyncio.create_task(self._observe_presentation(response, page, lesson, match[1]))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def _observe_presentation(self, response, page, lesson, deck):
        try:
            async with asyncio.timeout(4):
                if await response.finished() or (await response.request.sizes())['responseBodySize'] > MAX_PRESENTATION_BYTES:
                    return
                content = await response.body()
            if len(content) > MAX_PRESENTATION_BYTES:
                return
            payload = json.loads(content)
            assets, problems = _assets_from_response(payload), _problems_from_response(payload)
        except (PlaywrightError, TimeoutError, ValueError, RecursionError):
            return
        if ((not assets and not problems) or self.closed or page.is_closed()
                or self._lesson_id(page.url) != lesson):
            return
        room = self._room(lesson)
        for problem in problems.values():
            room.problems[problem['id']] = problem
            room.problems.move_to_end(problem['id'])
        while len(room.problems) > MAX_PROBLEMS:
            room.problems.popitem(last=False)
        if not assets:
            return
        room.manifests[deck] = assets
        room.manifests.move_to_end(deck)
        if len(room.manifests) > 4:
            room.manifests.popitem(last=False)
        if not room.deck and len(room.manifests) == 1:
            room.deck = deck

    async def _list(self, page, catalog):
        if time.monotonic() < self.next_listing:
            return
        self.next_listing = time.monotonic() + LIST_INTERVAL
        try:
            async with asyncio.timeout(8):
                listing = await page.evaluate(LIST_SCRIPT, {'origin': self.origin, 'paths': self.list_paths})
        except (PlaywrightError, TimeoutError):
            listing = None
        active = {}
        self.list_valid = bool(listing) and not self.closed and _site(page.url) == self.origin
        if not self.list_valid:
            self.lessons = active
            return
        names = {str(row.get('classroom_id')): _text(row.get('name')) for row in catalog or () if isinstance(row, dict)}
        self.list_paths = tuple(dict.fromkeys((listing['path'], *LIST_PATHS)))
        for row in listing['rows']:
            row = _object(row)
            lesson = _identifier(row.get('lessonId'))
            if not lesson or row.get('role') in (1, 2, '1', '2'):
                continue
            cid, course = _identifier(row.get('classroomId')), _identifier(row.get('courseId'))
            class_name = _text(row.get('classroomName'))
            name = _text(row.get('courseName')) or names.get(cid) or class_name or f'课堂 {lesson}'
            route = '/lesson/fullscreen/' if row.get('isV3') is False else '/lesson/fullscreen/v3/'
            active[lesson] = {'id': lesson, 'name': name, 'course_id': course, 'classroom_id': cid,
                              'class_name': class_name, 'path': route + lesson}
            if lesson in self.rooms:
                self.rooms[lesson].title = name
        self.lessons = active

    async def _board(self, page, room):
        if room.ended or not self._lesson_id(page.url):
            return
        lesson, deck, current = room.lesson, room.deck, room.current
        pathname = urlsplit(page.url).path
        asset = room.manifests.get(deck, {}).get(current, ())
        request = {'origin': self.origin, 'pathname': pathname, 'asset': asset,
                   'current': None if room.from_board and not asset else current}
        try:
            async with asyncio.timeout(4):
                status = await page.evaluate(ATTENDANCE_SCRIPT, {'origin': self.origin, 'pathname': pathname})
                if status and status != room.attendance:
                    room.attendance = status
                    room.record('attendance', '课堂页面显示「' + status + '」', time.time(), (status,))
                before = await page.evaluate(BOARD_SCRIPT, request)
                if not before:
                    return
                index = before['index']
                key = (lesson, deck, index)
                source = _digest(before['src'])
                existing = self.cache.get(key)
                if existing and existing[1] == source:
                    if room.from_board and index != current:
                        room.show(deck, index, from_board=True)
                    return
                image = await page.screenshot(type='jpeg', quality=84, scale='css', caret='initial',
                                              clip=before['clip'], timeout=2300)
                after = await page.evaluate(BOARD_SCRIPT, request)
        except (PlaywrightError, TimeoutError):
            return
        if (self.closed or before != after or (room.deck, room.current) != (deck, current)
                or self._lesson_id(page.url) != lesson):
            return
        if self._cache_slide(key, source, _text(before['text'], 2000), image) and (current is None or room.from_board):
            room.show(deck, index, from_board=True)

    def _cache_slide(self, key, source, text, image):
        if (len(image) > MAX_JPEG_BYTES or not image.startswith(b'\xff\xd8') or
                not image.endswith(b'\xff\xd9')):
            return False
        filename = f'slide-{_digest(*key)}-{sha256(image).hexdigest()[:24]}.jpg'
        record = {'index': key[2], 'file': filename, 'text': text, 'presentation_id': key[1]}
        temporary = self.cache_dir / f'{filename}.tmp'
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            if key in self.cache:
                old, _, size = self.cache[key]
                if old['file'] == filename:
                    self.cache[key] = (record, source, size)
                    return True
                (self.cache_dir / old['file']).unlink(missing_ok=True)
                self.cache.pop(key)
                self.cache_bytes -= size
            while self.cache and (len(self.cache) >= MAX_SLIDES or self.cache_bytes + len(image) > MAX_CACHE_BYTES):
                stale_key = next(iter(self.cache))
                stale, _, size = self.cache[stale_key]
                (self.cache_dir / stale['file']).unlink(missing_ok=True)
                self.cache.pop(stale_key)
                self.cache_bytes -= size
            temporary.write_bytes(image)
            temporary.replace(self.cache_dir / filename)
        except OSError:
            return False
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        self.cache[key] = (record, source, len(image))
        self.cache_bytes += len(image)
        return True

    async def poll(self, page, catalog):
        if not self.closed and self.context is None:
            self.context = page.context
            self.context.on('page', self._attach)
            self.context.on('response', self._on_response)
        if self.closed or page.context != self.context:
            return self._snapshot(None, '课堂监测已停止。')
        for candidate in self.context.pages:
            self._attach(candidate)
        classroom_page = next((p for p in reversed(self.context.pages)
                               if self.active_lesson and self._lesson_id(p.url) == self.active_lesson), None)
        if classroom_page is None:
            classroom_page = next((p for p in reversed(self.context.pages) if self._lesson_id(p.url)), None)
        if classroom_page is not None:
            self.active_lesson = self._lesson_id(classroom_page.url)
        listing_page = next((p for p in (page, *self.context.pages) if _site(p.url) == self.origin), None)
        if listing_page is not None:
            await self._list(listing_page, catalog)
        else:
            self.list_valid = False
            self.lessons = {}
        room = self.rooms.get(self.active_lesson)
        if room and (listed := self.lessons.get(room.lesson)):
            room.title = listed['name']
        if room and classroom_page:
            await self._board(classroom_page, room)
            if room.ended:
                message = '课堂已结束。'
            elif self.cache and any(lesson == room.lesson and deck == room.deck for lesson, deck, _ in self.cache):
                message = '正在接收课堂事件和网页已显示的课件。'
            else:
                message = '已打开课堂，等待网页显示可识别的课件和课堂事件。'
        elif self.list_valid:
            message = '请在浏览器中打开课堂。' if self.lessons else '当前没有正在上课的课程。'
        elif listing_page:
            message = '暂未读取到开课清单，请检查网页登录状态或在官网打开课堂。'
        else:
            message = '请先在浏览器中打开并登录当前雨课堂站点。'
        result = self._snapshot(room, message)
        result['report_lesson'] = room.lesson if room else ''
        result['open_lesson'] = room.lesson if room and not room.ended and self._lesson_id(page.url) == room.lesson else ''
        return result

    def _snapshot(self, room, message):
        slides = [record.copy() for (lesson, deck, _), (record, _, _) in self.cache.items()
                  if room and (lesson, deck) == (room.lesson, room.deck)]
        return {'lessons': [row.copy() for row in self.lessons.values()] if not self.closed else [],
                'lessons_valid': self.list_valid and not self.closed,
                'title': (room.title or f'课堂 {room.lesson}') if room else '',
                'deck_id': _digest(room.lesson, room.deck) if room else '',
                'question_id': _digest(room.lesson, room.active_problem, room.problem_time, room.current)
                               if room and not room.ended else '',
                'events': sorted((event.copy() for event in room.events), key=lambda event: event['time']) if room else [],
                'slides': sorted(slides, key=lambda row: row['index']),
                'current': room.current if room else None, 'deadline': room.deadline if room else None,
                'message': message}

    async def close(self):
        self.closed = True
        if self.context:
            self.context.remove_listener('page', self._attach)
            self.context.remove_listener('response', self._on_response)
            self.context = None
        for page in list(self.pages):
            self._detach(page)
        tasks = list(self.pending)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.rooms.clear()
        self.lessons.clear()
        self.cache.clear()
        self.cache_bytes = 0
