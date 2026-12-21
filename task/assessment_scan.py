"""Independent, read-only inventory across the account's course catalog."""
import asyncio
import hashlib
import time

from core.errors import AdaptationRequired, LoginRequired, OpenWorkError, RetryableError
from core.courses import window_reason, timestamp


async def scan_assessments(adapter, store, concurrency):
    report = store.get('assessment_inventory', {})
    if not report.get('id') or report.get('phase') not in ('queued', 'running'):
        return 'idle'

    details_key = 'assessment_details:' + str(report.get('account') or '')
    observed = store.get(details_key, {})
    report.update(phase='running', courses=0, finished=0, tasks=[], failed=[], started=time.time())
    completed = False

    def active():
        return store.get('desired') == 'assessment_scan'

    def publish():
        store.set('assessment_inventory', report)

    async def scan_course(course):
        async with semaphore:
            if not active():
                return
            try:
                tasks = await adapter.scan_course(course, assessments_only=True)
            except LoginRequired:
                raise
            except Exception:
                report['failed'].append(course['name'][:200])
            else:
                if active():
                    dates = getattr(adapter, 'course_dates', {}).get(course['classroom_id']) or course
                    for task in tasks:
                        key = f"{task['classroom_id']}:{task['leaf_id']}"
                        details = dict(observed.get(key, {}))
                        due = timestamp(task.get('deadline')) or details.get('task_deadline')
                        if details.get('no_deadline') and not task.get('deadline'):
                            due = None
                        item = {
                            **details, 'id': key, 'course': task['course'][:200], 'title': task['title'][:300],
                            'kind': task['kind'], 'state': task['state'],
                            'class_name': str(course.get('class_name') or '')[:250],
                            'task_deadline': due, 'time_limit': task.get('time_limit') or details.get('time_limit'),
                            'requires_file': bool(task.get('requires_file') or details.get('requires_file')),
                            'open_work': bool(task.get('open_work')),
                            'available_from': max(filter(None, (timestamp(task.get('available_from')), timestamp(dates.get('start')))), default=None),
                            'deadline': min(filter(None, (due, timestamp(dates.get('end')))), default=None),
                        }
                        if not window_reason(None, item):
                            report['tasks'].append(item)
            report['finished'] += 1
            publish()

    jobs = []
    try:
        publish()
        account = await adapter.account()
        if account['id'] != report['account']:
            raise LoginRequired('当前登录账号已变化')
        cached = {str(c['classroom_id']): c for c in store.catalog(account['id'])}
        courses = [course for course in await adapter.courses()
                   if not window_reason(cached.get(course['classroom_id']) or course)]
        if active():
            report['courses'] = len(courses)
            publish()
            semaphore = asyncio.Semaphore(int(concurrency))
            jobs = [asyncio.create_task(scan_course(course)) for course in courses]
            await asyncio.gather(*jobs)
            # A final account check prevents retaining a mixed inventory after a login change.
            await adapter.account()
            completed = active()
    except LoginRequired:
        report.update(tasks=[], failed=[], message='账号已变化或登录失效，请登录后重新扫描')
    except Exception:
        report['message'] = '课程目录读取失败，请检查浏览器连接后重试'
    finally:
        for job in jobs:
            if not job.done():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        if not active():
            report.update(phase='cancelled', message='扫描已停止')
        elif completed:
            message = ('扫描结束，部分课程未能读取。' if report['failed'] else '课程清单已读取。')
            report.update(phase='done', message=message + '打开题页后才能判断是否适合 AI 作答。')
            report['tasks'].sort(key=lambda item: (item['course'], item['kind'], item['id']))
        else:
            report['phase'] = 'error'
        publish()
    return 'paused' if report.get('resume') == 'paused' else 'idle'


async def open_assessment(adapter, browser, store):
    """Consume one explicit selection before opening the exact assessment."""
    request = store.get('assessment_entry', {})
    resume = 'paused' if request.get('resume') == 'paused' else 'idle'
    if request.get('phase') != 'queued' or request.get('start_authorized') is not True:
        if request.get('phase') == 'opening':
            store.set('assessment_entry', {**request, 'phase': 'error', 'message': '任务操作曾中断，请重新选择。'})
        return resume

    def allowed():
        return store.get('desired') == 'assessment_open'

    def document_digest():
        return hashlib.sha256(browser.page.url.encode('utf-8')).hexdigest()

    store.set('assessment_entry', {**request, 'phase': 'opening'})
    result = {'phase': 'error', 'message': '未能核对任务入口。请在课程页找到该任务，开始后选择「填写当前题页」。'}
    try:
        account = await adapter.account()
        if account['id'] != request['account'] or not allowed():
            raise LoginRequired('账号或操作状态已变化')
        classroom_id, leaf_id = request['task_id'].split(':', 1)
        if not all(value.isascii() and value.isdecimal() for value in (classroom_id, leaf_id)):
            return resume
        tasks = await adapter.scan_course({'classroom_id': classroom_id, 'name': ''}, assessments_only=True)
        matches = [item for item in tasks if str(item['leaf_id']) == leaf_id]
        if not allowed():
            return resume
        if len(matches) != 1:
            result['message'] = '课程目录中没有唯一匹配的任务，请重新扫描。'
            return resume
        task = matches[0]
        reason = window_reason(getattr(adapter, 'course_dates', {}).get(classroom_id), task)
        if task['state'] in ('locked', 'completed') or reason:
            inventory = store.get('assessment_inventory', {})
            if inventory.get('account') == account['id']:
                for item in inventory.get('tasks', []):
                    if item['id'] == request['task_id']:
                        item['state'] = task['state']
                        if reason:
                            item['state'] = 'locked'
                store.set('assessment_inventory', inventory)
            result['message'] = (f'{reason}，已从待办移除。' if reason else
                '该任务已完成，已从待办移除。可在课程页查看老师开放的试卷。'
                if task['state'] == 'completed' else '该任务尚未解锁，已从待办移除。')
            return resume
        if task.get('requires_file'):
            result['message'] = '此任务需要提交文件，请手动完成。'
            return resume
        course_url = browser.page.url
        await browser.open_task(task, entry_allowed=allowed)
        started = await browser.start_assessment(task, course_url, allowed)
        details = getattr(browser, 'assessment_details', {})
        if details and allowed():
            key = 'assessment_details:' + account['id']
            store.set(key, {**store.get(key, {}), request['task_id']: details})
            inventory = store.get('assessment_inventory', {})
            if inventory.get('account') == account['id']:
                for item in inventory.get('tasks', []):
                    if item['id'] == request['task_id']:
                        item.update(details)
                        if details.get('task_deadline'):
                            ends = [v for v in (item.get('deadline'), details['task_deadline']) if v]
                            item['deadline'] = min(ends)
                store.set('assessment_inventory', inventory)
        if details.get('requires_file'):
            result['message'] = '网页要求提交文件，请手动完成。'
        elif window_reason(None, {'deadline': details.get('task_deadline')}):
            result['message'] = '这份任务已经截止。'
        elif started:
            result = {'phase': 'opened', 'document': document_digest(), 'message': '已进入答题，正在读取题页。'}
        else:
            result = {'phase': 'awaiting_start', 'message': '尚未检测到可读题目。请核对网页提示，进入题页后点「填写当前题页」。'}
    except LoginRequired:
        result['message'] = '请在内置浏览器完成登录或网页验证，再重新选择任务。'
    except RetryableError:
        result['message'] = '读取课程时网络连接失败，请稍后重试。'
    except (AdaptationRequired, OpenWorkError) as exc:
        result['message'] = str(exc)[:200]
    except Exception:
        pass
    finally:
        if not allowed():
            result = {'phase': 'cancelled', 'message': '已停止打开任务。'}
        store.set('assessment_entry', {**request, **result})
    return resume
