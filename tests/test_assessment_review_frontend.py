"""Render the per-question review in Edge with a fictional assessment bridge."""
import asyncio

from playwright.async_api import async_playwright

from tests.test_tools_frontend import display_snapshot, open_page


def test_resume_button_signals_the_waiting_agent_instead_of_starting_a_second_one():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        snapshot['browser'] = dict(enabled=True, phase='ready', can_navigate=True)
        assessment = snapshot['assessment'] = dict(available=True, has_key=True, phase='idle')
        async with async_playwright() as engine, await engine.chromium.launch(channel='msedge') as browser:
            page = await open_page(browser, snapshot, actions)
            await page.locator('[data-page=browser]').click()
            await page.locator('#browser-assessment-tools').click()
            await page.wait_for_function('!RainUI.getState().pending')
            assessment.update(operation='agent', exercise_wait='请完成验证后继续')
            snapshot['state']['busy'] = True
            await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
            button = page.locator('#assessment-read-started')
            assert '已验证，继续' in await button.inner_text()
            assert await button.is_enabled()
            await button.click(timeout=3000)
            await page.wait_for_function('!RainUI.getState().pending')
            assert ('assessment_resume_exercise', {}) in actions
            assert not any(name=='assessment_run_current' for name, _ in actions)
    asyncio.run(scenario())


def test_review_checklist_keeps_question_actions_and_page_status_separate():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        snapshot['browser'] = dict(enabled=True, phase='ready', can_navigate=True)
        assessment = snapshot['assessment'] = dict(available=True, has_key=True, phase='idle')
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                await page.set_viewport_size({'width': 900, 'height': 660})
                await page.locator('[data-page=browser]').click()
                await page.locator('#browser-assessment-tools').click()
                await page.wait_for_function('!RainUI.getState().pending')
                assert await page.locator('#assessment-review-tab').is_hidden()

                items = [dict(id=str(index), label=f'第 {index} 题', status=status,
                              message=f'{message} <img src=x>', can_locate=True, can_retry=retry)
                         for index, (status, message, retry) in enumerate([
                             ('filled', '题页已显示答案', False), ('withheld', '独立复核不一致', True),
                             ('failed', '网页控件未确认', True), ('missing', '没有收到候选答案', True),
                             ('manual', '题干缺图', False), ('saved', '网站已确认保存此题', False),
                         ], 1)]
                receipt = assessment['review_receipt'] = dict(
                    receipt_id='review-1', items=items,
                    page_save=dict(state='unverified', message='未确认网站已保存。'),
                    submission=dict(state='blocked', message='仍有题目需要处理。'),
                )
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                view = page.locator('#assessment-review-view')
                tab = page.locator('#assessment-review-tab')
                assert await view.is_visible()
                assert await tab.get_attribute('aria-pressed') == 'true'
                assert await page.locator('#assessment-review-count').inner_text() == '4'
                assert await page.locator('#assessment-review-save').inner_text() == '未确认保存'
                assert await page.locator('#assessment-review-submission').inner_text() == '待处理'
                entries = view.locator('.assessment-review-item')
                assert await entries.locator('summary strong').all_text_contents() == [
                    '第 2 题', '第 3 题', '第 4 题', '第 5 题', '第 1 题', '第 6 题',
                ]
                assert await entries.locator('.assessment-review-status').all_text_contents() == [
                    '复核未通过', '填写失败', '未作答', '需手动处理', '已填入', '已保存',
                ]
                assert await page.locator('.assessment-review-item.needs-review').count() == 4

                failing = view.locator('details[data-question-id="3"]')
                await failing.locator('summary').press('Enter')
                assert '网页控件未确认 <img src=x>' in await failing.inner_text()
                assert not await failing.locator('img').count()
                locate = failing.get_by_role('button', name='定位题目 · 第 3 题')
                retry = failing.get_by_role('button', name='仅重试此题 · 第 3 题')
                await locate.click()
                await page.wait_for_function('!RainUI.getState().pending')
                assert actions[-1] == ('assessment_locate_question', {'id': '3', 'receipt_id': 'review-1'})

                await page.locator('#assessment-model-toggle').click()
                await page.get_by_role('menuitemradio', name='V4 Pro').click()
                await page.locator('#assessment-web').check()
                await retry.click()
                await page.wait_for_function('!RainUI.getState().pending')
                assert actions[-1] == ('assessment_retry_question', {
                    'id': '3', 'receipt_id': 'review-1', 'model': 'deepseek-v4-pro',
                    'effort': 'high', 'web_search': True,
                })
                assert [name for name, _ in actions if name != 'browser_layout'] == [
                    'assessment_console', 'assessment_locate_question', 'assessment_retry_question',
                ]

                assessment['operation'] = 'retry'
                receipt['active_question_id'] = '3'
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert await locate.is_disabled() and await retry.is_disabled()
                assert await failing.get_by_text('正在重试此题…').is_visible()
                del assessment['operation'], receipt['active_question_id']
                items[2].update(status='filled', message='已在题页中确认写入',
                                answer_preview='选项 B\n<em>保持原样</em>', can_retry=False)
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert await failing.evaluate('el => el.open')
                assert await failing.locator('.assessment-review-status').inner_text() == '已填入'
                assert await failing.locator('.assessment-review-answer span').inner_text() == '选项 B\n<em>保持原样</em>'
                assert not await failing.locator('em').count()
                assert await page.locator('#assessment-review-count').inner_text() == '3'
                assert await retry.count() == 0
                assert await page.locator('#assessment-review-save').inner_text() == '未确认保存'
                receipt['page_save'] = dict(state='confirmed', message='网页显示保存成功。')
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert await page.locator('#assessment-review-save').inner_text() == '已确认保存'
                assert await page.locator('#assessment-review-submission').inner_text() == '待处理'

                manual = view.locator('details[data-question-id="5"]')
                await manual.locator('summary').click()
                assert not await failing.evaluate('el => el.open')
                assert await manual.get_by_role('button', name='定位题目 · 第 5 题').is_visible()
                assert not await manual.get_by_role('button', name='仅重试此题 · 第 5 题').count()
                assert await page.evaluate('''() => {
                    const panel = document.querySelector('#assessment-panel').getBoundingClientRect();
                    const feed = document.querySelector('#assessment-review-feed');
                    const dock = document.querySelector('#assessment-dock').getBoundingClientRect();
                    return document.documentElement.scrollWidth === innerWidth &&
                        feed.scrollWidth === feed.clientWidth && feed.getBoundingClientRect().bottom <= dock.top + 1 &&
                        dock.bottom <= panel.bottom + 1 && panel.bottom <= innerHeight;
                }''')

                for item in items:
                    item.update(can_locate=False, can_retry=False)
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert not await view.locator('button').count()
                del assessment['review_receipt']
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert await tab.is_hidden() and await page.locator('#assessment-chat-view').is_visible()
            finally:
                await browser.close()

    asyncio.run(scenario())


def test_collapsed_agent_reports_progress_without_reopening_or_moving_focus():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        snapshot['browser'] = dict(enabled=True, phase='ready', can_navigate=True,
                                   message='当前页面已连接')
        assessment = snapshot['assessment'] = dict(available=True, has_key=True, phase='idle')
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                await page.set_viewport_size({'width': 900, 'height': 660})
                await page.emulate_media(reduced_motion='reduce')
                await page.locator('[data-page=browser]').click()
                launch = page.locator('#browser-assessment-tools')
                panel = page.locator('#assessment-panel')
                status = launch.locator('#assessment-launch-state')
                await launch.click()
                await page.wait_for_function('!RainUI.getState().pending')

                assessment.update(operation='agent', steps=['读取题目'])
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                await panel.get_by_role('button', name='收起控制台').click()
                assert await panel.is_hidden()
                assert await launch.get_attribute('aria-expanded') == 'false'
                assert await status.inner_text() == '读取题目'
                address = page.locator('#browser-address')
                await address.focus()
                await page.wait_for_function('width => document.querySelector("#browser-viewport").clientWidth > width', arg=620)

                await page.evaluate('''async () => {
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    const viewport = document.querySelector('#browser-viewport');
                    const bounds = viewport.getBoundingClientRect.bind(viewport);
                    window.viewportReads = 0;
                    viewport.getBoundingClientRect = () => { window.viewportReads += 1; return bounds(); };
                }''')
                assessment['steps'].append('独立复核并填写通过的题目')
                await page.evaluate('''async snapshot => {
                    for (let i = 0; i < 3; i++) {
                        RainUI.applySnapshot(snapshot);
                        await new Promise(requestAnimationFrame);
                    }
                }''', snapshot)
                assert await page.evaluate('window.viewportReads') == 0
                assert await status.inner_text() == '独立复核并填写通过的题目'
                assert await panel.is_hidden()
                assert await address.evaluate('el => el === document.activeElement')

                del assessment['operation']
                assessment['review_receipt'] = dict(receipt_id='review-collapsed', items=[
                    dict(id='1', label='第 1 题', status='withheld', message='复核意见不同。',
                         can_locate=True, can_retry=True),
                ], submission=dict(state='blocked', message='需手动处理。'))
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert await status.inner_text() == '1 题待处理'
                assert await panel.is_hidden()
                assert await address.evaluate('el => el === document.activeElement')

                await launch.click()
                assert await launch.get_attribute('aria-expanded') == 'true'
                assert await page.locator('#assessment-review-view').is_visible()
                assert await status.is_hidden()
                assert [name for name, _ in actions].count('assessment_console') == 1
            finally:
                await browser.close()

    asyncio.run(scenario())
