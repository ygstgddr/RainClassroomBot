"""Consent, chat, and task state for the learning browser's Agent console."""
from collections import Counter
import asyncio
import hashlib
import re
import threading
import uuid
from urllib.parse import urlsplit

from core.assessment_model import AssessmentModelError, review_questions, summarize_inventory
from core.assessment_agent import run_agent
from core.assessment_credentials import clear_key, load_key, save_key
from core.courses import window_reason
from core.config import app_root
from gui.assessment_tools import AGENT_PROMPT, BrowserAgentTools
from core.assessment_usage import collect_usage


MODELS = ('deepseek-flash', 'deepseek-v4-pro')
EFFORTS = ('none', 'low', 'high', 'max')
UNVERIFIED_SAVE = {'state': 'unverified', 'message': '未确认网站已保存。'}


def _review_item(question, tools, final, states, *, verified=None, retry_error=''):
    qid = question['id']
    state = states.get(qid, {})
    occupied = state.get('occupied', False)
    error = final.get('errors', {}).get(qid, '')
    note = final.get('review_notes', {}).get(qid, '')
    if qid in tools.written and (verified is None or qid in verified):
        status, message = 'filled', '生成回执时，题页控件确认了本次写入。'
    elif occupied or error == '已保留页面上的现有答案。':
        status, message = 'manual', '已保留题页现有答案。'
    elif question['issues']:
        status, message = 'manual', '、'.join(question['issues'])
    elif note:
        status, message = 'withheld', note
    elif error or retry_error or qid in tools.attempted:
        status, message = 'failed', error or retry_error or final.get('error') or '复核或写入未完成。'
    else:
        status, message = 'missing', '本次未填写这道题。'
    item = {'id': qid, 'label': f'第 {qid} 题', 'stem': question.get('stem', '')[:180],
            'status': status, 'message': message, 'can_locate': True,
            'can_retry': status in ('withheld', 'failed', 'missing')}
    if verified is not None and qid in verified:
        answer = tools.accepted[qid]
        labels = {option['id']: option['text'] for option in question['options']}
        if labels:
            choices = answer if isinstance(answer, list) else [answer]
            answer = ' / '.join(labels[choice] for choice in choices if choice in labels)
        if isinstance(answer, str) and answer:
            item['answer_preview'] = answer[:1000] + ('…' if len(answer) > 1000 else '')
    return item


def _manual_submission(items, warnings):
    if items and all(item['status'] in ('filled', 'saved') for item in items) and not warnings:
        return {'state': 'awaiting_review', 'message': '请逐题检查答案，然后在网页上手动提交。'}
    return {'state': 'blocked', 'message': '仍有题目需要检查或补写，请在网页上处理。'}


def _verified_writes(browser, tools):
    answers = {qid: tools.accepted[qid] for qid in tools.written}
    return browser.verify_assessment_answers(tools.capture, answers) if answers else set()


class AssessmentPanel:
    def __init__(self, owner):
        self.owner = owner
        self.key = ''
        self.account = None
        self.scan_id = None
        self.summary = ''
        self.operation = None
        self.scope = object()
        self.capture = None
        self.answers = []
        self.message = ''
        self._credentials_loaded = False
        self.history = []
        self.usage = {}
        self.steps = []
        self.fill_receipt = {}
        self.review_receipt = {}
        self.review_target = None
        self.review_active_question = None
        self.entry_id = None
        self.entry_options = None
        self.agent_uses_browser = False
        self.exercise_checkpoint = {}
        self.resume_exercise = None
        self.resume_message = ''
        self.active_model = None

    @property
    def owns_browser(self):
        return self.operation in ('locate', 'retry', 'preview') or self.operation == 'agent' and self.agent_uses_browser

    def reset(self, *, clear_chat=False):
        self.scope = object()
        self.resume_exercise = None
        self.resume_message = ''
        if clear_chat:
            self.exercise_checkpoint = {}
        self.scan_id = None
        self.summary = ''
        self.capture = None
        self.answers = []
        self.message = ''
        self.entry_id = None
        self.entry_options = None
        self.steps = []
        if clear_chat:
            self.history = []
            self.usage = {}
            self.fill_receipt = {}
            self.review_receipt = {}
            self.review_target = None

    def _start(self, operation, work, on_success):
        scope = self.scope
        conversation = self.usage
        turn = {}
        def report(delta):
            with self.owner._lock:
                for counts in (conversation, turn):
                    for key, number in delta.items():
                        counts[key] = counts.get(key, 0) + number
        self.operation = operation
        self.message = ''

        def run():
            try:
                with collect_usage(report):
                    result = work()
                if operation == 'agent' and isinstance(result, dict) and turn:
                    result['usage'] = turn
                error = ''
            except (ValueError, AssessmentModelError) as exc:
                error = str(exc)
            except Exception:
                error = '操作暂未完成，请检查连接后重试。'
            with self.owner._lock:
                self.operation = None
                if operation in ('locate', 'retry'):
                    self.review_active_question = None
                if self.scope is scope and not self.owner.closing:
                    if error:
                        self.message = error
                    else:
                        on_success(result)

        threading.Thread(target=run, daemon=True, name='RainAssessment').start()

    def snapshot(self, report, account, desired, available, entry=None, excluded_courses=()):
        if self.account is not None and account != self.account:
            self.reset(clear_chat=True)
        self.account = account
        report = report if report.get('account') == account else {}
        tasks = [task for task in report.get('tasks', []) if str(task.get('id', '')).partition(':')[0] not in excluded_courses
                 and not window_reason(None, task) and task.get('state') != 'locked']
        stats = {
            '课程数': report.get('courses', 0), '已扫描课程': report.get('finished', 0),
            '读取失败课程': len(report.get('failed', [])), '按类型': dict(Counter(item['kind'] for item in tasks)),
            '按状态': dict(Counter(item['state'] for item in tasks)),
        }
        if (available and report.get('phase') == 'done' and self.scan_id and self.scan_id == report.get('id')
                and self.key and not self.operation):
            self.scan_id = None
            key = self.key
            self._start('summary', lambda: summarize_inventory(stats, key), lambda text: setattr(self, 'summary', text))
        entry = entry or {}
        current_entry = entry if self.entry_id and self.entry_id == entry.get('id') else {}
        browser = self.owner.embedded_browser
        if (current_entry.get('phase') == 'opened' and desired in ('idle', 'paused') and available
                and not self.operation and not self.owner._busy() and browser.interactive
                and browser.rect is not None and browser.snapshot()['phase'] == 'ready'):
            self.entry_id = None
            if self.key and self.entry_options and browser.document_digest() == current_entry['document']:
                self._agent('检查并填写当前已授权的作业或测验题页。先读取题目，必要时观察并建立题目分组。'
                            '把共享阅读材料和题干结合起来，复核并填写；填写结束后停在题页，由用户检查和提交。',
                            self.entry_options, fill=True, read=True,
                            task_entry=current_entry if current_entry.get('account') == account else None)
            else:
                self.message = '打开后网页发生变化，请核对页面，再点「填写当前题页」。'

        phase = report.get('phase', 'idle')
        if phase in ('queued', 'running') and desired != 'assessment_scan':
            phase = 'cancelled'
        questions, warnings, _ = self.capture or ([], [], None)
        issues = [f"第 {item['id']} 题 · {'、'.join(item['issues'])}" for item in questions if item['issues']]
        return {
            'available': available, 'has_key': bool(self.key), 'operation': self.operation,
            'active_model': self.active_model if self.operation == 'agent' else None,
            'exercise_wait': self.resume_message if self.operation == 'agent' else '',
            'usage': dict(self.usage),
            'phase': phase, 'message': self.message, 'scan_message': report.get('message', ''),
            'stats': stats, 'tasks': tasks, 'failed': report.get('failed', []), 'summary': self.summary,
            'captured': len(questions), 'readable': len(questions) - len(issues), 'issues': issues,
            'warnings': warnings, 'answers': self.answers,
            'history': self.history, 'steps': self.steps, 'fill_receipt': self.fill_receipt,
            'review_receipt': self._review_snapshot(),
            'entry': {'phase': current_entry.get('phase'), 'message': current_entry.get('message', '')},
        }

    def _credential_root(self):
        config = self.owner.base_config or {}
        return config.get('root') or app_root()

    def _options(self, payload):
        model = payload.get('model')
        effort = payload.get('effort')
        online = payload.get('web_search')
        if model not in MODELS or effort not in EFFORTS or type(online) is not bool or (online and model != MODELS[1]):
            raise ValueError('请选择有效模型和推理强度。联网搜索需要 Pro。')
        return {'model': model, 'effort': effort, 'web_search': online}

    def _review_snapshot(self):
        if not self.review_receipt:
            return {}
        receipt = dict(self.review_receipt)
        target = self.review_target
        browser = self.owner.embedded_browser
        if not target or target[0] is not browser or target[1] != browser.navigation_revision:
            receipt.update(stale=True, items=[{**item, 'can_locate': False, 'can_retry': False}
                                             for item in receipt['items']])
            receipt['page_save'] = UNVERIFIED_SAVE
            receipt['submission'] = {'state': 'unavailable', 'message': '需要重新读取当前题页才能继续检查。'}
        if self.review_active_question:
            receipt['active_question_id'] = self.review_active_question
        return receipt

    def _publish_review(self, browser, browser_tools, final, embedded, revision, cancelled, task_entry=None):
        target, states, verified = None, {}, None
        if browser_tools.capture and not browser_tools.stopped():
            try:
                page = browser.remember_assessment_page(browser_tools.capture)
                states = browser.assessment_question_states(browser_tools.capture)
                verified = _verified_writes(browser, browser_tools)
                target = (embedded, revision, page)
            except (AttributeError, ValueError):
                # Preserve results when the current document can no longer
                # prove its identity. These rows cannot be acted on.
                pass
        items = [_review_item(q, browser_tools, final, states, verified=verified) for q in browser_tools.questions]
        warnings = browser_tools.capture[1] if browser_tools.capture else []
        receipt = {'receipt_id': uuid.uuid4().hex, 'items': items, 'warnings': warnings,
                   'page_save': browser_tools.page_save or UNVERIFIED_SAVE,
                   'submission': _manual_submission(items, warnings)}
        task_id = (task_entry or {}).get('task_id')
        if target and isinstance(task_id, str) and re.fullmatch(r'[0-9]+:[0-9]+', task_id):
            url = target[2].signature[0]
            if hashlib.sha256(url.encode('utf-8')).hexdigest() == task_entry.get('document'):
                receipt['task_id'] = task_id
        with self.owner._lock:
            if not cancelled():
                self.review_target = target
                self.review_receipt = receipt

    def _review_action(self, name, payload, browser):
        retry = name == 'assessment_retry_question'
        keys = {'id', 'receipt_id'}
        if retry:
            keys.update(('model', 'effort', 'web_search'))
        if (set(payload) != keys or not isinstance(payload['id'], str)
                or not isinstance(payload['receipt_id'], str)):
            raise ValueError('逐题操作参数无效。')
        receipt = self._review_snapshot()
        if receipt.get('receipt_id') != payload['receipt_id'] or receipt.get('stale'):
            raise ValueError('题页回执已过期，请重新读取当前题页。')
        qid = payload['id']
        row = next((item for item in receipt['items'] if item['id'] == qid), {})
        if not row.get('can_retry' if retry else 'can_locate'):
            raise ValueError('此题当前无法执行该操作。')
        key, options = self.key, self._options(payload) if retry else None
        if retry and not key:
            raise ValueError('请先保存 DeepSeek API Key。')
        if not browser.interactive or browser.rect is None or browser.snapshot()['phase'] != 'ready':
            raise ValueError('请先打开并等待可操作的原题页加载。')
        _, revision, target = self.review_target
        owner, scope = self.owner, self.scope
        self.review_active_question = qid

        def cancelled():
            return scope is not self.scope or owner.closing

        def switched():
            return owner.embedded_browser is not browser or browser.navigation_revision != revision

        def work():
            if switched():
                raise ValueError('回执对应的原题页已切换，请重新读取。')
            with browser.agent_session(lambda: cancelled() or switched()) as page:
                try:
                    capture = page.restore_assessment_page(target)
                    if not retry:
                        page.locate_assessment_question(capture, qid)
                        return None
                    return self._retry_question(page, capture, qid, key, options, lambda: cancelled() or switched())
                except ValueError:
                    with owner._lock:
                        if not cancelled():
                            self.review_target = None
                    raise

        def done(result):
            if switched():
                self.review_target = None
                self.message = '操作期间题页已改变，请重新读取。'
                return
            if result is None:
                self.message = f'已定位第 {qid} 题。'
                return
            item, page_save = result
            items = [item if old['id'] == qid else old for old in self.review_receipt['items']]
            self.review_receipt = {**self.review_receipt, 'items': items,
                'page_save': page_save or UNVERIFIED_SAVE,
                'submission': _manual_submission(items, self.review_receipt['warnings'])}
            self.message = f"第 {qid} 题：{item['message']}"

        self._start('retry' if retry else 'locate', work, done)
        return {'ok': True}

    def _retry_question(self, page, capture, qid, key, options, cancelled):
        tools = BrowserAgentTools(page, key, fill=True, question_id=qid, cancelled=cancelled, on_event=lambda _: None)
        tools.capture = capture
        question, = tools.questions
        states = page.assessment_question_states(capture)
        if states[qid]['occupied']:
            return _review_item(question, tools, {}, states), None
        if not states[qid]['can_write']:
            return _review_item(question, tools, {}, states, retry_error='答题控件当前不可编辑。'), None
        messages = [{'role': 'system', 'content': AGENT_PROMPT},
                    {'role': 'user', 'content': f'本次只重试第 {qid} 题。读取这道题后独立求解，调用复核填写工具。'}]
        error = '本次未完成复核与写入。'
        try:
            run_agent(key, messages, **options, tools=tools.specs(), execute=tools.execute,
                      cancelled=tools.stopped, completion_hint=tools.completion_hint)
        except AssessmentModelError as exc:
            error = str(exc)
        if tools.stopped():
            raise ValueError('重试期间题页已改变或操作已停止。')
        states = page.assessment_question_states(capture)
        verified = _verified_writes(page, tools)
        return _review_item(question, tools, tools.finish(), states, verified=verified, retry_error=error), tools.page_save

    def _agent(self, text, options, *, fill=False, read=False, task_entry=None):
        if not self.key:
            raise ValueError('请先保存 DeepSeek API Key。')
        owner, scope, key = self.owner, self.scope, self.key
        self.agent_uses_browser = read
        self.active_model = None
        self.steps = []
        self.fill_receipt = {}
        if fill:
            self.review_receipt = {}
            self.review_target = None
        self.history = [*self.history[-18:], {'role': 'user', 'text': text}]
        messages = [{'role': 'system', 'content': AGENT_PROMPT}]
        if fill:
            messages.append({'role': 'user', 'content': text})
        else:
            messages.extend({'role': item['role'], 'content': item['text'][:6000]} for item in self.history
                            if not item.get('local_preview'))

        def cancelled():
            return scope is not self.scope or owner.closing

        def event(step):
            with owner._lock:
                if not cancelled():
                    self.steps = [*self.steps[-23:], step]

        def receipt(result):
            with owner._lock:
                if not cancelled() and ('filled' in result or 'filled' not in self.fill_receipt):
                    self.fill_receipt = result

        def ask_resume(message):
            with owner._lock:
                if cancelled():
                    return None
                self.resume_message = message
                self.resume_exercise = threading.Event() if message else None
                return self.resume_exercise

        def run():
            if read:
                embedded = owner.embedded_browser
                if fill and hasattr(embedded, 'agent_connection'):
                    from browser.open_work import run_dialogue
                    result = asyncio.run(run_dialogue(*embedded.agent_connection(), key=key, options=options,
                        cancelled=cancelled, event=event, store=owner.store, account=self.account,
                        on_model=lambda model: setattr(self, 'active_model', model)))
                    if result is not None:
                        return result
                with owner.embedded_browser.agent_session(cancelled) as browser:
                    return execute_browser(browser)
            return run_agent(key, messages, **options, tools=[], execute=lambda *_: {}, cancelled=cancelled)

        def execute_browser(browser):
            if fill and browser.requires_file():
                return {'text': '这份任务要求提交文件，已留给你手动完成。'}
            if fill and hasattr(browser, 'page'):
                from browser.step_exercise import run_exercise
                result = run_exercise(browser, key, options['model'], event, cancelled,
                                      checkpoint=self.exercise_checkpoint, account=self.account,
                                      ask_resume=ask_resume)
                if result is not None:
                    return result
            browser_tools = BrowserAgentTools(browser, key, fill=fill, cancelled=cancelled,
                                              on_event=event, on_receipt=receipt)
            embedded = owner.embedded_browser
            revision = getattr(embedded, 'navigation_revision', None)
            try:
                result = run_agent(key, messages, **options, tools=browser_tools.specs(), execute=browser_tools.execute,
                                   cancelled=browser_tools.stopped, completion_hint=browser_tools.completion_hint)
            finally:
                if fill and not cancelled():
                    final = browser_tools.finish()
                    self._publish_review(browser, browser_tools, final, embedded, revision, cancelled, task_entry)
            if fill and not browser_tools.stopped():
                receipt(final)
                status = final.get('submission', {}).get('message') or final.get('error') or '请检查题页后手动提交。'
                # Execution status is produced by the controller, not model claims.
                result['text'] = f"{status}\n\n实际写入 {len(final.get('filled', []))} 题。" + (
                    '\n存在未通过复核或未能写入的题目，请查看执行回执。'
                    if final.get('withheld') or final.get('errors') else '')
            return result

        def remember(result):
            self.history = [*self.history, {'role': 'assistant', **result, 'steps': self.steps,
                                           'receipt': self.fill_receipt}]
            self.fill_receipt = {}

        self._start('agent', run, remember)

    def action(self, name, payload):
        owner = self.owner
        if not owner.embedded_browser or owner.demo:
            raise ValueError('请在内置浏览器中打开 Agent。')
        if name == 'assessment_console':
            if payload:
                raise ValueError('控制台参数无效。')
            if not self._credentials_loaded:
                self._credentials_loaded = True
                try:
                    self.key = load_key(self._credential_root())
                except ValueError as exc:
                    self.message = str(exc)
            return {'ok': True}
        if name == 'assessment_save_key':
            if set(payload) != {'api_key'} or self.operation:
                raise ValueError('请结束当前操作后再修改密钥。')
            save_key(self._credential_root(), payload['api_key'])
            self.key = payload['api_key'].strip()
            self._credentials_loaded = True
            self.message = '已保存到当前 Windows 用户。'
            return {'ok': True}
        if name == 'assessment_clear_key':
            if payload or self.operation:
                raise ValueError('请结束当前操作后再移除密钥。')
            clear_key(self._credential_root())
            self.key = ''
            self.message = '已移除本机密钥。'
            return {'ok': True}
        if name == 'assessment_resume_exercise':
            if payload or self.operation != 'agent' or self.resume_exercise is None:
                raise ValueError('当前没有等待继续的题目。')
            self.resume_exercise.set()
            self.resume_exercise = None
            self.resume_message = ''
            return {'ok': True}
        if name == 'assessment_cancel':
            if payload:
                raise ValueError('扫描参数无效')
            self.reset()
            if owner.store.get('desired') in ('assessment_scan', 'assessment_open'):
                owner.store.set('desired', 'paused')
            if self.operation:
                self.message = '已停止后续操作，正在等待当前请求结束。'
            return {'ok': True}
        if name == 'assessment_clear_chat':
            if payload or self.operation:
                raise ValueError('请结束当前操作后再清空对话。')
            self.history = []
            self.usage = {}
            self.steps = []
            self.fill_receipt = {}
            return {'ok': True}
        if self.operation:
            raise ValueError('请等待当前操作结束')
        if name == 'assessment_chat':
            if set(payload) != {'text', 'model', 'effort', 'web_search', 'read_page'} or type(payload['read_page']) is not bool:
                raise ValueError('聊天参数无效。')
            text = payload['text']
            if not isinstance(text, str) or not text.strip() or len(text) > 6000:
                raise ValueError('请输入 1 至 6000 字符。')
            if payload['read_page'] and (owner._busy() or not owner.watchdog or not owner._alive()):
                raise ValueError('请先结束当前浏览器操作，再允许 Agent 读取网页。')
            self._agent(text.strip(), self._options(payload), read=payload['read_page'])
            return {'ok': True}
        if owner._busy() or not owner.watchdog or not owner._alive():
            raise ValueError('请先连接内置浏览器并等待当前任务结束。')
        if name in ('assessment_locate_question', 'assessment_retry_question'):
            return self._review_action(name, payload, owner.embedded_browser)
        if name == 'assessment_preview':
            if payload:
                raise ValueError('读题参数无效。')
            scope = self.scope
            self.entry_id = None

            def preview():
                with owner.embedded_browser.agent_session(lambda: scope is not self.scope or owner.closing) as page:
                    questions, warnings, _ = page.read_assessment_page()
                parts = [f'当前页共 {len(questions)} 个答题项', *warnings]
                material = ''
                for q in questions:
                    if q.get('response_mode') == 'dialogue':
                        return '\n\n'.join([q['label'], q['stem'], *warnings])
                    if q.get('material') and q['material'] != material:
                        material = q['material']
                        parts.append(material)
                    kind = {'single': '单选', 'multiple': '多选', 'text': '填空'}.get(q['kind'], '待核对')
                    if q.get('response_mode') == 'written':
                        kind = '主观题'
                    parts.append(f"第 {q['id']} 项 · {kind}\n{q['stem']}")
                    parts.extend(f"{opt['id']}）{opt['text']}" for opt in q['options'])
                    if q['issues']:
                        parts.append('请核对 · ' + '、'.join(q['issues']))
                return '\n\n'.join(parts)

            def display(text):
                self.history = [*[item for item in self.history if not item.get('local_preview')],
                                {'role': 'assistant', 'local_preview': True, 'text': text}]

            self._start('preview', preview, display)
            return {'ok': True}
        if name == 'assessment_run_current':
            if set(payload) != {'model', 'effort', 'web_search'}:
                raise ValueError('填写参数无效。')
            from browser.open_work import EXERCISE
            source = owner.embedded_browser.snapshot().get('url') or ''
            instruction = ('处理当前课程作业。开放型问答使用 DeepSeek V4 Pro，逐轮核对并发送。'
                           if EXERCISE.fullmatch(urlsplit(source).path) else
                           '观察并填写当前这页已批准的题目。只填写工具复核通过的题目，'
                           '写入后请用户检查，留在题页等待手动提交。')
            self._agent(instruction, self._options(payload), fill=True, read=True)
            return {'ok': True}
        if name == 'assessment_select_task':
            if set(payload) != {'id', 'model', 'effort', 'web_search'} or not self.key:
                raise ValueError('请先配置密钥并扫描任务。')
            account = owner.store.get('account', {}).get('id')
            report = owner.store.get('assessment_inventory', {})
            catalog = {str(c['classroom_id']): c for c in owner.store.catalog(account)}
            task = next((item for item in report.get('tasks', []) if item['id'] == payload['id']
                         and not window_reason(catalog.get(item['id'].partition(':')[0]), item)
                         and not item.get('requires_file')
                         and item['state'] not in ('completed', 'locked')), None)
            if (not account or report.get('account') != account
                    or report.get('phase') not in ('done', 'cancelled', 'error') or not task):
                raise ValueError('此任务需要重新扫描，或已经完成或尚未开放。')
            self.entry_options = self._options(payload)
            self.entry_id = uuid.uuid4().hex
            self.message = ''
            owner.store.set('assessment_entry', {'id': self.entry_id, 'phase': 'queued',
                'account': account, 'task_id': task['id'], 'resume': owner.store.get('desired', 'idle'),
                'start_authorized': True, 'message': f"正在进入「{task['title']}」，题页打开后会自动作答…"})
            owner.store.set('desired', 'assessment_open')
            return {'ok': True}
        if name == 'assessment_scan':
            if payload and set(payload) != {'api_key'}:
                raise ValueError('扫描参数无效')
            key = payload.get('api_key', '')
            if not isinstance(key, str) or len(key) > 512 or any(not 33 <= ord(c) <= 126 for c in key):
                raise ValueError('DeepSeek API Key 格式无效')
            if not key and not self.key:
                raise ValueError('请先填写 DeepSeek API Key')
            account = owner.store.get('account', {}).get('id')
            if not account:
                raise ValueError('请先登录雨课堂')
            self.reset()
            self.key = key or self.key
            self.account = account
            self.scan_id = uuid.uuid4().hex
            owner.store.set('assessment_inventory', {'id': self.scan_id, 'account': account, 'phase': 'queued',
                'resume': owner.store.get('desired', 'idle')})
            owner.store.set('desired', 'assessment_scan')
            return {'ok': True}
        if payload:
            raise ValueError('题页操作参数无效')
        browser = owner.embedded_browser
        if name == 'assessment_capture':
            self.capture = None
            self.answers = []
            self._start('capture', browser.read_assessment_page, lambda result: setattr(self, 'capture', result))
        elif name == 'assessment_review':
            if not self.capture or not self.key or all(item['issues'] for item in self.capture[0]):
                raise ValueError('请先开启答题助手，再读取当前题页')
            capture, key, scope = self.capture, self.key, self.scope
            self.answers = []

            def review():
                if browser.read_assessment_page() != capture:
                    raise ValueError('题页已变化，请重新读取后确认。')
                questions = capture[0]

                def cancelled():
                    return self.scope is not scope or browser.navigation_revision != capture[2]

                results = review_questions(questions, key, cancelled=cancelled)
                if cancelled():
                    raise ValueError('复核期间题页已改变，本次结果已丢弃。')
                for question, result in zip(questions, results, strict=True):
                    options = {item['id']: item['text'] for item in question['options']}
                    answer = result['answer']
                    if answer is not None and options:
                        answer = ' / '.join(options[item] for item in (answer if isinstance(answer, list) else [answer]))
                    result.update(answer=answer, stem=question['stem'][:220])
                return results

            self._start('review', review, lambda results: setattr(self, 'answers', results))
        else:
            raise ValueError('未知答题操作')
        return {'ok': True}
