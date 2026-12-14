"""Read-only classroom monitoring alongside the existing Edge worker."""
import asyncio
import json
import logging
import tempfile
import time
import uuid
from pathlib import Path

log = logging.getLogger(__name__)


def session_key(settings, account, login):
    if login and account and settings.get('account') == account and settings.get('session') == login:
        return settings.get('run', '')
    return ''


class LiveMonitor:
    def __init__(self, store, config):
        self.store = store
        self.config = config
        self.run = ''
        self.feed = self.cache = None
        self.deck = self.scope = None
        self.previous = None
        self.starts = []
        self.actions = None

    async def dispatch(self, page, typing_active=False):
        pipe = self.config.get('live_pipe')
        if pipe is None or not pipe.poll():
            return
        nonce, expires, command = pipe.recv()
        try:
            if typing_active or not page or time.monotonic() > expires:
                raise ValueError('课堂操作已过期或浏览器忙，请重新检查。')
            if self.actions is None:
                from browser.live_interaction import ClassroomActions
                self.actions = ClassroomActions()
            response = await asyncio.wait_for(self.actions.execute(page, self, command), 10)
        except ValueError as exc:
            response = {'ok': False, 'message': str(exc)}
        except Exception:
            response = {'ok': False, 'uncertain': True, 'message': '网页未返回确认，请到官方课堂核对结果。'}
        pipe.send((nonce, response))

    async def close(self):
        if self.actions:
            await self.actions.clear()
        if self.feed:
            try:
                await self.feed.close()
            finally:
                self.feed = None
                self.cache.cleanup()
                self.cache = None
                self.store.set('live_report', {})
        self.run = ''
        self.previous = None
        self.starts.clear()
        self.deck = self.scope = None

    def active_run(self, settings):
        if not settings.get('run'):
            return ''
        account = str((self.store.get('account') or {}).get('id', ''))
        login = self.store.get('authenticated_session')
        if login != self.config.get('login_session') or self.store.get('desired') in ('login', 'shutdown'):
            return ''
        return session_key(settings, account, login)

    async def tick(self, page):
        settings = self.store.get('live_settings') or {}
        run = self.active_run(settings)
        if settings.get('run') and not run:
            # Disallow resuming an earlier monitoring run after re-login, even
            # if the same account comes back. Keep a newer UI choice intact.
            with self.store.db() as db:
                removed = db.execute("DELETE FROM meta WHERE key='live_settings' AND value=?",
                                     (json.dumps(settings, ensure_ascii=False),))
                if removed.rowcount:
                    self.store._set_meta(db, 'live_report', {})
        if run != self.run:
            await self.close()
            if run:
                from browser.live_classroom import LiveClassroom
                self.cache = tempfile.TemporaryDirectory(prefix='live-', dir=self.store.path.parent,
                                                         ignore_cleanup_errors=True)
                self.feed = LiveClassroom(self.config['base_url'], Path(self.cache.name))
                self.run = run
        if not run or not page or page.is_closed():
            return
        catalog = self.store.get('course_catalog:' + settings['account'], [])
        report = await asyncio.wait_for(self.feed.poll(page, catalog), timeout=22)
        if self.active_run(self.store.get('live_settings') or {}) != run:
            await self.close()
            return
        if report.get('lessons_valid', True):
            current = {item['id'] for item in report['lessons']}
            if self.previous is not None:
                for lesson in report['lessons']:
                    if lesson['id'] not in self.previous:
                        self.starts.append(dict(id='start-' + lesson['id'], kind='start',
                                                title=lesson['name'] + ' 开始上课', time=time.time()))
                self.starts = self.starts[-24:]
            self.previous = current
        deck = report.get('deck_id') or ''
        if self.deck != deck:
            self.deck = deck
            self.scope = uuid.uuid4().hex
        self.store.set('live_report', dict(report, run=run, scope=self.scope, starts=self.starts,
                                           cache=Path(self.cache.name).name))

    async def watch(self, browser):
        try:
            while True:
                try:
                    await self.tick(browser.page)
                except Exception as exc:
                    log.warning('Classroom refresh failed (%s)', type(exc).__name__)
                    if self.run:
                        report = self.store.get('live_report') or {}
                        if report.get('run') != self.run:
                            report = {'run': self.run}
                        report.update(message='课堂暂时无法同步，稍后自动重试', lessons=[])
                        self.store.set('live_report', report)
                await asyncio.sleep(2)
        finally:
            await self.close()
