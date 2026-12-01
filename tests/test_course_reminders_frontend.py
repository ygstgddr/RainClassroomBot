"""The course reminders use known tasks and only move focus in the workbench."""
import asyncio
import hashlib
from threading import RLock
import time
from types import SimpleNamespace

from playwright.async_api import async_playwright

from gui.assessment_panel import AssessmentPanel
from tests.test_tools_frontend import display_snapshot, open_page


def test_course_reminders_merge_exact_tasks_and_open_only_their_workbench_rows(tmp_path):
    async def scenario():
        now = time.time()
        snapshot, actions = display_snapshot(), []
        snapshot['counts'] = {'courses': 20, 'selected': 18}
        snapshot['courses'][0].update(id='10', name='微生物学', class_name='微生物一班')
        snapshot['browser'] = dict(enabled=True, phase='ready', can_navigate=True)
        snapshot['tasks'] = [
            dict(id='a:10:7', course_id='10', leaf_id='7', title='实验报告', type='homework',
                 status='manual', deadline=now + 3600),
            dict(id='a:10:8', course_id='10', leaf_id='8', title='周末阅读与课堂观察报告', type='article',
                 status='pending', deadline=now + 7200),
            dict(id='a:10:9', course_id='10', leaf_id='9', title='阶段测验', type='quiz', status='manual'),
            dict(id='a:10:10', course_id='10', leaf_id='10', title='宽限期未到', type='article',
                 status='pending', deadline=now + 8 * 86400),
            dict(id='a:10:11', course_id='10', leaf_id='11', title='已完成重复项', type='homework',
                 status='completed', deadline=now + 1800),
        ]
        inventory = [
            dict(id='10:7', title='实验报告', kind='homework', state='manual', requires_file=True, task_deadline=now + 3600),
            dict(id='10:9', title='阶段测验', kind='quiz', state='manual'),
            dict(id='11:5', title='实验报告', course='细胞生物学', class_name='细胞二班', kind='homework',
                 state='manual', requires_file=True),
            dict(id='10:11', title='已完成重复项', kind='homework', state='manual', requires_file=True),
            dict(id='10:12', title='已过期', kind='homework', state='manual', requires_file=True, deadline=now - 1),
            dict(id='10:13', title='未开放', kind='homework', state='locked', requires_file=True),
            dict(id='10:14', title='尚未到开课时间', kind='homework', state='manual', requires_file=True,
                 available_from=now + 86400),
            dict(id='', title='编号缺失', kind='homework', state='manual', requires_file=True),
        ]
        receipt = dict(receipt_id='review', task_id='10:9',
                       items=[dict(id='1', label='第 1 题', status='filled', can_locate=True)],
                       submission={'state': 'awaiting_review'})
        snapshot['assessment'] = dict(available=True, has_key=True, tasks=inventory, review_receipt=receipt)
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                reminders = page.locator('#course-reminders')
                strip = page.locator('.workspace-summary')
                overview = strip.locator('.task-overview')
                rows = reminders.locator('.course-reminder')
                titles = rows.locator('strong')
                assert await titles.all_text_contents() == ['实验报告', '周末阅读与课堂观察报告', '阶段测验']
                assert await titles.nth(1).get_attribute('title') == '周末阅读与课堂观察报告'
                detail = rows.first.locator('.course-reminder-copy small')
                assert await detail.inner_text() == '微生物学 · 微生物一班'
                assert await detail.get_attribute('title') == '微生物学 · 微生物一班'
                assert await rows.first.get_by_text('需上传文件').is_visible()
                assert await rows.first.locator('time').is_visible()
                assert await rows.last.get_by_text('待核对').is_visible()
                for width, height in [(1264, 811), (1151, 720), (900, 660)]:
                    await page.set_viewport_size({'width': width, 'height': height})
                    strip_bounds = await strip.bounding_box()
                    overview_bounds = await overview.bounding_box()
                    reminder_bounds = await reminders.bounding_box()
                    assert strip_bounds['height'] <= 150
                    assert overview_bounds['x'] + overview_bounds['width'] <= reminder_bounds['x']
                    assert await reminders.evaluate('el => getComputedStyle(el).borderInlineStartStyle') == 'solid'
                    assert await overview.evaluate('el => el.scrollWidth <= el.clientWidth')
                    assert await reminders.evaluate('el => el.scrollWidth <= el.clientWidth')
                    assert await titles.evaluate_all('items => items.every(el => el.scrollHeight <= el.clientHeight)')
                    assert await rows.locator('time').evaluate_all('''items => items.every(el =>
                        el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <=
                        el.closest('.course-reminder').getBoundingClientRect().right)''')
                    if width == 1264:
                        assert await titles.evaluate_all('items => items.every(el => el.scrollWidth <= el.clientWidth)')
                    assert not await page.evaluate('document.documentElement.scrollWidth > innerWidth')
                await page.screenshot(path=tmp_path / 'course-reminders.png', animations='disabled')
                await page.set_viewport_size({'width': 780, 'height': 660})
                assert await reminders.evaluate('el => getComputedStyle(el).borderBlockStartStyle') == 'solid'
                assert (await overview.bounding_box())['y'] < (await reminders.bounding_box())['y']
                assert not await page.evaluate('document.documentElement.scrollWidth > innerWidth')
                await page.set_viewport_size({'width': 900, 'height': 660})

                toggle = reminders.get_by_role('button', name='展开其余 1 项')
                await toggle.click()
                assert await toggle.count() == 0
                assert await reminders.get_by_role('button', name='收起').get_attribute('aria-expanded') == 'true'
                assert await rows.count() == 4
                assert await rows.last.locator('.course-reminder-copy small').inner_text() == '细胞生物学 · 细胞二班'

                await rows.filter(has_text='周末阅读').click()
                await page.locator('#page-tasks').wait_for(state='visible')
                assert await page.evaluate('document.activeElement.dataset.id') == 'a:10:8'
                assert await reminders.is_hidden()
                assert await overview.is_visible()
                assert (await overview.bounding_box())['width'] > overview_bounds['width']

                await page.locator('[data-page=courses]').click()
                await rows.filter(has_text='细胞二班').click()
                assert await page.locator('#assessment-task-view').is_visible()
                assert await page.evaluate('document.activeElement.dataset.id') == '11:5'

                await page.locator('[data-page=courses]').click()
                await rows.filter(has_text='阶段测验').click()
                assert await page.locator('#assessment-review-view').is_visible()
                assert await page.evaluate('document.activeElement.id') == 'assessment-review-tab'
                assert not [(name, body) for name, body in actions if name != 'browser_layout']
                assert not await page.evaluate('window.storageWrites')

                await page.locator('[data-page=courses]').click()
                receipt['task_id'] = '10:99'
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert not await rows.filter(has_text='阶段测验').count()
                receipt.update(task_id='10:9', stale=True)
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert not await rows.filter(has_text='待核对').count()

                snapshot['tasks'] = []
                snapshot['assessment']['tasks'] = []
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert await reminders.is_hidden()
                assert await overview.is_visible()
                assert (await overview.bounding_box())['width'] > overview_bounds['width']

                snapshot['account']['logged_in'] = False
                await page.evaluate('s => RainUI.applySnapshot(s)', snapshot)
                assert await reminders.is_hidden()
            finally:
                await browser.close()

    asyncio.run(scenario())


def test_review_receipt_links_only_to_the_verified_task_document():
    url = 'https://assessment.example/exam/82'
    embedded = SimpleNamespace(navigation_revision=8)
    page = SimpleNamespace(signature=(url, 12345))
    browser = SimpleNamespace(remember_assessment_page=lambda _: page, assessment_question_states=lambda _: {})
    panel = AssessmentPanel(SimpleNamespace(embedded_browser=embedded, _lock=RLock()))
    tools = SimpleNamespace(capture=([], [], 8), stopped=lambda: False, written=set(), questions=[], page_save=None)
    correct = {'task_id': '10:82', 'document': hashlib.sha256(url.encode('utf-8')).hexdigest()}
    for entry, task_id in [(correct, '10:82'), ({**correct, 'document': 'wrong'}, None),
                           ({**correct, 'task_id': '82'}, None), (None, None)]:
        panel._publish_review(browser, tools, {}, embedded, 8, lambda: False, entry)
        assert panel._review_snapshot().get('task_id') == task_id


def test_course_reminder_can_focus_a_cached_upload_with_no_model_key():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        snapshot['browser'] = dict(enabled=True, phase='ready')
        snapshot['assessment'] = dict(available=True, has_key=False, tasks=[
            dict(id='12:1', title='文件实验', kind='homework', state='manual', requires_file=True),
            dict(id='12:2', title='已开放随堂测验', kind='quiz', state='manual'),
        ])
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                await page.locator('.course-reminder').click()
                assert await page.locator('#assessment-task-view').is_visible()
                assert await page.evaluate('document.activeElement.dataset.id') == '12:1'
                assert await page.locator('#assessment-task-view [data-action=assessment_select_task]').is_disabled()
                assert not [(name, body) for name, body in actions if name != 'browser_layout']
            finally:
                await browser.close()

    asyncio.run(scenario())
