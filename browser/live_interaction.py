"""Student-initiated classroom actions, bound to the current classroom and page."""
import asyncio
import time
import uuid

from browser import live_late
from browser.live_classroom import _site


class SubmissionClosed(ValueError):
    """No writable submission path was available before changing any field."""


async def reveal_question(page, problem):
    """Only expand a unique classroom exercise, never an exam or a submit control."""
    return await page.evaluate("""problem => {
        const hits = [...document.querySelectorAll('button,[role=button]')].filter(el => {
            if (!['去答题','立即答题','展开题目','查看题目','去补交','去补答'].includes(el.innerText?.trim()) ||
                el.matches(':disabled,[aria-disabled=true],.is-disabled') || el.closest('form,a') ||
                !el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) return false;
            const panel = el.closest('[data-problem-id],[data-question-id],.problem,.question,.exercise,'+
                '.quiz,.problem-panel,.question-panel,.exercise-panel,.answer-panel');
            const id = el.closest('[data-problem-id],[data-question-id]')?.dataset;
            return panel && (!id || (id.problemId || id.questionId) === problem) &&
                !panel.querySelector('textarea,input,[role=radio],[role=checkbox]');
        });
        if (hits.length !== 1) return false;
        hits[0].click();
        return true;
    }""", problem)


# A JSHandle retains the actual form and controls. A fresh form with identical
# labels cannot receive a submission intended for the preceding exercise.
_FORM = r"""automatic => {
    const visible = el => el.isConnected && el.getClientRects().length > 0 &&
        el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
    const text = el => (el?.innerText || '').trim().replace(/\s+/g,' ');
    const find = (el, selectors) => Array.from(el.querySelectorAll(selectors)).filter(visible);
    const label = b => (text(b) || b.value || '').replace(/\s+/g,'');
    const lateButton = b => /^(?:确认)?(?:补交|补提交|延时提交|逾期提交|超时提交)(?:答案|作答)?$/.test(label(b));
    const buttons = el => find(el,'button,[role=button],input[type=submit],.submit-btn,.submit-button')
        .filter(b => lateButton(b) || /^(提交|提交答案|提交作答|确认提交|提交答题)$/.test(label(b)));
    const roots = find(document,'[data-problem-id],[data-question-id],.problem,.question,.exercise,.quiz,'+
        '.problem-panel,.question-panel,.problem-container,.question-container,.answer-panel,'+
        '.answer-area,.answer-box,.problem-box,.exercise-panel,.problem-content,.subjective-problem,'+
        '[role=dialog],.el-dialog,form');
    const controls = root => find(root,'input:not([type]),input[type=text],textarea,'+
        'input[type=radio],input[type=checkbox],[role=radio],[role=checkbox],'+
        '.el-radio,.el-checkbox,.ant-radio-wrapper,.ant-checkbox-wrapper')
        .filter(n => !n.parentElement.closest('[role=radio],[role=checkbox],.el-radio,.el-checkbox,.ant-radio-wrapper,.ant-checkbox-wrapper'));
    const candidates = roots.filter(root => buttons(root).length === 1 && controls(root).length &&
        !root.querySelector('input[type=password],input[type=file]') &&
        (!root.matches('form,[role=dialog],.el-dialog') || root.querySelector(
            'legend,.problem-title,.question-title,[data-question-title],.stem,.question-stem') ||
            /随堂|作答|答题|单选题|多选题|填空题|简答题|提交答案/.test(text(root))));
    const groups = candidates.filter(root => !candidates.some(other => root !== other && root.contains(other)));
    if (groups.length !== 1) return null;
    const root = groups[0], fields = controls(root), originalButton = buttons(root)[0];
    if (fields.length > 32 || fields.some(f => f.disabled || f.readOnly || f.getAttribute('aria-disabled')==='true')) return null;
    const kind = f => f.matches('input[type=radio],[role=radio],.el-radio,.ant-radio-wrapper') ? 'single' :
        f.matches('input[type=checkbox],[role=checkbox],.el-checkbox,.ant-checkbox-wrapper') ? 'multiple' : 'text';
    const type = kind(fields[0]);
    if (fields.some(f => kind(f) !== type) || (type !== 'text' && fields.length < 2)) return null;
    const labels = () => fields.map((f,i) => type === 'text' ? (f.placeholder || '答案 ' + (i+1)) :
        (text(f.labels?.[0] || f.closest('label') || f) || f.getAttribute('aria-label') || '选项 ' + String.fromCharCode(65+i)).slice(0,500));
    const title = () => text(find(root,'[data-question-title],.problem-title,.question-title,.question-stem,.stem,.title,legend,h1,h2,h3,h4,.question-text,.problem-text,p')[0]) ||
        Array.from(root.childNodes).filter(n=>n.nodeType===3).map(n=>n.textContent.trim()).join(' ').trim();
    const id = () => [root.getAttribute('data-problem-id'),root.getAttribute('data-question-id'),location.href];
    const signature = () => JSON.stringify([id(), title(), labels()]);
    const original = signature();
    const sameFields = () => {
        if (!visible(root) || signature() !== original) return false;
        const current=controls(root);
        return current.length === fields.length && current.every((f,i)=>f===fields[i] && kind(f)===type);
    };
    const same = () => {
        const submit=buttons(root);
        return sameFields() && submit.length === 1 && (submit[0] === originalButton || lateButton(submit[0]));
    };
    const checked = f => f.checked || f.getAttribute('aria-checked')==='true' ||
        f.classList.contains('is-checked') || !!f.querySelector('input:checked');
    const untouched = () => !fields.some(f=>type==='text' ? f.value.trim() : checked(f));
    // The local clock is advisory. Only the current form can offer a late submission.
    const mode = expired => {
        if (!same()) return expired && sameFields() && !buttons(root).length ? 'closed' : 'changed';
        const button = buttons(root)[0], late = lateButton(button);
        const status = find(root,'[role=status],[role=alert],.status,.submit-status,.countdown,.deadline,.tips')
            .map(text).join(' ');
        if (/禁止补交|不允许补交|不可补交|补交已截止|不再接受|已停止收题|不可提交|不能提交/.test(status) ||
            (!late && /已截止|已过期|答题已?结束|作答已?结束|时间已到|已关闭/.test(status))) return 'closed';
        // Some normal forms enable the button only after an answer is filled.
        if ((expired || late) && disabled(button)) return 'closed';
        return late || expired ? 'late' : 'normal';
    };
    const disabled = b => b.matches(':disabled,[disabled],.is-disabled,.disabled') ||
        !!b.closest('[aria-disabled=true],[inert]') || getComputedStyle(b).pointerEvents === 'none';
    const receipts = () => find(document,'[role=status],[role=alert],.el-message,.ant-message-notice,.toast,.submit-result')
        .concat(find(root,'button,[role=button],input[type=submit],.status,.submit-status'));
    const success = /^(提交成功|回答成功|作答成功|已成功提交|答案提交成功|已提交|已作答|补交成功|已补交|延时提交成功|逾期提交成功)[！!。]?$/;
    const rejected = /提交失败|补交失败|不允许补交|不能提交|不可提交|无法提交|已截止|答题已?结束|已停止收题/;
    const snapshot = () => new Map(receipts().map(n=>[n,label(n)]));
    let initial = snapshot();
    const result = () => {
        const fresh = receipts().filter(n=>initial.get(n)!==label(n)).map(label);
        if (fresh.some(s=>rejected.test(s))) return 'rejected';
        return fresh.some(s=>success.test(s)) ? 'success' : null;
    };
    if ([...initial].some(([n,s])=>root.contains(n) && success.test(s))) return null;
    if (result() || (automatic && !untouched())) return null;
    return {
        preview: {type, title:title().slice(0,1600), labels:labels(),
            media:!!find(root,'img,canvas,video,audio,math').length,
            problem:(id()[0] || id()[1] || '').slice(0,96)},
        mode,
        fill({values, expired}) {
            const state = mode(expired);
            if (state === 'closed') return 'closed';
            if (state === 'changed' || result() || (automatic && !untouched())) return false;
            for (let i=0; i<fields.length; ++i) {
                const f=fields[i];
                if (!same() || f.disabled || f.readOnly) return false;
                if (type==='text') {
                    const proto=f.tagName==='TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                    Object.getOwnPropertyDescriptor(proto,'value').set.call(f,values[i]);
                    f.dispatchEvent(new Event('input',{bubbles:true}));
                    f.dispatchEvent(new Event('change',{bubbles:true}));
                } else if ((type==='multiple' || values.includes(i)) && !!checked(f)!==values.includes(i)) f.click();
            }
            return true;
        },
        submit({values, expired}) {
            const state = mode(expired), button = buttons(root)[0];
            if (state === 'closed' || state === 'changed' || disabled(button) || result() || fields.some((f,i)=>type==='text' ?
                f.value !== values[i] : !!checked(f)!==values.includes(i))) return false;
            initial = snapshot();
            button.click();
            return state;
        },
        result
    };
}"""


class ClassroomActions:
    def __init__(self):
        self.handle = None
        self.bound = None
        self.late = set()

    async def clear(self):
        handle, self.handle = self.handle, None
        self.bound = None
        if handle:
            try:
                await handle.dispose()
            except Exception:
                pass

    def target(self, room, question):
        """Problem identity, type and option keys from the lesson data, or None.

        The lesson data alone decides the type and the option identities. A form
        whose option values cannot be verified is never sent through the API.
        """
        meta = room.problem(question.get('problem') or '')
        problem = str(question.get('problem') or meta.get('id') or '')
        if not meta.get('type') or not problem or not room.problem_dt:
            return None
        count = len(question.get('labels') or ())
        return problem, meta['type'], live_late.option_keys(meta, count)

    async def late_submit(self, page, room, question, answers, *, guard=None):
        """One late answer per problem, through the retry endpoint of the lesson API."""
        target = self.target(room, question)
        if target is None:
            return None
        problem, problem_type, keys = target
        identity = (room.lesson, problem, room.problem_dt)
        if identity in self.late:
            return {'ok': False, 'message': '本题已用接口补交过，未重复提交。'}
        self.late.add(identity)
        if len(self.late) > 64:
            self.late.clear()
            self.late.add(identity)
        try:
            result = live_late.result_for(problem_type, answers, keys)
        except ValueError as exc:
            return {'ok': False, 'message': str(exc)}
        if guard is not None and not guard():
            return {'ok': False, 'message': '课堂已切换，未补交。'}
        return await live_late.submit(page, _site(page.url), room.lesson,
                                      problem, problem_type, result, room.problem_dt)

    async def execute(self, page, monitor, command, *, guard=None):
        feed = monitor.feed
        def valid():
            return ((guard is None or guard()) and feed and monitor.feed is feed and monitor.run and command.get('run') == monitor.run
                    and command.get('scope') == monitor.scope and not page.is_closed()
                    and monitor.active_run(monitor.store.get('live_settings') or {}) == monitor.run
                    and monitor.store.get('desired') in ('idle', 'paused')
                    and not monitor.store.get('worker_busy', False)
                    and _site(page.url) == feed.origin and page.context == feed.context)

        if not valid():
            raise ValueError('当前课堂或账号已变化，请重新打开课堂。')
        op = command['op']
        lesson = feed._lesson_id(page.url)
        room = feed.rooms.get(lesson)
        if not room or lesson != feed.active_lesson:
            raise ValueError('请先打开正在授课的课堂，等随堂题显示后再读取。')

        def identity():
            return (monitor.scope, lesson, room.active_problem, room.problem_time, room.current)

        def open_now():
            return (valid() and not room.ended and lesson == feed._lesson_id(page.url)
                    and feed.active_lesson == lesson)

        def expired():
            return bool(room.deadline and time.time() >= room.deadline)

        if not open_now():
            raise ValueError('课堂已结束或已切换。')
        if op == 'read':
            await self.clear()
            key = identity()
            handle = await page.evaluate_handle(_FORM, guard is not None)
            self.handle = handle
            preview = await handle.evaluate(
                '(form, expired) => form && {...form.preview, mode:form.mode(expired)}', expired())
            if (not preview or not open_now() or key != identity() or preview['mode'] == 'changed'
                    or (room.active_problem and preview['problem'] and room.active_problem != preview['problem'])):
                await self.clear()
                if expired():
                    raise ValueError('倒计时已结束，未找到当前题的提交或补交入口。')
                raise ValueError('未找到唯一可作答的随堂题，请在学习浏览器展开题目或直接作答。')
            if preview['mode'] == 'closed':
                await self.clear()
                raise SubmissionClosed('课堂页面未开放提交或补交。')
            token = uuid.uuid4().hex
            self.bound = (key, token, preview)
            return {'ok': True, 'question': dict(preview, token=token)}
        if op != 'submit' or not self.bound or (identity(), command.get('token')) != self.bound[:2]:
            raise ValueError('题目已更新，请重新读取。')
        key, _, preview = self.bound
        values = command['answers']
        count = len(preview['labels'])
        if preview['type'] == 'text':
            if len(values) != count or not all(type(x) is str and x.strip() and len(x) <= 4000 for x in values):
                raise ValueError('请填写全部答案，每空不超过 4000 字。')
        elif (not values or not all(type(x) is int and 0 <= x < count for x in values)
              or len(values) != len(set(values)) or (preview['type'] == 'single' and len(values) != 1)):
            raise ValueError('请核对选择的选项。')
        handle = self.handle
        self.bound = None
        try:
            try:
                filled = await handle.evaluate('(form,v)=>form.fill(v)', dict(values=values, expired=expired()))
                if filled == 'closed':
                    raise SubmissionClosed('课堂页面未开放提交或补交，未写入答案。')
                if not filled:
                    raise ValueError('网页题目已变化，未点击提交。请重新读取。')
                await asyncio.sleep(.18)
                mode = (open_now() and identity() == key and
                        await handle.evaluate('(form,v)=>form.submit(v)', dict(values=values, expired=expired())))
                if not mode:
                    raise ValueError('网页填写结果未通过核对，未点击提交。请打开课堂检查。')
            except SubmissionClosed:
                # The countdown may have closed the official form. The lesson
                # API still accepts this answer with the problem's original dt.
                reply = await self.late_submit(page, room, preview, values, guard=open_now)
                if reply is None:
                    raise
                if not reply.get('ok'):
                    raise SubmissionClosed(reply['message'])
                room.record('notice', '随堂题已延时提交（接口）', time.time(), ('submitted', key))
                return reply
            action = '延时提交' if mode == 'late' else '提交'
            for _ in range(15):
                await asyncio.sleep(.2)
                if not valid() or identity() != key:
                    break
                outcome = await handle.evaluate('form=>form.result()')
                if outcome == 'rejected':
                    reply = await self.late_submit(page, room, preview, values, guard=open_now)
                    if reply and reply.get('ok'):
                        room.record('notice', '随堂题已延时提交（接口）', time.time(), ('submitted', key))
                        return reply
                    reason = reply['message'].rstrip('。') if reply and reply.get('message') else ''
                    return {'ok': False, 'rejected': True,
                            'message': f'课堂页面未接受本次{action}' +
                                       (f'；{reason}' if reason else '') + '，请到课堂核对。'}
                if outcome == 'success':
                    room.record('notice', f'随堂题已{action}', time.time(), ('submitted', key))
                    return {'ok': True, 'message': f'官方页面已显示{action}成功。'}
            return {'ok': False, 'uncertain': True, 'message': f'已点击{action}，未见成功回执。请打开课堂检查是否需要二次确认。'}
        finally:
            await self.clear()
