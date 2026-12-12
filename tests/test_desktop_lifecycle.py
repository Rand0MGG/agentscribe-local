"""Fault injection for owner cleanup, plus real JSONL shutdown on synthetic data."""
import json
import os
import subprocess
import sys
import time
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from linguaflow.core import Caption
from linguaflow.events import Dispatcher
from linguaflow.library_access import acquire_recording_lock
from tests.test_desktop_service import desktop as desktop
from tests.test_desktop_service import drain


def fail_start(self):
    raise RuntimeError('cannot start thread')


@pytest.mark.p1
def test_migration_start_failure_releases_all_locks_and_can_retry(desktop, tmp_path, monkeypatch):
    desktop._create_recording(name='migration')
    previous = desktop.library.root
    target = tmp_path / 'target'
    with monkeypatch.context() as patch:
        patch.setattr(Thread, 'start', fail_start)
        with pytest.raises(OSError, match='启动迁移'):
            desktop.migrate_library(str(target))
    assert not desktop.migration.busy and not desktop.migration_locks
    assert not list(previous.rglob('*.lock'))
    assert desktop.library.root == previous
    desktop.new_recording()
    desktop.migrate_library(str(target))
    drain(desktop)
    assert desktop.library.root == target


@pytest.mark.p1
def test_cleanup_start_failure_after_adoption_leaves_both_copies(desktop, tmp_path, monkeypatch):
    desktop._create_recording(name='migration')
    original = desktop.library.directory(desktop.item['id']) / 'session.json'
    before = original.read_bytes()
    target = tmp_path / 'target'
    events = []
    desktop.output.connect(events.append)
    desktop.library_workflow.adopted.connect(lambda _: monkeypatch.setattr(Thread, 'start', fail_start))
    desktop.migrate_library(str(target))
    drain(desktop)
    assert desktop.library.root == target and desktop.prefs.value('library_directory') == str(target)
    assert not desktop.migration.busy and not desktop.migration_locks
    assert original.read_bytes() == before == (desktop.library.directory(desktop.item['id']) / 'session.json').read_bytes()
    assert any('旧文件和迁移记录仍保留' in row['data']['text'] for row in events if row.get('event') == 'notice')


@pytest.mark.p1
def test_inventory_and_api_start_failure_reply_and_allow_retry(desktop, monkeypatch):
    events = []
    desktop.output.connect(events.append)
    monkeypatch.setattr('linguaflow.model_inventory.inventory', lambda _: ['fixture'])
    with monkeypatch.context() as patch:
        patch.setattr(Thread, 'start', fail_start)
        desktop.model_inventory()
        desktop.dispatch(dict(id=71, version=1, method='api.list'))
    assert not desktop.activity_snapshot().checks
    assert not desktop.tasks and not desktop.task_callbacks and not desktop.api_queue
    assert next(row for row in events if row.get('id') == 71)['error']['kind'] == 'RuntimeError'
    assert any(row['data'].get('error') for row in events if row.get('event') == 'inventory')
    desktop.model_inventory()
    drain(desktop)
    assert any(row['data'].get('result') == ['fixture'] for row in events if row.get('event') == 'inventory')


@pytest.mark.p1
def test_model_check_start_failure_preserves_assets_and_allows_retry(desktop, monkeypatch):
    desktop.missing_assets = ['fixture']
    events = []
    desktop.output.connect(events.append)
    with monkeypatch.context() as patch:
        patch.setattr(Thread, 'start', fail_start)
        desktop.check_models()
        desktop.cancel_model_check()
    assert desktop.asset_check is None and not desktop.activity_snapshot().checks
    assert desktop.missing_assets == ['fixture']
    assert any(row['data'].get('error') for row in events if row.get('event') == 'model-check')
    monkeypatch.setattr('linguaflow.ui_checks.BackgroundCheck.run', lambda check: setattr(check, 'value', []))
    desktop.check_models()
    deadline = time.monotonic() + 5
    while desktop.asset_check:
        Dispatcher.instance().process(.01)
        assert time.monotonic() < deadline
    assert desktop.missing_assets == []


@pytest.mark.p1
@pytest.mark.parametrize('release_runtime', [True, False])
def test_model_prepare_start_failure_releases_worker_or_callback(desktop, monkeypatch, release_runtime):
    runtime = desktop.runtime = SimpleNamespace(close=Mock()) if release_runtime else None
    with monkeypatch.context() as patch:
        patch.setattr(Thread, 'start', fail_start)
        desktop.prepare()
    assert desktop.runtime is runtime and not desktop.activity_snapshot().preparation
    assert not desktop.task_callbacks and not desktop.activity_snapshot().checks
    assert desktop.preparation_recovery == '重试'
    desktop.new_recording()
    desktop.runtime = None


@pytest.mark.p1
def test_update_start_failure_clears_fence_without_installing(desktop, monkeypatch):
    events = []
    desktop.native_updater.event.connect(events.append)
    install = Mock()
    monkeypatch.setattr(desktop.native_updater, 'install', install)
    with monkeypatch.context() as patch:
        patch.setattr(Thread, 'start', fail_start)
        desktop.update_workflow.try_install()
    assert events[-1]['stage'] == 'error'
    assert not desktop.update_fenced and not desktop.update_workflow.fenced
    assert not desktop.native_updater.pending and desktop.native_updater.shutdown_job is None
    desktop.new_recording()
    desktop.update_workflow.try_install()
    deadline = time.monotonic() + 5
    while desktop.native_updater.shutdown_job is not None:
        Dispatcher.instance().process(.01)
        assert time.monotonic() < deadline
    install.assert_called_once_with()
    desktop.update_workflow.cancel_wait()


@pytest.mark.p1
def test_shutdown_runtime_thread_failure_can_retry(desktop, monkeypatch):
    runtime = desktop.runtime = SimpleNamespace(close=Mock())
    monkeypatch.setattr(Dispatcher.instance(), 'quit', Mock())
    with monkeypatch.context() as patch:
        patch.setattr(Thread, 'start', fail_start)
        desktop.closing = True
        desktop._continue_close()
    assert not desktop.closing and desktop.shutdown.release_job is None
    assert desktop.runtime is runtime
    desktop.closing = True
    desktop._continue_close()
    drain(desktop)
    assert desktop.runtime is None
    runtime.close.assert_called_once_with()


@pytest.mark.p1
def test_final_unlock_failure_after_save_allows_connected_retry(desktop, monkeypatch):
    other = desktop.library.create('inbox', {}, 'other')
    other_path = desktop.library.directory(other['id'])
    desktop._create_recording(name='close')
    desktop._caption(Caption(1, 0, 1, 'must be durable', 'en'))
    lock = desktop.recording_lock = acquire_recording_lock(desktop.library.directory(desktop.item['id']))
    events = []
    desktop.output.connect(events.append)
    monkeypatch.setattr(Dispatcher.instance(), 'quit', Mock())
    with monkeypatch.context() as patch:
        patch.setattr(lock, 'unlock', Mock(side_effect=PermissionError('denied')))
        desktop.close()
        Dispatcher.instance().process()
        drain(desktop)
        with pytest.raises(ValueError, match='录音锁'):
            desktop.new_recording()
        with pytest.raises(ValueError, match='录音锁'):
            desktop.rename(other['id'], 'renamed')
        assert other_path.is_dir() and not other_path.with_name('renamed').exists()
    assert not desktop.closing and not desktop.shutdown.timer.isActive()
    assert lock.locked and lock.path.exists() and desktop.recording_lock is lock
    assert any('录音锁' in row['data']['text'] for row in events if row.get('event') == 'notice')
    assert not any(row.get('event') == 'closed' for row in events)
    assert desktop.library.load(desktop.item)[1][0].source == 'must be durable'
    desktop.close()
    Dispatcher.instance().process()
    assert not lock.locked and not lock.path.exists()
    assert any(row.get('event') == 'closed' for row in events)


@pytest.mark.p1
@pytest.mark.parametrize('failures', [1, 10])
def test_eof_unlock_failure_retries_then_exits_with_explicit_result(tmp_path, failures):
    script = '''
import os
from linguaflow import desktop_service as service
from linguaflow.core import Caption
from linguaflow.library_access import acquire_recording_lock
class Backend(service.DesktopService):
    def __init__(self, **options):
        super().__init__(**options)
        self._create_recording(name="EOF")
        self._caption(Caption(1, 0, 1, "durable after EOF", "en"))
        lock = self.recording_lock = acquire_recording_lock(self.library.directory(self.item["id"]))
        release = lock.unlock
        retries = int(os.environ["UNLOCK_FAILURES"])
        def unlock():
            nonlocal retries
            if retries:
                retries -= 1
                raise PermissionError("denied")
            release()
        lock.unlock = unlock
service.DesktopService = Backend
raise SystemExit(service.main())
'''
    root = tmp_path / 'library'
    result = subprocess.run([sys.executable, '-u', '-c', script, '--no-audio', '--library', str(root),
                             '--preferences', str(tmp_path / 'prefs.ini')],
                            input='', text=True, encoding='utf-8', capture_output=True, timeout=15,
                            env={**os.environ, 'PYTHONUTF8': '1', 'UNLOCK_FAILURES': str(failures),
                                 'AGENTSCRIBE_LOG_DIR': str(tmp_path / 'logs')})
    assert result.returncode == (0 if failures == 1 else 1), result.stderr
    frames = [json.loads(line) for line in result.stdout.splitlines()]
    assert any(row.get('event') == 'closed' for row in frames) == (failures == 1)
    if failures > 1:
        assert any('录音锁' in row['data']['text'] for row in frames if row.get('event') == 'notice')
    recording = next(root.rglob('session.json'))
    assert json.loads(recording.read_bytes())['captions'][0]['source'] == 'durable after EOF'
    # A subsequent process can reclaim a persistent lock only after its owner exits.
    acquire_recording_lock(recording.parent).unlock()
