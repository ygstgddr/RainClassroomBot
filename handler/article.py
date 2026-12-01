import time
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from browser.article_page import (ARTICLE_ATTACHMENT, ARTICLE_BODY_SELECTORS, ARTICLE_FINISH_LABELS,
                                  ARTICLE_SCOPE, article_route, office_preview)
from browser.visibility import ON_SCREEN, visible_security_challenge
from core.errors import AdaptationRequired, LoginRequired, RetryableError


VISIBLE = '''el => {
    for (let node = el; node; node = node.parentElement) {
        const style = getComputedStyle(node);
        if (style.display === 'none' || style.visibility !== 'visible' || Number(style.opacity) <= 0.01 ||
                node.hidden || node.inert || node.getAttribute('aria-hidden') === 'true') return false;
    }
    const bounds = el.getBoundingClientRect();
    return bounds.width >= 2 && bounds.height >= 2;
}'''


ARTICLE_GEOMETRY = '''(article, advance) => {
    const images = [...article.querySelectorAll('img')].filter(img => img.getClientRects().length);
    const chars = article.innerText?.trim().length || 0;
    const hasContent = chars > 0 || images.length > 0 || article.tagName === 'IFRAME';
    const isScrollable = node => node.clientHeight > 0 && node.scrollHeight > node.clientHeight + 3 &&
        (node === document.scrollingElement || /^(auto|scroll|overlay)$/.test(getComputedStyle(node).overflowY));
    const viewportHeight = node => node === document.scrollingElement ? innerHeight : node.clientHeight;
    const areas = [];
    const add = (node, content) => {
        if (!isScrollable(node)) return;
        const height = viewportHeight(node);
        const rect = node.getBoundingClientRect();
        const contentRect = content.getBoundingClientRect();
        const viewportTop = node === document.scrollingElement ? 0 : rect.top + node.clientTop;
        const end = node === content ? node.scrollHeight - height :
            Math.max(0, Math.min(node.scrollHeight - height, node.scrollTop + contentRect.bottom - viewportTop - height));
        areas.push({node, height, end, top: node.scrollTop});
    };
    for (let node = article; node; node = node.parentElement) add(node, article);
    areas.reverse();
    // The reader can contain its own viewport, for example an inline document editor.
    for (const element of article.querySelectorAll('div,section,main,article')) {
        if (element.clientHeight >= 60 && element.getClientRects().length &&
                (element.innerText?.trim() || element.querySelector('img'))) add(element, element);
    }
    const remaining = areas.filter(area => area.end - area.top > 3);
    const next = remaining[0];
    if (advance && hasContent && next) {
        next.node.scrollTop = Math.min(next.end, next.top + Math.max(16, next.height * 0.75));
    }
    const extent = areas.reduce((sum, area) => sum + area.end, 0);
    const visited = areas.reduce((sum, area) => sum + Math.min(area.end, area.top), 0);
    const vh = next?.height || innerHeight;
    return {hasContent, atEnd: !next, progress: extent > 0 ? visited / extent : 1,
        unloaded: images.some(img => !img.complete || !img.naturalWidth),
        visibleChars: chars * Math.min(1, vh / Math.max(vh, article.scrollHeight, extent))};
}'''


class ArticleHandler:
    def __init__(self, page, config, task):
        self.page, self.config, self.task = page, config, task
        self.selectors = (*ARTICLE_BODY_SELECTORS, *config.get('article_selectors', ()))
        self.started = self.next_step = time.monotonic()
        self.ready = False
        self.bottom_passes = 0
        self.images_waiting_since = None
        self.scroll_waiting_since = None
        self.previous_progress = None

    async def _article_frame(self):
        matches = []
        for frame in self.page.frames:
            if await visible_security_challenge(frame):
                raise LoginRequired('网站要求安全验证，请完成滑块验证后继续')
            if not article_route(frame.url, self.config, self.task):
                continue
            current = frame
            while current.parent_frame is not None:
                if not await (await current.frame_element()).evaluate(ON_SCREEN):
                    break
                current = current.parent_frame
            if current.parent_frame is None:
                matches.append(frame)
        if len(matches) > 1:
            raise AdaptationRequired('同时检测到多个可见图文页面，无法唯一确认正文')
        return matches[0] if matches else None

    async def _body(self, frame):
        for selector in self.selectors:
            elements = [item for item in await frame.locator(selector).all() if await item.evaluate(VISIBLE)]
            if len(elements) > 1:
                raise AdaptationRequired('检测到多个可见图文正文，无法唯一确认阅读位置')
            if elements:
                return elements[0]
        return None

    async def _reader(self, frame, body):
        if body is not None:
            # Embedded reader frames are eligible only under this task's verified body.
            nested = []
            origin = urlsplit(self.config['base_url'])
            for iframe in await body.locator('iframe').all():
                if not await iframe.evaluate(VISIBLE):
                    continue
                element = await iframe.element_handle(timeout=1000)
                try:
                    child = await element.content_frame()
                finally:
                    await element.dispose()
                if child is None:
                    continue
                source = urlsplit(child.url)
                if child.url == 'about:srcdoc' or (source.scheme, source.netloc) == (origin.scheme, origin.netloc):
                    nested.append((await self._body(child) or child.locator('body'), iframe))
            if len(nested) > 1:
                raise AdaptationRequired('检测到多个图文阅读框，无法唯一确认阅读位置')
            if nested:
                reader, iframe = nested[0]
                return reader, iframe, False
            return body, None, False

        # An attachment-only graph can display an Office preview in its own attachment section.
        # Treat it as a single visible preview; never use controls inside this foreign frame.
        previews = [item for item in await frame.locator(ARTICLE_ATTACHMENT).all()
                    if await item.evaluate(VISIBLE) and office_preview(await item.evaluate('el => el.src'))]
        if len(previews) == 1:
            return previews[0], None, True
        return None, None, False

    async def _finish(self, body):
        if body is None:
            return True
        scope = body.locator(ARTICLE_SCOPE)
        if not await scope.count():
            scope = body
        buttons = []
        labels = self.config.get('article_finish_labels', ARTICLE_FINISH_LABELS)
        for label in ARTICLE_FINISH_LABELS:
            if label not in labels:
                continue
            for button in await scope.get_by_role('button', name=label, exact=True).all():
                belongs_to_article = await button.evaluate('''el => !el.closest(`form, [role="dialog"], .nav-list,
                    .attachment-wrap, .module-forum, .publish-forum`)''')
                if belongs_to_article and await button.evaluate(VISIBLE):
                    buttons.append(button)
        if len(buttons) > 1:
            raise AdaptationRequired('检测到多个图文阅读确认按钮，已暂停操作')
        if buttons:
            if not await buttons[0].is_enabled():
                return False
            await buttons[0].click(timeout=3000)
        return True

    async def tick(self):
        if self.ready:
            return self._state('等待服务器确认', 1)
        try:
            return await self._read()
        except PlaywrightError as exc:
            # A navigation can invalidate a frame or replace the DOM between probes.
            if 'detached' not in str(exc).lower() and 'execution context was destroyed' not in str(exc).lower():
                raise
            self.bottom_passes = 0
            return self._state('等待图文页面重新加载')

    def _state(self, phase, progress=0):
        return {'phase': phase, 'ready': self.ready, 'reading_progress': progress}

    async def _read(self):
        frame = await self._article_frame()
        now = time.monotonic()
        if frame is None:
            if now - self.started > self.config['navigation_timeout_seconds']:
                raise AdaptationRequired('未打开与课程和任务编号匹配的图文页面')
            return self._state('等待核对图文任务页面')
        body = await self._body(frame)
        target, frame_element, preview = await self._reader(frame, body)
        if target is None:
            if now - self.started > self.config['navigation_timeout_seconds']:
                raise AdaptationRequired('已打开图文任务，未发现可阅读的正文或受支持的预览')
            return self._state('等待图文正文或预览')

        advance = now >= self.next_step
        # Bring the embedded reader into view using its enclosing article scroll area first.
        outer = await frame_element.evaluate(ARTICLE_GEOMETRY, advance) if frame_element else None
        data = (await target.evaluate(ARTICLE_GEOMETRY, advance)
                if outer is None or outer['atEnd'] else outer)
        if not data['hasContent']:
            if now - self.started > self.config['navigation_timeout_seconds']:
                raise AdaptationRequired('图文正文已打开但没有加载可阅读内容')
            return self._state('等待图文内容加载')

        if data['atEnd'] and data['unloaded']:
            self.bottom_passes = 0
            self.images_waiting_since = self.images_waiting_since or now
            if now - self.images_waiting_since > self.config['video_stall_seconds']:
                raise RetryableError('图文图片未成功加载')
            return self._state('等待图文图片加载', data['progress'])
        self.images_waiting_since = None
        if advance:
            if data['atEnd']:
                self.bottom_passes += 1
                self.scroll_waiting_since = None
            else:
                self.bottom_passes = 0
                if self.scroll_waiting_since is None or self.previous_progress != data['progress']:
                    self.scroll_waiting_since = now
                elif now - self.scroll_waiting_since > self.config['video_stall_seconds']:
                    raise RetryableError('图文正文滚动位置未变化')
            self.previous_progress = data['progress']
            duration = data['visibleChars'] / self.config['reading_characters_per_minute'] * 60
            self.next_step = now + max(2, min(45, duration))
        if advance and self.bottom_passes >= 2:
            if not preview and not await self._finish(body):
                return self._state('等待图文阅读确认按钮可用', data['progress'])
            self.ready = True
            return self._state('等待服务器确认', 1)
        return self._state('图文附件预览中' if preview else '阅读滚动中', data['progress'])
