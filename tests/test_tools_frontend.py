"""Edge UI checks for readable courses and explicitly targeted text output.

Fictional bridge snapshots exercise consent/focus behavior without typing into
the user's website or retaining the source text outside this test.
"""
import asyncio
from copy import deepcopy
import time

from playwright.async_api import async_playwright

from gui.web_assets import load_document


def display_snapshot():
    return {
        "version": "0.7.0", "account": {"name": "演示同学", "logged_in": True},
        "site": {"label": "演示站点", "url": "https://demo.invalid/web"},
        "state": {"phase": "idle", "busy": False, "selection_locked": False,
                  "primary": {"action": "start", "label": "开始学习", "enabled": True}},
        "courses": [{"id": "demo-1", "name": "计算机基础与 Python 程序设计及数据分析综合实践课程",
                     "start_date": "2026-09-01", "end_date": "2027-01-10", "status": "进行中", "selected": True}],
        "typing": {"phase": "idle", "available": True, "learning_busy": False, "sent": 0, "total": 0, "speed": 20},
    }


def target(token="first", multiline=True):
    return {"token": token, "label": "作业正文", "url": "https://demo.invalid/homework",
            "frame": "主页面", "tag": "textarea" if multiline else "input",
            "type": "textarea" if multiline else "text", "multiline": multiline, "characters": 5}


async def open_page(browser, snapshot, actions):
    page = await browser.new_page(viewport={"width": 1280, "height": 850})

    def command(name, payload):
        actions.append((name, payload))
        if name == "typing_start":
            snapshot["typing"].update(phase="running", total=len(payload["text"]), sent=0)
        elif name == "typing_stop":
            snapshot["typing"].update(phase="stopped", target=None)
        elif name == "typing_cancel":
            snapshot["typing"].update(phase="idle", target=None)
        return {"ok": True}

    await page.expose_function("testSnapshot", lambda: deepcopy(snapshot))
    await page.expose_function("testAction", command)
    bootstrap = '<script>window.storageWrites=0;Storage.prototype.setItem=function(){window.storageWrites+=1};window.pywebview={api:{snapshot:()=>window.testSnapshot(),action:(n,p)=>window.testAction(n,p)}};</script>'
    await page.set_content(load_document().replace("<head>", "<head>" + bootstrap, 1))
    await page.wait_for_function("window.RainUI && document.querySelectorAll('.course-card').length===1")
    return page


def test_courses_are_readable_and_complete_at_compact_width():
    async def scenario():
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel="msedge", headless=True)
            try:
                page = await open_page(browser, display_snapshot(), [])
                for width in (1540, 1280, 900):
                    await page.set_viewport_size({"width": width, "height": 660})
                    styles = await page.locator(".course-card").evaluate("""el=>({
                        title:parseFloat(getComputedStyle(el.querySelector('h3')).fontSize),
                        dates:parseFloat(getComputedStyle(el.querySelector('.course-date')).fontSize),
                        state:parseFloat(getComputedStyle(el.querySelector('.pill')).fontSize),
                        clipped:el.querySelector('h3').scrollHeight>el.querySelector('h3').clientHeight,
                        overflow:document.documentElement.scrollWidth>innerWidth})""")
                    assert styles["title"] >= 18 and styles["dates"] >= 12 and styles["state"] >= 12
                    assert not styles["clipped"] and not styles["overflow"]
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_opening_year_filter_survives_window_resize_and_snapshot():
    async def scenario():
        state = display_snapshot()
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel="msedge", headless=True)
            try:
                page = await open_page(browser, state, [])
                original = state["courses"][0]
                state["courses"].extend([
                    dict(original, id="older", name="高等数学", start_date="2024-09-01", status="已结课", selected=False),
                    dict(original, id="unknown", name="近代史", start_date=None, status="时间未知"),
                ])
                await page.evaluate("s=>window.RainUI.applySnapshot(s)", state)
                year = page.locator("#course-year")
                menu = page.locator("#course-year-menu")
                await year.press("Enter")
                assert await menu.get_by_role("menuitemradio").all_text_contents() == ["全部年份", "2026", "2024", "日期未提供"]
                await page.keyboard.press("End")
                unknown = menu.get_by_role("menuitemradio", name="日期未提供")
                await unknown.evaluate("el => window.keptYearOption = el")
                state["courses"].reverse()
                state["courses"].append(dict(original, id="newer", name="线性代数", selected=False))
                await page.wait_for_function("window.RainUI.getState().snapshot.courses.length === 4")
                assert await page.evaluate("document.activeElement === window.keptYearOption")
                assert await year.get_attribute("aria-expanded") == "true"
                await page.keyboard.press("ArrowUp")
                await page.keyboard.press("Enter")
                assert await menu.is_hidden()
                assert await year.evaluate("el => document.activeElement === el")
                courses = page.locator(".course-card")
                assert await courses.count() == 1
                assert await courses.first.get_attribute("data-id") == "older"
                await page.get_by_role("button", name="进行中").click()
                assert await courses.count() == 0
                await page.get_by_role("button", name="全部课程").click()
                await page.locator("#course-search").fill("线性代数")
                assert await courses.count() == 0
                await page.locator("#course-search").fill("高等数学")
                assert await courses.count() == 1
                await page.set_viewport_size({"width": 900, "height": 660})
                assert await year.get_attribute("aria-label") == "开课年份：2024"
                await year.press("ArrowDown")
                assert await menu.get_by_role("menuitemradio", name="2024").get_attribute("aria-checked") == "true"
                await page.keyboard.press("Escape")
                assert await menu.is_hidden()
                assert await year.evaluate("el => document.activeElement === el")
                await year.click()
                await page.locator("#course-search").click()
                assert await menu.is_hidden()
                await page.locator("#course-search").fill("")
                await year.click()
                state["courses"] = [original]
                await page.wait_for_function("window.RainUI.getState().snapshot.courses.length === 1")
                assert await year.get_attribute("aria-label") == "开课年份：全部年份"
                assert await menu.get_by_role("menuitemradio", name="全部年份").evaluate("el => document.activeElement === el")
                assert await courses.first.get_by_role("checkbox").get_attribute("aria-checked") == "true"
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_catalog_popover_fits_above_toolbar_and_divider_tracks_sidebar():
    async def scenario():
        state = display_snapshot()
        state["courses"][0]["id"] = "10"
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel="msedge", headless=True)
            try:
                page = await open_page(browser, state, [])
                await page.emulate_media(reduced_motion="reduce")
                state["window"] = {"native_controls": True, "desktop_glass": True}
                course = state["courses"][0]
                state["courses"].extend(
                    dict(course, id=str(year), start_date=f"{year}-09-01") for year in range(2012, 2026)
                )
                state["tasks"] = [
                    dict(id=f"task-{index}", course_id="10", leaf_id=str(index), title=f"近期任务 {index}",
                         type="homework", status="manual", deadline=time.time() + index * 3600)
                    for index in range(1, 8)
                ]
                await page.evaluate("s => window.RainUI.applySnapshot(s)", state)
                for width in (1540, 1264, 1000, 900):
                    await page.set_viewport_size({"width": width, "height": 660})
                    assert await page.locator(".sidebar").evaluate("""sidebar => {
                      const rule = getComputedStyle(sidebar, '::after');
                      const rail = sidebar.getBoundingClientRect();
                      const main = document.querySelector('.main-content').getBoundingClientRect();
                      const title = document.querySelector('.window-titlebar').getBoundingClientRect();
                      const line = rail.left + sidebar.clientLeft + parseFloat(rule.left) + .5;
                      return Math.abs(line - (main.left + rail.right) / 2) < 1 &&
                        rail.top + parseFloat(rule.top) - title.bottom < 10 && rule.width === '1px';
                    }""")
                await page.get_by_role("button", name="展开其余 4 项").click()
                trigger = page.locator("#course-year")
                await trigger.evaluate("""el => {
                  const viewport = document.querySelector('.main-content');
                  viewport.scrollTop += el.getBoundingClientRect().bottom - viewport.getBoundingClientRect().bottom + 16;
                }""")
                await trigger.click()
                menu = page.locator("#course-year-menu")
                geometry = await menu.evaluate("""menu => {
                  const rect = menu.getBoundingClientRect();
                  const viewport = document.querySelector('.main-content').getBoundingClientRect();
                  const trigger = document.querySelector('#course-year').getBoundingClientRect();
                  const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
                  return {above: menu.matches('[data-above]'), rect: rect.toJSON(), trigger: trigger.toJSON(),
                    viewport: viewport.toJSON(), hit: menu.contains(hit), hitElement: hit?.className};
                }""")
                assert geometry["above"] and geometry["hit"], geometry
                assert geometry["viewport"]["top"] <= geometry["rect"]["top"] < geometry["rect"]["bottom"] < geometry["trigger"]["top"], geometry
                await page.keyboard.press("End")
                assert await menu.get_by_role("menuitemradio", name="2012").evaluate("el => document.activeElement === el")
                await page.keyboard.press("Enter")
                assert await page.locator(".course-card").first.get_attribute("data-id") == "2012"
                await trigger.click()
                state["state"]["login_gate"] = True
                await page.evaluate("s => window.RainUI.applySnapshot(s)", state)
                assert await page.locator(".sidebar").is_hidden()
                assert await menu.is_hidden()
                await page.set_content(load_document(typing_window=True))
                assert await page.locator(".sidebar").is_hidden()
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_only_confirmed_target_can_receive_source_and_snapshots_keep_editor():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel="msedge", headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                await page.locator('[data-page="tools"]').click()
                await page.locator("#page-tools").wait_for(state="visible")
                assert not await page.locator(".hero").is_visible()
                text = '<img src=x onerror="window.BAD_UI=true">\n这是一段自己的作业内容。'
                await page.locator("#typing-source").fill(text)
                assert await page.locator("#typing-start").is_disabled()
                assert not actions
                snapshot["typing"].update(phase="ready", target=target())
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                assert await page.locator("#typing-start").is_disabled()
                await page.locator("#typing-confirm").click()
                assert not await page.locator("#typing-start").is_disabled()
                await page.locator("#typing-source").focus()
                await page.evaluate('window.keptEditor=document.getElementById("typing-source")')
                snapshot["typing"].update(sent=1, total=30)
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                assert await page.locator("#typing-source").input_value() == text
                assert await page.evaluate('window.keptEditor===document.getElementById("typing-source") && document.activeElement===window.keptEditor')
                assert not await page.evaluate("!!window.BAD_UI")
                await page.locator("#typing-start").click()
                await page.wait_for_function("window.RainUI.getState().snapshot.typing.phase==='running'")
                assert actions == [("typing_start", {"token": "first", "text": text, "speed": 20, "confirmed": True})]
                assert await page.locator("#typing-source").get_attribute("readonly") is not None
                assert await page.locator("#primary-button").is_disabled()
                await page.locator("#typing-stop").click()
                await page.wait_for_function("window.RainUI.getState().snapshot.typing.phase==='stopped'")
                assert await page.locator("#typing-start").is_disabled()
                assert await page.locator("#typing-source").input_value() == text
                assert not await page.evaluate("window.storageWrites")
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_target_changes_single_line_and_learning_lock_prevent_output():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel="msedge", headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                await page.locator('[data-page="tools"]').click()
                await page.locator("#page-tools").wait_for(state="visible")
                await page.locator("#typing-source").fill("第一行\n第二行")
                snapshot["typing"].update(phase="ready", target=target(multiline=False))
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                await page.locator("#typing-confirm").click()
                assert await page.locator("#typing-multiline-notice").is_visible()
                assert await page.locator("#typing-start").is_disabled()
                await page.locator("#typing-source").fill("单行文字")
                assert not await page.locator("#typing-start").is_disabled()
                snapshot["typing"]["target"] = target(token="another", multiline=False)
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                assert await page.locator("#typing-start").is_disabled()
                await page.locator("#typing-confirm").click()
                snapshot["typing"]["learning_busy"] = True
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                assert await page.locator("#typing-busy-notice").is_visible()
                assert await page.locator("#typing-start").is_disabled()
                assert await page.locator("#typing-pick").is_disabled()
                await page.set_viewport_size({"width": 900, "height": 660})
                assert not await page.evaluate("document.documentElement.scrollWidth>innerWidth")
                assert not actions
            finally:
                await browser.close()
    asyncio.run(scenario())


def test_escape_closes_layers_before_cancelling_and_stopping_with_draft_intact():
    async def scenario():
        snapshot, actions = display_snapshot(), []
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(channel="msedge", headless=True)
            try:
                page = await open_page(browser, snapshot, actions)
                await page.locator('[data-page="tools"]').click()
                await page.locator("#page-tools").wait_for(state="visible")
                draft = "自己的原文🙂"
                await page.locator("#typing-source").fill(draft)
                await page.keyboard.press("Escape")
                assert not actions and await page.locator("#typing-source").input_value() == draft
                # Count Unicode code points, as the backend does, rather than
                # incorrectly treating an emoji as two browser UTF-16 units.
                await page.locator("#typing-source").fill("🙂" * 50001)
                assert await page.locator("#typing-multiline-notice").is_visible()
                assert "50,001" in await page.locator("#typing-character-count").inner_text()
                await page.locator("#typing-source").fill(draft)
                snapshot["typing"].update(phase="selecting")
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                await page.locator("#site-button").click()
                await page.keyboard.press("Escape")
                assert not await page.locator("#settings-overlay").is_visible()
                assert not actions
                await page.keyboard.press("Escape")
                await page.wait_for_function("window.RainUI.getState().snapshot.typing.phase==='idle' && !window.RainUI.getState().pending")
                assert actions == [("typing_cancel", {})]
                snapshot["typing"].update(phase="running", target=target(), sent=2, total=10)
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                assert await page.locator("#typing-source").get_attribute("readonly") is not None
                snapshot["typing"]["phase"] = "paused"
                await page.evaluate("data=>window.RainUI.applySnapshot(data)", snapshot)
                assert await page.locator("#typing-source").get_attribute("readonly") is not None
                await page.keyboard.press("Escape")
                await page.wait_for_function("window.RainUI.getState().snapshot.typing.phase==='stopped'")
                assert actions[-1] == ("typing_stop", {})
                assert await page.locator("#typing-source").input_value() == draft
                assert await page.locator("#typing-source").get_attribute("readonly") is None
            finally:
                await browser.close()
    asyncio.run(scenario())
