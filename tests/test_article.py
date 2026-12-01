import asyncio
import json
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from browser.edge_manager import EdgeManager
from browser.site_adapter import SiteAdapter
from core.config import load_config
from core.errors import AdaptationRequired
from core.logging_setup import make_logger
from core.store import Store
from handler.article import ArticleHandler
from task.executor import execute
from task.scanner import scan
from tests.mock_site import MockSite
from tests.test_edge import config_for


def test_existing_article_config_uses_directory_for_office_preview(tmp_path):
    legacy = '/v2/web/lms/{classroom_id}/graph/{leaf_id}'
    app_root = Path(__file__).resolve().parents[1]
    old_config = (app_root / 'config' / 'config.yaml').read_text(encoding='utf-8')
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config' / 'config.yaml').write_text(
        old_config.replace("article_path_template: ''", f'article_path_template: {legacy}'), encoding='utf-8')
    assert load_config(tmp_path)['article_path_template'] == ''

    async def scenario(site):
        config = config_for(tmp_path, site.url)
        config.update(article_path_template=load_config(tmp_path)['article_path_template'])
        browser = EdgeManager(config)
        progress = Store(tmp_path)
        progress.select_courses(['10'], '7')
        progress.set('desired', 'scan')
        try:
            await browser.start()
            await browser.page.goto(site.url + '/login')
            adapter = SiteAdapter(browser, config)
            await scan(adapter, progress, config, make_logger(tmp_path, 'article'))
            task = next(row for row in progress.rows() if row['kind'] == 'article')
            assert task['leaf_id'] == '2' and not (await adapter.status(task))[0]
            directory = '''<a href="/wrong">测试图文</a>
                <div class="is-custom-leaf" id="custom-20_2">
                    <a class="title" href="/ai-workspace/lms-graph/10/graph/2" target="_blank">测试图文</a>
                </div>'''
            article = '''<aside class="nav-list"><button onclick="fetch('/wrong',{method:'POST'})">我已阅读</button></aside>
                <div class="lms-graph-article"><div class="graph-wrap"><div class="scroll-container">
                    <div class="main-text-attachment"><div class="attachment-wrap section"><div class="preview-content">
                        <iframe src="https://view.officeapps.live.com/op/view.aspx"></iframe>
                    </div></div></div>
                </div></div></div><script>fetch('/observed-read', {method:'POST'})</script>'''
            async def html(route, body):
                await route.fulfill(body=body, content_type='text/html; charset=utf-8')

            async def directory_route(route):
                await html(route, directory)

            async def reading_route(route):
                await html(route, article)

            async def preview_route(route):
                await html(route, '<button onclick="parent.postMessage(\'unexpected click\',\'*\')">我已阅读</button>')

            await browser.context.route('**/v2/web/studentLog/**', directory_route)
            await browser.context.route('**/ai-workspace/lms-graph/**', reading_route)
            await browser.context.route('https://view.officeapps.live.com/**', preview_route)
            progress.set('desired', 'run')
            evidence = await execute(task, adapter, browser, progress, config)
            assert json.loads(evidence)['value'] == 1
            assert browser.page.url.endswith('/ai-workspace/lms-graph/10/graph/2')
            assert progress.get('current')['reading_progress'] == 1
            assert [path for method, path in site.requests if method == 'POST'] == ['/observed-read']
            assert not any(path.startswith(('/wrong', '/v2/web/lms/')) for _, path in site.requests)
        finally:
            await browser.close()

    with MockSite() as site:
        site.delay = 0
        asyncio.run(scenario(site))


def test_nested_article_scrolls_through_images_and_scopes_confirmation(tmp_path):
    async def scenario(site):
        config = config_for(tmp_path, site.url)
        task = dict(classroom_id='10', leaf_id='2', kind='article')
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await browser.new_page()
                await page.route('**/article-image.svg', lambda route: route.fulfill(
                    body='<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"/>',
                    content_type='image/svg+xml'))
                await page.goto(site.url)
                await page.set_content('''<aside><button onclick="window.wrong=1">我已阅读</button></aside>
                    <div class="lms-graph-article"><div class="graph-wrap">
                    <div class="scroll-container" style="height:180px;overflow:auto">
                        <div class="content-wrap"><div class="online-doc">
                            <div style="height:310px">Editor heading</div>
                            <iframe style="height:145px" srcdoc="&lt;article&gt;
                                &lt;div id='inner' style='height:120px;overflow:auto'&gt;
                                    &lt;p&gt;First sentence&lt;/p&gt;&lt;div style='height:290px'&gt;&lt;/div&gt;
                                    &lt;img loading='lazy' width='20' height='20' src='/article-image.svg'&gt;
                                    &lt;p&gt;End of the lesson&lt;/p&gt;
                                &lt;/div&gt;&lt;/article&gt;"></iframe>
                        </div></div>
                        <button onclick="window.correct=(window.correct||0)+1">我已阅读</button>
                        <div class="module-forum" style="height:300px">
                            <button onclick="window.wrong=1">完成阅读</button>
                        </div>
                    </div></div></div>''')
                await page.evaluate(f"history.replaceState(null, '', '/ai-workspace/lms-graph/10/graph/{task['leaf_id']}')")
                handler = ArticleHandler(page, config, task)
                for _ in range(20):
                    handler.next_step = 0
                    state = await handler.tick()
                    if state['ready']:
                        break
                assert state['ready'] and state['reading_progress'] == 1, state
                assert await page.frames[1].locator('img').evaluate('e => e.complete && e.naturalWidth > 0')
                assert await page.frames[1].locator('#inner').evaluate('e => e.scrollTop') > 190
                assert await page.locator('.scroll-container').evaluate('e => e.scrollTop') > 240
                assert await page.evaluate('[window.correct || 0, window.wrong || 0]') == [1, 0]

                await page.evaluate("history.replaceState(null, '', '/ai-workspace/lms-graph/10/graph/3')")
                unsafe = ArticleHandler(page, config, task)
                unsafe.started -= config['navigation_timeout_seconds'] + 1
                with pytest.raises(AdaptationRequired, match='课程和任务编号'):
                    await unsafe.tick()
                assert await page.evaluate('[window.correct || 0, window.wrong || 0]') == [1, 0]
            finally:
                await browser.close()

    with MockSite() as site:
        asyncio.run(scenario(site))
