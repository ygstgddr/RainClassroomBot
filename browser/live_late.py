"""Late submission of a classroom problem through the lesson API.

Ported from `AneryCoft/course_helper` (`RCCourseApi.answer` with `retry: true`
and `time: problemDt`). Once the countdown is over the app no longer trusts the
local clock: it posts the answer to the problem retry endpoint with the
problem's original `dt`, which is what lets a finished answer be accepted after
"提交" has disappeared from the page.

The request runs inside the signed-in classroom page, so the cookie, origin and
CSRF token are the page's own. Nothing here opens a socket or stores a token.
"""
import html
import re

RETRY_PATH = '/api/v3/lesson/problem/retry'
ANSWER_PATH = '/api/v3/lesson/problem/answer'

TYPE_SINGLE, TYPE_MULTIPLE, TYPE_VOTE, TYPE_BLANK, TYPE_SUBJECTIVE = 1, 2, 3, 4, 5
CHOICE = (TYPE_SINGLE, TYPE_MULTIPLE, TYPE_VOTE)

# Same submission as the reference implementation, issued by the open page:
# one problem, the original dt, and no retry counter.
SUBMIT_SCRIPT = r"""async ({origin, lesson, path, body, timeout}) => {
    if (location.origin !== origin ||
        !new RegExp('/lesson/fullscreen/(?:v3/)?' + lesson + '/?$').test(location.pathname)) {
        return {state: 'stale'};
    }
    const headers = {'Content-Type': 'application/json', 'Accept': 'application/json',
        'X-Requested-With': 'XMLHttpRequest'};
    const token = document.cookie.match(/(?:^|;\s*)(?:csrftoken|XSRF-TOKEN)=([^;]+)/);
    if (token) headers['X-CSRFToken'] = decodeURIComponent(token[1]);
    try {
        const response = await fetch(path, {method: 'POST', credentials: 'same-origin',
            headers, body: JSON.stringify(body), redirect: 'error', cache: 'no-store',
            signal: AbortSignal.timeout(timeout)});
        let text = '';
        try { text = (await response.text()).slice(0, 2000); } catch (error) {}
        let data = null;
        try { data = JSON.parse(text); } catch (error) {}
        return {state: 'sent', status: response.status, ok: response.ok,
            code: data && typeof data.code === 'number' ? data.code : null,
            message: [data && data.msg, data && data.message, data && data.errorMsg]
                .find(value => typeof value === 'string' && value) || '',
            raw: text};
    } catch (error) {
        return {state: 'error', status: 0, code: null, message: String(error && error.message || error)};
    }
}"""


def plain_text(value, limit=1600):
    """Readable text of a problem body delivered as HTML."""
    text = re.sub(r'<(script|style)[^>]{0,200}>.*?</\1>', ' ', str(value or ''), flags=re.I | re.S)
    text = re.sub(r'<[^>]{0,400}>', ' ', text)
    return ' '.join(html.unescape(text).split())[:limit]


def option_keys(meta, count):
    """Option identities in the order the options are shown, empty when unsure."""
    keys = [key for key, _ in ((meta or {}).get('options') or ())
            if isinstance(key, str) and re.fullmatch(r'[A-Za-z0-9]{1,4}', key)]
    return keys if keys and len(keys) == count else []


def build_payload(problem, problem_type, result, dt, *, retry=True):
    """The body `course_helper` sends: one problem, its original dt, null retry count."""
    row = {'problemId': problem, 'dt': dt, 'problemType': problem_type, 'result': result}
    if not retry:
        return row
    row['retry_times'] = None
    return {'problems': [row]}


def result_for(problem_type, answers, keys=()):
    """Convert the answer card's values into the result object the lesson API expects."""
    if problem_type == TYPE_SUBJECTIVE:
        content = next((value for value in answers if isinstance(value, str)), '')
        return {'content': content, 'pics': [{'pic': '', 'thumb': ''}], 'videos': []}
    if problem_type in CHOICE:
        picked = []
        for index in answers:
            if type(index) is not int or not 0 <= index < len(keys):
                raise ValueError('选项与题目不匹配，请在课堂中核对。')
            picked.append(keys[index])
        if not picked:
            raise ValueError('没有可选答案，请在课堂中核对。')
        return picked
    values = [value for value in answers if isinstance(value, str) and value.strip()]
    if not values:
        raise ValueError('填空答案为空，请在课堂中核对。')
    return values


def question_from_problem(meta):
    """Answer straight from the presentation the page already received.

    `course_helper` reads the exercise from the lesson data, not from the page, so
    it can still answer once the form has gone. This keeps the same fallback.
    """
    meta = meta or {}
    problem_type, body = meta.get('type'), plain_text(meta.get('body', ''))
    if problem_type is None or not body:
        return None
    common = {'title': body, 'problem': meta.get('id', ''), 'media': '<img' in str(meta.get('body')).lower(),
              'mode': 'late'}
    if problem_type in CHOICE:
        options = [row for row in meta.get('options') or () if row and row[0]]
        labels = [f'{key}. {text}'.strip() for key, text in options]
        if not labels:
            return None
        return dict(common, type='multiple' if problem_type == TYPE_MULTIPLE else 'single',
                    labels=labels, multiline=False)
    if problem_type in (TYPE_BLANK, TYPE_SUBJECTIVE):
        count = min(32, meta.get('blanks') or 1)
        return dict(common, type='text', labels=[f'第 {index} 空' for index in range(1, count + 1)],
                    multiline=problem_type == TYPE_SUBJECTIVE)
    return None


async def _post(page, origin, lesson, path, body, timeout):
    try:
        return await page.evaluate(SUBMIT_SCRIPT, {'origin': origin, 'lesson': lesson,
                                                   'path': path, 'body': body, 'timeout': timeout})
    except Exception:
        return {'state': 'error', 'status': 0, 'code': None, 'message': ''}


def verdict(reply):
    if reply.get('state') == 'stale':
        return {'ok': False, 'stale': True, 'message': '课堂页面已切换，未补交。'}
    if reply.get('state') != 'sent':
        return {'ok': False, 'message': '接口延时提交没有取得响应，请到课堂核对。'}
    code = reply.get('code')
    if code == 0:
        return {'ok': True, 'message': '接口已接受延时提交。'}
    detail = str(reply.get('message') or '')[:120]
    if code is None:
        return {'ok': False, 'message': f'接口延时提交失败（HTTP {reply.get("status")}），请到课堂核对。'}
    return {'ok': False, 'message': '接口未接受延时提交' +
            (f'（{code}：{detail}）' if detail else f'（{code}）') + '。'}


async def submit(page, origin, lesson, problem, problem_type, result, dt, *, timeout=7000):
    """Post one late answer. Falls back to the plain answer path if retry is unknown."""
    if not problem or not lesson or type(dt) is not int:
        return {'ok': False, 'message': '缺少题目编号或发题时间，未补交。'}
    reply = await _post(page, origin, lesson, RETRY_PATH,
                        build_payload(problem, problem_type, result, dt), timeout)
    if reply.get('status') in (404, 405):
        reply = await _post(page, origin, lesson, ANSWER_PATH,
                            build_payload(problem, problem_type, result, dt, retry=False), timeout)
    return verdict(reply)
