"""Bridge commands/lifecycle without WebView2 or a real learning account."""
import json
import threading
import time

import pytest

from core.config import load_config
from core.sites import PRESETS, read_sites, site_config
from core.store import Store
from gui.web_interface import WebInterface
import gui.web_interface as bridge
from tests.test_core import sample


def ready_store(tmp_path):
    store = Store(tmp_path)
    store.set('account', {'id': 'a', 'name': '测试账号', 'cookie': 'PRIVATE_COOKIE'})
    store.set('course_catalog:a', [
        {'classroom_id': '10', 'name': '当前课程', 'class_name': '演示班级',
         'start': time.time() - 1000, 'end': time.time() + 1000, 'course_sign': 'PRIVATE_SIGN'},
        {'classroom_id': '11', 'name': '历史课程', 'start': time.time() - 5000, 'end': time.time() - 1000}])
    store.select_courses(['10'])
    store.merge_course('a', '10', [sample()])
    store.set('desired', 'idle')
    store.set('worker_busy', False)
    return store


def config_at(tmp_path):
    config = load_config()
    config.update(root=str(tmp_path), profile_dir=str(tmp_path / 'edge_profile'))
    return config


class FakeDog:
    def __init__(self, config=None, release=None):
        self.config = config
        self.alive = True
        self.stopped = False
        self.started = False
        self.release = release
        self.joining = threading.Event()

    def is_alive(self):
        return self.alive

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        if self.release is None:
            self.alive = False

    def join(self, timeout=None):
        self.joining.set()
        if self.release and self.release.wait(timeout):
            self.alive = False


def wait(predicate, timeout=3):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError('Bridge lifecycle did not finish')


def test_snapshot_whitelists_fields_and_scope(tmp_path):
    store = ready_store(tmp_path)
    store.update('a:10:1', evidence='PRIVATE_SERVER_PROOF', note='cookie=PRIVATE_NOTE https://x.test/view?token=PRIVATE_URL')
    store.set('current', {'course': '当前课程', 'title': '任务', 'playbackRate': 2,
                          'cookie': 'PRIVATE_CURRENT', 'course_sign': 'PRIVATE_CURRENT_SIGN'})
    store.merge_course('a', '11', [dict(sample(leaf='2'), classroom_id='11')])
    state = WebInterface(store).snapshot()
    text = json.dumps(state, ensure_ascii=False)
    assert 'PRIVATE_' not in text
    assert 'evidence' not in text and 'profile_dir' not in text
    assert state['counts']['tasks'] == 1
    assert state['current']['playbackRate'] == 2
    assert state['courses'][0]['selected']
    assert state['state']['primary']['action'] == 'start'
    assert state['tasks'][0]['progress'] == 0


def test_course_cards_show_five_soonest_open_tasks_from_the_exact_course(tmp_path):
    store = ready_store(tmp_path)
    now = time.time()
    catalog = store.catalog()
    catalog.append({'classroom_id': '101', 'name': catalog[0]['name'], 'end': now + 2000})
    store.set('course_catalog:a', catalog)
    store.merge_course('a', '10', [sample(leaf='old')])
    store.merge_course('a', '10', [
        dict(sample(leaf=str(i)), title=f'任务 {i}', deadline=now + i * 100)
        for i in (6, 4, 5, 1, 3, 2)
    ] + [
        dict(sample(leaf='expired'), title='过期', deadline=now - 1),
        dict(sample(leaf='future'), title='未开始', available_from=now + 30, deadline=now + 60),
        dict(sample(leaf='locked'), title='锁定', state='locked', deadline=now + 10),
        dict(sample(leaf='done'), title='完成', state='completed', evidence='confirmed', deadline=now + 50),
        dict(sample(leaf='undated'), title='无日期'),
    ])
    store.merge_course('a', '101', [dict(sample(), key='a:101:1', classroom_id='101', title='同名另一班')])
    store.merge_course('b', '10', [dict(sample('b'), title='另一个账号', deadline=now + 5)])
    snapshot = WebInterface(store).snapshot()
    cards = {course['id']: course for course in snapshot['courses']}
    assert cards['10']['recent_tasks_status'] == 'available'
    assert cards['10']['recent_tasks'] == [{'title': f'任务 {i}', 'deadline': now + i * 100} for i in range(1, 6)]
    assert not cards['101']['selected']
    assert cards['101']['recent_tasks'] == [{'title': '同名另一班', 'deadline': None}]
    assert all(task['course_id'] == '10' for task in snapshot['tasks'])


def test_course_card_assessments_deduplicate_and_only_show_task_deadlines(tmp_path):
    store = ready_store(tmp_path)
    now = time.time()
    store.set('course_catalog:a', [*store.catalog(), {'classroom_id': '101', 'name': '作业班', 'end': now + 900}])
    store.merge_course('a', '10', [
        dict(sample(), title='队列同一道作业', kind='homework'),
        dict(sample(leaf='2'), title='队列已完成', state='completed', evidence='confirmed'),
        dict(sample(leaf='3'), title='状态已更新', kind='homework'),
    ])
    report = {'account': 'a', 'phase': 'done', 'started': now + 1, 'tasks': [
        dict(id='10:1', state='manual', kind='homework', title='重复作业', deadline=now + 50, task_deadline=now + 50),
        dict(id='10:2', state='manual', kind='homework', title='过时的未完成', task_deadline=now + 30),
        dict(id='10:3', state='completed', kind='homework', title='已完成'),
        dict(id='101:1', state='manual', kind='homework', title='截止时间未提供', deadline=now + 900, task_deadline=None),
        dict(id='101:2', state='manual', kind='homework', title='单独扫描的测验', deadline=now + 900, task_deadline=now + 1500),
        dict(id='101:3', state='unknown', kind='homework', title='未证实有待办', task_deadline=now + 15),
        dict(id='101:4', state='manual', kind='homework', title='尚未开启', available_from=now + 20, task_deadline=now + 100),
        dict(id='101:5:6', state='manual', kind='homework', title='无效 ID', task_deadline=now + 1),
    ]}
    store.set('assessment_inventory', report)
    ui = WebInterface(store)
    cards = {course['id']: course for course in ui.snapshot()['courses']}
    assert cards['10']['recent_tasks'] == [{'title': '重复作业', 'deadline': now + 50}]
    assert cards['101']['recent_tasks'] == [{'title': '单独扫描的测验', 'deadline': now + 1500},
                                            {'title': '截止时间未提供', 'deadline': None}]
    store.set('assessment_inventory', {**report, 'account': 'b'})
    assert next(course for course in ui.snapshot()['courses'] if course['id'] == '101')['recent_tasks'] == []


def test_course_cards_distinguish_unscanned_empty_and_unconfirmed(tmp_path):
    store = ready_store(tmp_path)
    store.set('course_catalog:a', [{'classroom_id': cid, 'name': '同名课程'} for cid in ('10', '30', '31', '32', '33')])
    store.merge_course('a', '30', [])
    store.fail_course_scan('a', '31')
    store.merge_course('a', '32', [dict(sample(), classroom_id='32', key='a:32:1', state='manual',
                                       completion_known=False, progress=None)])
    ui = WebInterface(Store(tmp_path))

    def cards():
        return {course['id']: course['recent_tasks_status'] for course in ui.snapshot()['courses']}

    assert cards() == {'10': 'available', '30': 'empty', '31': 'unknown', '32': 'unknown', '33': 'unscanned'}
    store.select_courses(['33'])
    store.set('desired', 'scan')
    store.set('scan_progress', {'status': 'running', 'mode': 'tasks', 'started': time.time() - 1})
    assert cards()['33'] == 'scanning'
    store.merge_course('a', '33', [])
    assert cards()['33'] == 'empty'
    store.set('desired', 'login')
    assert set(cards().values()) == {'unscanned'}


def test_start_scans_implicitly_pause_resume_and_filters(tmp_path):
    store = ready_store(tmp_path)
    ui = WebInterface(store)
    assert ui.action('primary')['ok']
    assert store.get('desired') == 'run' and store.get('run_mode') == 'start'
    assert ui.snapshot()['state']['primary']['action'] == 'pause'
    assert not ui.action('select_courses', {'mode': 'clear'})['ok']
    assert store.selected_courses() == ['10']
    assert ui.action('primary')['ok'] and store.get('desired') == 'paused'
    assert ui.action('primary')['ok'] and store.get('run_mode') == 'resume'
    assert ui.action('task_filter', {'type': 'slides', 'unfinished_only': False})['ok']
    assert ui.snapshot()['filters'] == {'task_type': 'slides', 'unfinished_only': False}
    assert not ui.action('task_filter', {'type': '<script>'})['ok']


def test_empty_selection_never_runs_and_current_course_group(tmp_path):
    store = ready_store(tmp_path)
    ui = WebInterface(store)
    assert ui.action('select_courses', {'mode': 'clear'})['ok']
    response = ui.action('primary')
    assert response['navigate'] == 'courses'
    assert store.get('desired') == 'idle'
    assert not ui.action('start')['ok']
    assert ui.action('select_courses', {'mode': 'current'})['ok']
    assert store.selected_courses() == ['10']
    assert not ui.action('select_course', {'id': '11', 'selected': True})['ok']
    assert store.selected_courses() == ['10']
    assert [c['id'] for c in ui.snapshot()['courses']] == ['10']
    assert not ui.action('select_course', {'id': 'foreign', 'selected': True})['ok']


def test_cancelled_first_login_can_connect_again(tmp_path):
    store = Store(tmp_path)
    store.set('desired', 'login')
    store.set('login_resume', {'action': 'catalog'})
    ui = WebInterface(store)
    assert ui.snapshot()['state']['phase'] == 'login_required'
    assert ui.snapshot()['state']['primary']['action'] == 'pause'
    ui.action('primary')
    assert store.get('login_resume') is None
    assert ui.snapshot()['state']['primary']['action'] == 'load_courses'
    ui.action('primary')
    assert store.get('desired') == 'catalog'
    assert store.get('scan_progress')['status'] == 'queued'


def test_all_failed_primary_retries_only_scoped_failed_tasks(tmp_path):
    store = ready_store(tmp_path)
    store.update('a:10:1', state='failed', attempts=3)
    store.merge_course('a', '11', [dict(sample(leaf='2'), classroom_id='11', state='failed', attempts=3)])
    ui = WebInterface(store)
    assert ui.snapshot()['state']['primary']['action'] == 'retry_failed'
    assert ui.action('primary')['ok']
    assert store.get('desired') == 'run'
    chosen = store.scoped_rows()[0]
    assert chosen['state'] == 'pending' and chosen['attempts'] == 0
    assert next(t for t in store.rows() if t['classroom_id'] == '11')['state'] == 'failed'


def test_retry_rejects_manual_foreign_or_nonfailed_and_never_completes(tmp_path):
    store = ready_store(tmp_path)
    ui = WebInterface(store)
    assert not ui.action('retry_tasks', {'ids': ['a:10:1']})['ok']
    assert not ui.action('retry_tasks', {'ids': ['foreign']})['ok']
    assert not ui.action('set', {'state': 'completed', 'evidence': 'fake'})['ok']
    assert store.rows()[0]['state'] == 'pending'


def test_scan_error_empty_state_does_not_claim_completion(tmp_path):
    store = ready_store(tmp_path)
    store.set('scan_progress', {'status': 'failed', 'message': '课程读取失败'})
    store.set('scan_errors', [{'course': '当前课程', 'reason': 'HTTP 400', 'cookie': 'PRIVATE_ERROR'}])
    store.set('workflow', {'phase': 'error', 'message': '请重试'})
    state = WebInterface(store).snapshot()
    assert state['state']['phase'] == 'error'
    assert state['counts']['completed'] == 0 and state['counts']['errors'] == 1
    assert '未成功完成' in state['empty']['tasks']
    assert state['scan_errors'] == [{'course': '当前课程', 'message': 'HTTP 400'}]


def test_pausing_and_unknown_total_scan_are_visible(tmp_path):
    store = ready_store(tmp_path)
    store.set('desired', 'scan')
    store.set('scan_progress', {'status': 'queued', 'total': 0, 'completed': 0})
    ui = WebInterface(store)
    state = ui.snapshot()
    assert state['state']['phase'] == 'scanning'
    assert state['progress']['indeterminate']
    ui.action('pause')
    assert store.get('scan_progress')['status'] == 'cancelled'
    store.set('worker_busy', True)
    assert ui.snapshot()['state']['phase'] == 'pausing'
    assert not ui.snapshot()['state']['primary']['enabled']


@pytest.mark.parametrize('payload', [None, {'url': 'https://x:y@example.com/web'}, {'url': 'https://example.com/web?token=x'}, {'url': 12}])
def test_invalid_site_never_stops_existing_worker(tmp_path, payload):
    config = config_at(tmp_path)
    dog = FakeDog()
    ui = WebInterface(ready_store(tmp_path), dog, base_config=config)
    # None has no URL and is rejected rather than interpreted as a restart.
    response = ui.action('switch_site', payload)
    assert not response['ok']
    assert not dog.stopped and not ui.switching


def test_switch_waits_old_worker_and_keeps_snapshot_responsive(tmp_path):
    config = config_at(tmp_path)
    store = ready_store(tmp_path)
    release = threading.Event()
    old = FakeDog(release=release)
    created = []
    def factory(cfg):
        dog = FakeDog(cfg)
        created.append(dog)
        return dog
    ui = WebInterface(store, old, base_config=config, watchdog_factory=factory)
    try:
        assert ui.action('switch_site', {'url': PRESETS[1]})['ok']
        assert old.joining.wait(1)
        assert not created
        assert ui.snapshot()['state']['phase'] == 'switching'
        assert not ui.action('start')['ok']
        assert not (tmp_path / 'sites').exists()
        release.set()
        wait(lambda: not ui.switching)
        assert ui.active_site == PRESETS[1] and created[0].started
        assert ui.store.selected_courses() == [] and ui.store.rows() == []
        assert read_sites(config)[0] == PRESETS[1]
        assert ui.action('switch_site', {'url': PRESETS[0]})['ok']
        wait(lambda: not ui.switching)
        assert ui.store.path == store.path
        assert ui.store.selected_courses() == ['10']
    finally:
        release.set()
        ui.close()
        wait(lambda: ui.closed)


def test_close_during_switch_aborts_new_worker(tmp_path):
    config = config_at(tmp_path)
    release = threading.Event()
    dog = FakeDog(release=release)
    created = []
    ui = WebInterface(ready_store(tmp_path), dog, base_config=config,
                      watchdog_factory=lambda cfg: created.append(cfg))
    class Window:
        destroyed = False
        def destroy(self):
            self.destroyed = True
    window = Window()
    ui.bind_window(window)
    ui.action('switch_site', {'url': PRESETS[1]})
    assert dog.joining.wait(1)
    assert ui.on_closing() is False
    release.set()
    wait(lambda: ui.closed)
    assert window.destroyed and not created
    assert read_sites(config)[0] == PRESETS[0]
    assert ui.on_closing() is True


def test_stopped_watchdog_has_recovery_and_start_failure_is_readable(tmp_path):
    config = config_at(tmp_path)
    dog = FakeDog();dog.alive = False
    def fail(config):
        raise OSError('PRIVATE_PROFILE_PATH')
    ui = WebInterface(ready_store(tmp_path), dog, base_config=config, watchdog_factory=fail)
    assert ui.snapshot()['state']['primary']['action'] == 'recover'
    assert ui.action('primary')['ok']
    wait(lambda: not ui.switching)
    assert 'PRIVATE_' not in json.dumps(ui.snapshot())
    assert ui.snapshot()['state']['primary']['action'] == 'recover'
    ui.close();wait(lambda: ui.closed)


def test_concurrent_toggle_keeps_valid_selection(tmp_path):
    store = ready_store(tmp_path)
    ui = WebInterface(store)
    threads = [threading.Thread(target=ui.action, args=('course_toggle', {'id': '11'})) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert store.selected_courses() == ['10']
    assert not ui.action('start', ['invalid'])['ok']


def test_packaged_version_is_read_from_application_root(tmp_path, monkeypatch):
    (tmp_path / 'VERSION.txt').write_text('0.6.0\n', encoding='utf8')
    monkeypatch.setattr(bridge, 'app_root', lambda: tmp_path)
    assert WebInterface(Store(tmp_path)).snapshot()['version'] == '0.6.0'


def test_new_worker_exits_after_settings_failure_without_locking_api(tmp_path, monkeypatch):
    config = config_at(tmp_path)
    store = ready_store(tmp_path)
    release = threading.Event()
    old = FakeDog()
    new = FakeDog(release=release)
    def failed_save(*args):
        raise OSError('PRIVATE_SETTINGS_PATH')
    monkeypatch.setattr(bridge, 'save_site', failed_save)
    ui = WebInterface(store, old, base_config=config, watchdog_factory=lambda cfg: new)
    try:
        ui.action('switch_site', {'url': PRESETS[1]})
        assert new.joining.wait(1)
        assert new.stopped
        assert ui.snapshot()['state']['phase'] == 'switching'
        release.set()
        wait(lambda: not ui.switching)
        assert ui.store is store and ui.watchdog is old
        assert ui.active_site == PRESETS[0] and store.selected_courses() == ['10']
        assert 'PRIVATE_' not in json.dumps(ui.snapshot())
    finally:
        release.set()
        ui.close();wait(lambda: ui.closed)
