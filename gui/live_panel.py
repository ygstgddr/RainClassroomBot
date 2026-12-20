"""UI projection for the current classroom. Only the worker owns the page."""
import base64
from collections import deque
import json
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

from PIL import Image

from core.live_monitor import session_key
from gui.live_notes import LiveNotes
from core.assessment_credentials import load_key


def lesson_path(item):
    path = item.get('path', '')
    match = re.fullmatch(r'/lesson/fullscreen/(?:v3/)?([A-Za-z0-9_-]{1,96})', path or '')
    return path if match and match[1] == str(item['id']) else ''


def slide_path(root, report, slide):
    cache = report.get('cache', '')
    name = slide.get('file', '')
    if (not re.fullmatch(r'live-[\w-]+', cache)
            or not re.fullmatch(r'[\w.-]+\.jpg', name or '', re.I)):
        raise ValueError('课件页尚未同步')
    path = root / cache / name
    if (path.resolve().parent != root.resolve() / cache or not path.is_file()
            or path.stat().st_size > 15 * 1024 * 1024):
        raise ValueError('课件缓存已失效，请重新同步')
    return path


def save_slides(paths, title, folder, fmt):
    """Append one page at a time. Publish only a complete export."""
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[^\w -]', '_', title).strip()[:48] or '课堂课件'
    stamp = time.strftime('%Y%m%d-%H%M%S')
    with tempfile.NamedTemporaryFile(dir=folder, suffix='.tmp', delete=False) as handle:
        temp = Path(handle.name)
    target = folder / f'{stem}-{stamp}-{uuid.uuid4().hex[:6]}.{fmt}'
    try:
        if fmt == 'jpg':
            shutil.copyfile(paths[0], temp)
        else:
            for i, path in enumerate(paths):
                with Image.open(path, formats=['JPEG']) as image:
                    if image.width * image.height > 16000000:
                        raise ValueError('课件图像过大，请逐页保存')
                    with image.convert('RGB') as rgb:
                        rgb.save(temp, 'PDF', append=i > 0, title=stem, resolution=144, quality=92)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target


class LivePanel:
    def __init__(self, owner):
        self.owner = owner
        self.notes = LiveNotes(credential_root=owner.assessment._credential_root)
        self.seen = deque(maxlen=512)
        self.scope = ''
        self.exporting = threading.Lock()

    def reset(self):
        self.notes.reset()
        self.scope = ''
        self.seen.clear()

    def _notify(self, title, sound):
        scope = self.scope

        def deliver():
            if not scope or self.scope != scope:
                return
            try:
                self.owner.background.notify(title, sound)
            except Exception:
                self.owner._notify(title)
        try:
            self.owner.embedded_browser._post(deliver)
        except Exception:
            self.owner._notify(title)

    def _context(self, meta):
        account = str((meta.get('account') or {}).get('id') or '')
        session = meta.get('authenticated_session')
        ui = self.owner
        if (not ui.embedded_browser or not ui.watchdog or not ui._alive() or ui.switching
                or ui.closing or ui._login_gate or not session or ui._login_session != session
                or meta.get('desired') in ('login', 'shutdown')):
            return '', '', {}, {}
        settings = meta.get('live_settings') or {}
        if settings.get('account') != account or settings.get('session') != session:
            settings = {}
        run = session_key(settings, account, session)
        report = meta.get('live_report') or {}
        return account, session, settings, report if run and report.get('run') == run else {}

    def snapshot(self, meta):
        account, _, settings, report = self._context(meta)
        enabled = bool(settings.get('run'))
        scope = report.get('scope', '')
        if not enabled and (self.scope or self.seen):
            self.reset()
        elif self.scope != scope:
            self.notes.reset()
            self.scope = scope
        events = list(report.get('starts', [])) + list(report.get('events', []))
        events.sort(key=lambda item: item['time'])
        fresh = []
        for event in events:
            if event['kind'] not in ('start', 'pick', 'question', 'notice', 'attendance'):
                continue
            if event['kind'] == 'start' and event not in report.get('starts', []):
                continue
            key = (event['kind'], event['id'], event['time'])
            if key not in self.seen:
                self.seen.append(key)
                if abs(time.time() - event['time']) <= 30:
                    fresh.append(event['title'])
        if fresh and settings.get('notify'):
            self._notify(' · '.join(fresh[-3:]), settings.get('sound'))
        auto = meta.get('live_auto') or {}
        state = meta.get('live_auto_state') or {}
        lesson = report.get('open_lesson', '')
        active = bool(enabled and auto.get('run') == settings.get('run'))
        if (not enabled or state.get('run') != settings.get('run')
                or state.get('lesson') != report.get('report_lesson', lesson)):
            state = {}
        return {
            'open_lesson': lesson, 'auto': {'enabled': active,
                'message': state.get('message', '') if active and auto.get('nonce') == state.get('nonce') else '',
                'history': state.get('history', [])},
            'enabled': enabled, 'available': bool(account), 'scope': scope,
            'notify': settings.get('notify', True), 'sound': settings.get('sound', False),
            'lessons': [dict(id=item['id'], name=item['name'], class_name=item.get('class_name', ''),
                             can_open=bool(lesson_path(item))) for item in report.get('lessons', [])],
            'title': report.get('title', ''), 'deadline': report.get('deadline'),
            'question_id': report.get('question_id', ''),
            'current': report.get('current'),
            'slides': [{'index': row['index'], 'text': row.get('text', '')[:300]}
                       for row in report.get('slides', [])],
            'events': [{k: row[k] for k in ('id', 'kind', 'title', 'time')} for row in events[-120:]],
            'message': report.get('message') or ('正在同步课堂…' if enabled else ''),
            'ai': self.notes.snapshot(scope),
        }

    def _read(self):
        with self.owner.store.db() as db:
            rows = db.execute("SELECT key,value FROM meta WHERE key IN "
                              "('account','authenticated_session','desired','live_settings','live_report')")
            return self._context({key: json.loads(value) for key, value in rows})

    def _settings(self, payload, account, session, old):
        if set(payload) != {'enabled', 'sound', 'notify'} or any(type(v) is not bool for v in payload.values()):
            raise ValueError('课堂监测设置无效')
        run = (old.get('run') or uuid.uuid4().hex) if payload['enabled'] else ''
        store = self.owner.store
        with store.db() as db:
            store._set_meta(db, 'live_settings', dict(account=account, session=session,
                            run=run, notify=payload['notify'], sound=payload['sound']))
            if not run:
                store._set_meta(db, 'live_auto', {})
                store._set_meta(db, 'live_auto_state', {})
                store._set_meta(db, 'live_report', {})
                self.reset()
        return {'ok': True}

    def action(self, name, payload):
        account, session, settings, report = self._read()
        if not account:
            raise ValueError('请在工作台登录后使用实时课堂')
        if name == 'live_settings':
            return self._settings(payload, account, session, settings)
        if name == 'live_auto' and payload == {'enabled': False}:
            self.owner.store.set('live_auto', {})
            return {'ok': True, 'message': '已停止自动答题。'}
        scope = report.get('scope')
        if not scope or payload.get('scope') != scope:
            raise ValueError('课堂已更新，请重新选择')
        if name == 'live_auto':
            lesson = report.get('open_lesson')
            if (not lesson or payload != dict(scope=scope, enabled=True, lesson=lesson)
                    or payload.get('enabled') is not True):
                raise ValueError('请先在学习浏览器打开当前课堂。')
            if self.owner._busy():
                raise ValueError('请先暂停学习任务并结束打字或其他答题操作。')
            if not load_key(self.owner.assessment._credential_root()):
                raise ValueError('请在浏览器的答题工作台设置中保存 DeepSeek API Key。')
            self.owner.store.set('live_auto', dict(run=settings['run'], lesson=lesson, nonce=uuid.uuid4().hex))
            return {'ok': True, 'message': '已为本节课开启自动答题与提交。'}
        if name in ('live_question', 'live_submit'):
            if self.owner.store.get('live_auto'):
                raise ValueError('请先关闭自动答题再手动操作。')
            if self.owner._busy():
                raise ValueError('请先暂停当前任务并结束打字，再进行课堂操作。')
            dog = self.owner.watchdog
            context = dict(scope=scope, run=settings['run'])
            if name == 'live_question' and set(payload) == {'scope'}:
                return dog.classroom_action(dict(context, op='read'))
            answers = payload.get('answers')
            if (name != 'live_submit' or set(payload) != {'scope','token','answers','confirmed'}
                    or payload.get('confirmed') is not True or not isinstance(payload.get('token'), str)
                    or not re.fullmatch(r'[0-9a-f]{32}', payload['token'])
                    or not isinstance(answers, list) or not 1 <= len(answers) <= 32
                    or not all(type(v) is int or (type(v) is str and len(v) <= 4000) for v in answers)
                    or len(json.dumps(answers, ensure_ascii=False).encode('utf8')) > 24000):
                raise ValueError('请检查答案并确认提交。')
            return dog.classroom_action(dict(context, op='submit', token=payload['token'], answers=answers))
        if name == 'live_open':
            item = next((row for row in report['lessons'] if row['id'] == payload.get('id')), None)
            if not item or not lesson_path(item) or set(payload) != {'scope', 'id'}:
                raise ValueError('请在学习浏览器中选择当前课堂')
            if self.owner._busy():
                raise ValueError('请先暂停当前任务，再打开课堂')
            site = urlsplit(self.owner.active_site)
            target = f'{site.scheme}://{site.netloc}' + lesson_path(item)
            self.owner._action('browser_command', {'command': 'go', 'url': target})
            return {'ok': True, 'navigate': 'browser'}
        index = payload.get('index')
        if type(index) is not int or index < 0:
            raise ValueError('请选择课件页')
        if name == 'live_ask' and set(payload) == {'scope', 'index', 'question'}:
            root = self.owner.store.path.parent
            self.notes.ask(scope, payload['question'], index, report,
                           resolve_image=lambda slide: slide_path(root, report, slide))
            return {'ok': True}
        if name not in ('live_export', 'live_image'):
            raise ValueError('不支持的课堂操作')
        slides = sorted((s for s in report.get('slides', []) if not index or s['index'] == index),
                        key=lambda row: row['index'])
        if not slides:
            raise ValueError('课件页尚未同步')
        paths = [slide_path(self.owner.store.path.parent, report, s) for s in slides]
        if name == 'live_image' and index and set(payload) == {'scope', 'index'}:
            return {'ok': True, 'image': 'data:image/jpeg;base64,' + base64.b64encode(paths[0].read_bytes()).decode('ascii')}
        fmt = payload.get('format')
        if (name != 'live_export' or set(payload) != {'scope', 'index', 'format'}
                or fmt not in ('jpg', 'pdf') or (fmt == 'jpg' and not index)):
            raise ValueError('请选择单页图片或课件 PDF')
        if not self.exporting.acquire(blocking=False):
            raise ValueError('正在导出，请稍候')
        try:
            path = save_slides(paths, report.get('title', ''), Path.home() / 'Downloads' / '雨课堂课件', fmt)
            return {'ok': True, 'message': f'已导出 {len(paths)} 页至 {path}'}
        finally:
            self.exporting.release()
