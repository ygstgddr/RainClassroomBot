"""Render the course shelf and operate its controls in Edge with fictional data."""
import asyncio
from datetime import datetime, timedelta, timezone
import re

from playwright.async_api import async_playwright, expect

from tests.test_tools_frontend import display_snapshot, open_page


def portrait_courses(course):
    deadline = datetime(2026, 12, 4, 23, 59, tzinfo=timezone(timedelta(hours=8)))
    titles = [
        '微生物培养与实验记录', '细胞信号转导章节测验', '案例讨论：常见培养条件与结果分析',
        '细菌与真菌的比较报告', '实验资料阅读', '额外任务',
    ]
    tasks = [
        {'title': title, 'deadline': (deadline + timedelta(days=index)).timestamp() if index < 4 else None}
        for index, title in enumerate(titles)
    ]
    return [
        dict(course, name='微生物学', class_name='2026秋-生物技术1班、2班与生物工程实验班',
             recent_tasks=tasks, recent_tasks_status='available'),
        dict(course, id='demo-2', name='生物化学', selected=False, class_name='2026秋-生物技术2班',
             recent_tasks=tasks[:2], recent_tasks_status='available'),
        dict(course, id='demo-3', name='数理统计与科研数据分析综合实践', selected=False, class_name='2026秋-综合实验班',
             status='已结课', recent_tasks=[], recent_tasks_status='empty'),
        dict(course, id='demo-4', name='植物生理学', selected=False, recent_tasks=[], recent_tasks_status='scanning'),
        dict(course, id='demo-5', name='基础生态学', selected=False, recent_tasks=[], recent_tasks_status='unknown'),
        dict(course, id='demo-6', name='实验安全与管理', selected=False),
    ]


def test_portrait_course_cards_keep_three_columns_and_real_tasks():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel='msedge', headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                await page.emulate_media(reduced_motion='reduce')
                snapshot['courses'] = portrait_courses(snapshot['courses'][0])
                await page.evaluate('snapshot => window.RainUI.applySnapshot(snapshot)', snapshot)
                cards = page.get_by_test_id('course-card')
                rows = cards.first.locator('.course-recent-task')
                await expect(rows).to_have_count(5)
                await expect(rows.first.get_by_text('微生物培养与实验记录')).to_be_visible()
                await expect(rows.first.locator('time')).to_have_text('12/04')
                assert '2026/12/04 23:59' in await rows.first.get_attribute('title')
                await expect(rows.last.locator('.course-task-date')).to_have_text('未公布')
                await expect(cards.nth(1).locator('.course-recent-task')).to_have_count(2)
                for index, message in enumerate(('暂无未完成任务', '正在扫描任务…', '任务暂未同步', '任务尚未扫描'), start=2):
                    await expect(cards.nth(index).get_by_text(message)).to_be_visible()

                for width, height in ((900, 660), (1264, 811), (1920, 1080)):
                    await page.set_viewport_size({'width': width, 'height': height})
                    boxes = await cards.evaluate_all('''cards => cards.slice(0, 3).map(card => {
                        const rect = card.getBoundingClientRect();
                        const checkbox = card.querySelector('.course-check').getBoundingClientRect();
                        const preview = card.querySelector('.course-task-preview').getBoundingClientRect();
                        const status = card.querySelector('.pill').getBoundingClientRect();
                        const title = card.querySelector('h3').getBoundingClientRect();
                        return {x: rect.x, y: rect.y, width: rect.width, height: rect.height,
                            bottomInset: rect.bottom - checkbox.bottom, rightInset: rect.right - checkbox.right,
                            previewAboveCheckbox: preview.bottom <= checkbox.top,
                            statusAtTopRight: status.top === title.top && status.right === checkbox.right};
                    })''')
                    first = boxes[0]
                    assert all(abs(box['width'] - first['width']) <= 1 and box['y'] == first['y'] for box in boxes), boxes
                    assert boxes[0]['x'] < boxes[1]['x'] < boxes[2]['x']
                    assert 1.28 <= first['height'] / first['width'] <= 1.7, boxes
                    assert all(10 <= box['bottomInset'] <= 24 and 10 <= box['rightInset'] <= 24 for box in boxes), boxes
                    assert all(box['previewAboveCheckbox'] and box['statusAtTopRight'] for box in boxes), boxes
                    assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')

                check = cards.first.get_by_role('checkbox', name='微生物学')
                await expect(check).to_have_accessible_description(re.compile('微生物培养与实验记录'))
                await expect(check).to_be_checked()
                await check.press('Space')
                assert actions[-1] == ('select_course', {'id': 'demo-1', 'selected': False})
                await expect(check).to_be_enabled()
                await expect(check).to_be_focused()
                await cards.nth(1).get_by_text('微生物培养与实验记录').click()
                assert actions[-1] == ('select_course', {'id': 'demo-2', 'selected': True})
                snapshot['state']['selection_locked'] = True
                await page.evaluate('snapshot => window.RainUI.applySnapshot(snapshot)', snapshot)
                await expect(check).to_be_disabled()
                await cards.first.get_by_text('微生物培养与实验记录').click()
                assert len(actions) == 2

                search = page.locator('#course-search')
                await search.fill('微生物学')
                await expect(cards).to_have_count(1)
                assert abs((await cards.first.bounding_box())['width'] - first['width']) <= 1
            finally:
                await browser.close()
    asyncio.run(scenario())
