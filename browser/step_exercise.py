"""Controller for homework with a separate submission receipt for each item."""
import re
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError

from browser.assessment_route import assessment_origin
from browser.visibility import exercise_challenge
from core.assessment_model import AssessmentModelError, review_questions

RECEIPT_TIMEOUT = 8
HUMAN_TIMEOUT = 600
POLL_MS = 250


STEP_STATE = r"""() => {
  const shown = n => n.getClientRects().length && getComputedStyle(n).visibility !== 'hidden';
  const all = s => [...document.querySelectorAll(s)].filter(shown);
  const tabs = all('.subject-item.J_order');
  const active = tabs.filter(e=>e.classList.contains('active'));
  const items = all('.container-problem .subject-item:not(.J_order)');
  const actions = all('.student-problem-footer__action .student-action-button');
  if (tabs.length < 2 || tabs.length > 200 || active.length !== 1 || items.length !== 1 ||
      actions.length !== 1 || !all('.student-problem-footer__next').length ||
      !tabs.every((e,i)=>e.innerText.trim()===String(i+1)) ||
      all('input[type=file],.exam-countdown,.exam-timer,[role=dialog],.el-message-box').length) return null;
  const number = Number(active[0].innerText.trim());
  const title = items[0].querySelector('.item-type')?.innerText.trim() || '';
  const match = /^(\d+)\s*[.、]\s*(填空题|单选题|多选题|判断题)/.exec(title);
  const label = actions[0].innerText.trim();
  if (!match || Number(match[1])!==number || !['提交','已提交'].includes(label)) return null;
  const checked=tabs.flatMap((tab,i)=>tab.classList.contains('primary')?[i+1]:[]);
  const progress=all('.aside-body--progress');
  const count=progress.length===1 && /^(\d+)\s*\/\s*(\d+)\s*题$/.exec(progress[0].innerText.trim());
  const completed=count && Number(count[2])===tabs.length && Number(count[1])===checked.length ? checked : [];
  return {number,total:tabs.length,completed,kind:match[2],done:label==='已提交',
          enabled:!actions[0].matches(':disabled,.disabled,.is-disabled,[aria-disabled=true]')};
}"""


def exercise_frame(browser):
    page = browser.page
    match = re.fullmatch(r'/ai-workspace/lms-graph/(\d+)/exercise/(\d+)/?', urlsplit(page.url).path)
    if not match:
        return None
    path = '/v2/web/iframe-exercise/' + '/'.join(match.groups())
    origin = assessment_origin(page.url, browser.home)
    frames = [f for f in page.frames if origin and assessment_origin(f.url, browser.home) == origin
              and urlsplit(f.url).path.rstrip('/') == path and f.frame_element().is_visible()]
    if len(frames) == 1 and (frames[0].evaluate(STEP_STATE) or
                             (frames[0].locator('.student-problem-footer__action').count()
                              and exercise_challenge(page, frames[0]))):
        return frames[0]
    return None


def run_exercise(browser, key, model, event, cancelled, *, checkpoint=None, account=None,
                 ask_resume=None):
    frame = exercise_frame(browser)
    if not frame:
        return None
    page = browser.page
    revision = browser.navigation_revision
    checkpoint = checkpoint if checkpoint is not None else {}
    scope = (account, page.url.split('?')[0], frame.url.split('?')[0])

    def guard():
        if (cancelled() or frame.is_detached() or revision != browser.navigation_revision
                or frame.url.split('?')[0] != scope[2] or not frame.frame_element().is_visible()):
            raise ValueError('已停止或切换了作业。')

    def wait_for_user():
        guard()
        if not exercise_challenge(page, frame):
            return False
        event('请在网页完成人机验证，Agent 正在等待，不会切题。')
        deadline = time.monotonic() + HUMAN_TIMEOUT
        clear_since = None
        while time.monotonic() < deadline:
            page.wait_for_timeout(POLL_MS)
            guard()
            if exercise_challenge(page, frame):
                clear_since = None
            elif clear_since is None:
                clear_since = time.monotonic()
            elif time.monotonic() - clear_since >= .6:
                event('验证窗口已关闭，正在核对本题与提交进度。')
                return True
        raise ValueError('等待验证超时，请完成验证后再点「处理当前作业」。')

    wait_for_user()
    first = frame.evaluate(STEP_STATE)
    if not first:
        raise ValueError('练习正在切题，请等待题号稳定后重试。')
    total = first['total']
    current = first['number']
    confirmed, existing, skipped = [], set(first['completed']), {}
    if checkpoint.get('scope') != scope or checkpoint.get('total') != total:
        checkpoint.clear()

    def state(wait=0, *, receipt=None):
        nonlocal current
        deadline = time.monotonic() + wait
        while True:
            if wait_for_user():
                deadline = time.monotonic() + max(wait, 3)
            s = frame.evaluate(STEP_STATE)
            if s and s['total'] == total and s['number'] == current and (receipt is None or s['done']):
                return s
            # The site advances immediately after marking this item. Require
            # both the new marker and the matching increase in the sidebar count.
            if (receipt is not None and s and s['total'] == total and s['number'] == current + 1
                    and current not in receipt and set(s['completed']) == receipt | {current}):
                current = s['number']
                return s
            if time.monotonic() >= deadline:
                if receipt is not None and s and s['total']==total and s['number']==current and not s['done']:
                    return None
                raise ValueError('题号或作业页面已变化，已停止。')
            page.wait_for_timeout(POLL_MS)

    def select(number):
        nonlocal current
        state()
        if current != number:
            tab = frame.locator('.subject-item.J_order:visible').filter(has_text=re.compile(rf'^\s*{number}\s*$'))
            tab.evaluate('el=>el.click()', timeout=2500)
            current = number
            state(5)
            page.wait_for_timeout(240)
        return state()

    def read(*, resuming=False):
        capture = browser.read_assessment_page()
        items = capture[0]
        issues = list(dict.fromkeys(issue for q in items for issue in q['issues']))
        if issues:
            raise ValueError('、'.join(issues))
        if (not items or any(q.get('response_mode') for q in items)
                or (len(items) > 1 and not all(q['kind']=='text' for q in items))):
            raise ValueError('题目未完整识别')
        states = browser.assessment_question_states(capture)
        if any((s['occupied'] and not resuming) or not s['can_write'] for s in states.values()):
            raise ValueError('已有答案或控件不可编辑')
        return capture

    def submit(number, capture, answers):
        s = state()
        # Form validation can finish after the control has received the answer.
        deadline = time.monotonic() + 3
        while not s['enabled'] and not s['done'] and time.monotonic() < deadline:
            page.wait_for_timeout(POLL_MS)
            s = state()
        if s['done']:
            return
        button = frame.locator('.student-problem-footer__action .student-action-button:visible').filter(
            has_text=re.compile(r'^\s*提交\s*$'))
        button.wait_for(state='visible', timeout=2500)
        if browser.verify_assessment_answers(capture, answers) != set(answers):
            raise ValueError('网页答案与复核结果不同，已停止。')
        if wait_for_user():
            return 'recheck'
        if not s['enabled'] or browser.requires_file() or cancelled():
            raise ValueError('当前题不可提交，已停止。')
        # Only the exercise's own action. Never click a verification widget.
        clicked = button.evaluate("""(el, n) => {
          const s = (""" + STEP_STATE + """)();
          if (!s || s.number !== n || s.done || !s.enabled || el.innerText.trim() !== '提交') return false;
          el.click();
          return true;
        }""", number, timeout=2500)
        if not clicked:
            raise ValueError('当前题已改变，未提交。')
        event(f'第 {number}/{total} 题 · 已点击提交，等待网页确认')
        receipt = set(s['completed'])
        if state(RECEIPT_TIMEOUT, receipt=receipt) is not None:
            return
        # A dismissed challenge is not evidence that the server accepted an answer.
        # Keep listening for a delayed receipt or a submission by the user.
        message = f'第 {number} 题尚无提交回执。如有验证请手动完成，确认仍未提交后点「已验证，继续」。'
        event(message if ask_resume else f'请在网页确认并提交第 {number} 题，收到回执后继续。')
        signal = ask_resume(message) if ask_resume else None
        deadline = time.monotonic() + HUMAN_TIMEOUT
        try:
            while time.monotonic() < deadline:
                if state(0, receipt=receipt) is not None:
                    return
                if signal and signal.is_set():
                    break
                page.wait_for_timeout(POLL_MS)
            else:
                raise ValueError('未收到提交回执，已暂停。请核对后点「处理当前作业」。')
        finally:
            if ask_resume:
                ask_resume('')
        return 'retry'

    def apply(number, capture, answers, *, resume=False):
        if state()['done']:
            raise ValueError('复核后题面变化，已停止。')
        if not resume:
            result = browser.fill_assessment_answers(capture, answers, cancelled=cancelled, only_empty=True)
            if set(result['filled']) != set(answers) or result.get('preserved'):
                raise ValueError('未确认全部写入，保留草稿。')
        # Only retain the pending, reviewed item in memory. Never adopt unrelated drafts.
        checkpoint.update(scope=scope, total=total, number=number, questions=capture[0], answers=answers)
        while submit(number, capture, answers):
            event(f'第 {number} 题 · 正在重新核对本题草稿')
            if state()['done']:
                break
            # A verification dialog can replace the form. Bind the new controls
            # only on the same item and never change a user-edited draft.
            refreshed = read(resuming=True)
            if refreshed[0] != checkpoint['questions']:
                raise ValueError('题目已变化，已保留现有内容。')
            capture = refreshed
            if not any(s['occupied'] for s in browser.assessment_question_states(capture).values()):
                result = browser.fill_assessment_answers(capture, answers, cancelled=cancelled, only_empty=True)
                if set(result['filled']) != set(answers) or result.get('preserved'):
                    raise ValueError('未能恢复原草稿，请检查本题。')
        checkpoint.clear()
        confirmed.append(number)
        event(f'第 {number}/{total} 题 · 已确认提交')
        page.wait_for_timeout(650)

    reason = ''
    try:
        pending = checkpoint.get('number')
        start = pending or current
        if pending in existing:
            checkpoint.clear()
        unreadable = 0
        for number in [*range(start, total + 1), *range(1, start)]:
            if number in existing:
                continue
            if select(number)['done']:
                existing.add(number)
                if number == pending:
                    checkpoint.clear()
                continue
            if number == pending:
                event(f'第 {number} 题 · 核对上次中断的草稿')
                capture = read(resuming=True)
                if capture[0] != checkpoint['questions']:
                    raise ValueError('题目已变化，已保留现有内容。')
                # Reloads may clear the draft. Only restore into empty fields on
                # the same reviewed item; never overwrite any manual edits.
                occupied = any(s['occupied'] for s in browser.assessment_question_states(capture).values())
                apply(number, capture, checkpoint['answers'], resume=occupied)
                continue
            event(f'第 {number}/{total} 题 · 识别当前练习')
            started = time.monotonic()
            try:
                try:
                    capture = read()
                except ValueError as exc:
                    if not any(marker in str(exc) for marker in ('未能识别', '题干缺失', '重新读取', '没有识别到')):
                        raise
                    event(f'第 {number}/{total} 题 · 等待题面稳定后重新识别')
                    page.wait_for_timeout(600)
                    state()
                    capture = read()
            except ValueError as exc:
                state()
                if frame.locator('.container-problem .item-body input:checked, '
                                 '.container-problem .item-body input.blank-item-dynamic').evaluate_all(
                        "els=>els.some(e=>e.checked || (e.type==='text' && e.value.trim()))"):
                    raise ValueError('当前题有未提交的草稿，请先检查。') from exc
                skipped[number] = str(exc)[:80]
                event(f'第 {number} 题 · 未提交 · {skipped[number]}')
                unreadable += 1
                if unreadable >= 2:
                    raise ValueError('连续两题未能读取，已暂停。请展开题面后点「处理当前作业」重试。')
                page.wait_for_timeout(1400)
                continue
            unreadable = 0
            state()
            event(f'第 {number}/{total} 题 · DeepSeek 独立复核')
            reviewed = review_questions(capture[0], key, cancelled=cancelled, model=model,
                on_dispute=lambda: event(f'第 {number}/{total} 题 · 两轮未达成一致，DeepSeek 再次复核'))
            guard()
            answers = {r['id']: r['answer'] for r in reviewed if r['status']=='reviewed'}
            if set(answers) != {q['id'] for q in capture[0]}:
                skipped[number] = next((r['reason'][:80] for r in reviewed if r['status'] != 'reviewed'
                                        and r.get('reason')), '复核未通过')
                event(f'第 {number} 题 · 未提交 · {skipped[number]}')
                page.wait_for_timeout(1400)
                continue
            while time.monotonic() - started < 3 and not cancelled():
                page.wait_for_timeout(150)
            apply(number, capture, answers)
    except (ValueError, AssessmentModelError) as exc:
        reason = str(exc)
    except BrowserError:
        reason = '页面未响应，请核对当前题状态。'
    details = [f'共 {total} 题，原已提交 {len(existing)} 题，本次确认提交 {len(confirmed)} 题，'
               f'待核对 {total-len(existing)-len(confirmed)} 题。']
    details.extend(f'第 {n} 题 · {msg}' for n, msg in skipped.items())
    if reason:
        details.append(f'停在第 {current} 题。{reason}')
    return {'text': '\n'.join(details)}
