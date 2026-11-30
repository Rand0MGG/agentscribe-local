"""Production backend must operate with Qt imports rejected, not merely unused UI."""
import json
import os
import subprocess
import sys
import threading
from dataclasses import asdict
from pathlib import Path
from queue import Queue

import pytest

from linguaflow.events import Dispatcher, Owner, Signal, Timer, Worker
from linguaflow.file_lock import FileLock
from linguaflow.settings_store import SettingsStore


@pytest.mark.p1
def test_first_wav_open_with_idle_stdin_and_clean_shutdown(tmp_path):
    """Keep IPC input open and idle: communicate(input=...) hides import hangs."""
    import wave

    from linguaflow.core import Settings
    from linguaflow.library import Library

    library = Library(tmp_path / '录音')
    item = library.create(library.ensure_default_folder()['id'], asdict(Settings('preview')), '首次打开')
    library.save(item, [], 'complete')
    audio = library.directory(item['id']) / '录音.wav'
    with wave.open(str(audio), 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        stream.writeframes(bytes(64000))
    original = audio.read_bytes()
    frames = Queue()
    with (tmp_path / 'stderr.txt').open('w+', encoding='utf-8') as errors:
        process = subprocess.Popen(
            [sys.executable, '-u', '-m', 'linguaflow.desktop_service', '--no-audio',
             '--library', str(library.root), '--preferences', str(tmp_path / 'prefs.json')],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
            text=True, encoding='utf-8', env={**os.environ, 'PYTHONUTF8': '1',
                'AGENTSCRIBE_LOG_DIR': str(tmp_path / 'logs')})
        def read_frames():
            for line in process.stdout:
                frames.put(line)
        reader = threading.Thread(target=read_frames, daemon=True)
        reader.start()

        def receive(predicate):
            import time
            from queue import Empty
            deadline = time.monotonic() + 15
            while True:
                try:
                    row = json.loads(frames.get(timeout=max(.001, deadline - time.monotonic())))
                except Empty:
                    errors.flush()
                    errors.seek(0)
                    pytest.fail('Backend response timed out with stdin open: ' + errors.read())
                if predicate(row):
                    return row

        def send(request_id, method, **params):
            process.stdin.write(json.dumps(dict(version=1, id=request_id, method=method, params=params)) + '\n')
            process.stdin.flush()

        try:
            receive(lambda row: row.get('event') == 'ready')
            send(1, 'recording.open', identifier=item['id'])
            opened = receive(lambda row: row.get('id') == 1)
            assert 'error' not in opened, opened
            assert opened['result']['playback']['duration'] == 2000
            assert opened['result']['playback']['supports_gain']
            send(2, 'app.close')
            receive(lambda row: row.get('event') == 'closed')
            process.stdin.close()
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            if not process.stdin.closed:
                process.stdin.close()
            reader.join(timeout=5)
            process.stdout.close()
        assert not reader.is_alive()
        assert audio.read_bytes() == original


@pytest.mark.p1
def test_backend_bootstrap_settings_library_and_exit_without_qt(tmp_path):
    program = r'''
import importlib.abc, json, sys, time
from pathlib import Path
class RejectQt(importlib.abc.MetaPathFinder):
 def find_spec(self, fullname, path=None, target=None):
  if fullname.startswith(('PySide6','shiboken6')): raise AssertionError('Qt import: '+fullname)
sys.meta_path.insert(0,RejectQt())
from linguaflow.events import Dispatcher
from linguaflow.settings_store import SettingsStore
from linguaflow.desktop_service import DesktopService
app=Dispatcher();root=Path(sys.argv[1])
s=DesktopService(library_root=root/'library',prefs=SettingsStore(root/'preferences.json',1),no_audio=True)
events=[];s.output.connect(events.append)
assert s.bootstrap()['no_audio']
s.prefs.setValue('target','简体中文');assert s.prefs.status()==0
s.close();deadline=time.monotonic()+10
while not any(e.get('event')=='closed' for e in events):
 app.process(.01)
 assert time.monotonic()<deadline
assert not any(n.startswith(('PySide6','shiboken6')) for n in sys.modules)
print('qt-free')
'''
    result = subprocess.run([sys.executable, '-c', program, str(tmp_path)], capture_output=True,
                            text=True, timeout=20, env={**os.environ, 'AGENTSCRIBE_LOG_DIR': str(tmp_path/'logs')})
    assert result.returncode == 0, result.stderr
    assert 'qt-free' in result.stdout


@pytest.mark.p1
def test_worker_results_are_ordered_on_owner_and_disposed_callbacks_cancel():
    app = Dispatcher()
    calls = []
    class Task(Worker):
        result = Signal(int)
        def run(self):
            for value in range(3):
                self.result.emit(value)
    parent = Owner()
    worker = Task(parent)
    worker.result.connect(lambda value: calls.append((value, threading.get_ident())))
    worker.start()
    assert worker.wait(1000)
    assert calls == []
    app.process()
    assert calls == [(value, app.owner) for value in range(3)]
    timer = Timer(parent)
    timer.timeout.connect(lambda: calls.append('unexpected'))
    timer.start(1)
    timer.dispose()
    worker.dispose()
    assert parent.children == []
    app.process(.02)
    assert len(calls) == 3


@pytest.mark.p0
def test_preferences_migrate_and_merge_without_replacing_old_file(tmp_path):
    old = tmp_path/'prefs.ini'
    old.write_text('[General]\ntarget=简体中文\ntranslate=false\ngeometry=@ByteArray(\\x1\\x2\\0)\npath=C:\\\\recordings\\\\课程\n', encoding='utf-8')
    original = old.read_bytes()
    one = SettingsStore(old, 1)
    two = SettingsStore(old, 1)
    assert one.value('geometry') == b'\x01\x02\x00'
    assert one.value('translate', type=bool) is False
    assert one.value('path') == 'C:\\recordings\\课程'
    one.setValue('target', 'English')
    one.setValue('new', 1)
    two.setValue('other', 2)
    fresh = SettingsStore(old, 1)
    assert fresh.value('new') == 1 and fresh.value('other') == 2
    assert fresh.value('target') == 'English' and old.read_bytes() == original
    fresh.remove('target')
    assert not SettingsStore(old, 1).contains('target')


@pytest.mark.p0
def test_failed_preference_commit_retains_original_and_pending_changes(tmp_path, monkeypatch):
    settings = SettingsStore(tmp_path/'settings.json', 1)
    settings.setValue('saved', 1)
    before = settings.path.read_bytes()
    replace = os.replace
    monkeypatch.setattr(os, 'replace', lambda *_, **kwargs: (_ for _ in ()).throw(OSError('full disk')))
    settings.setValue('saved', 2)
    assert settings.status() == SettingsStore.Status.AccessError
    assert settings.path.read_bytes() == before
    monkeypatch.setattr(os, 'replace', replace)
    settings.sync()
    assert SettingsStore(settings.path, 1).value('saved') == 2


@pytest.mark.p0
def test_live_legacy_lock_and_concurrent_stale_reclaim(tmp_path):
    import socket
    lock_path = tmp_path/'.recording.lock'
    lock_path.write_text(f'{os.getpid()}\npython\n{socket.gethostname()}\n')
    assert not FileLock(lock_path).tryLock()
    lock_path.write_text(f'999999999\npython\n{socket.gethostname()}\n')
    program = '''
import sys,time
from pathlib import Path
from linguaflow.file_lock import FileLock
lock=FileLock(sys.argv[1])
if lock.tryLock(1000):
 path=Path(sys.argv[2])
 with path.open('x'): time.sleep(.03)
 path.unlink();lock.unlock()
else: raise RuntimeError('lock timeout')
'''
    jobs = [subprocess.Popen([sys.executable, '-c', program, str(lock_path), str(tmp_path/'owned')],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(6)]
    for job in jobs:
        _, error = job.communicate(timeout=5)
        assert job.returncode == 0, error
    assert not lock_path.exists()


@pytest.mark.p0
@pytest.mark.parametrize('release_during_wait', [False, True])
def test_unlock_serializes_with_concurrent_owner_inspection(tmp_path, release_during_wait):
    lock_path = tmp_path / '.recording.lock'
    lock = FileLock(lock_path)
    assert lock.tryLock()
    program = '''
import sys
from linguaflow.file_lock import FileLock
lock = FileLock(sys.argv[1])
with lock._guard(), lock.path.open('rb') as stream:
 print('reading', flush=True)
 sys.stdin.readline()
'''
    reader = subprocess.Popen([sys.executable, '-c', program, str(lock_path)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = Queue()
    threading.Thread(target=lambda: ready.put(reader.stdout.readline()), daemon=True).start()
    errors = []
    started, finished = threading.Event(), threading.Event()
    def release_owner():
        started.set()
        try:
            lock.unlock()
        except OSError as exc:
            errors.append(exc)
        finally:
            finished.set()
    worker = threading.Thread(target=release_owner)
    try:
        assert ready.get(timeout=5).strip() == 'reading'
        worker.start()
        assert started.wait(1)
        # A reader briefly owns the same guard. Unlock must wait for it rather
        # than race its open Windows handle or remove its POSIX path early.
        assert not finished.wait(.02)
        if not release_during_wait:
            assert finished.wait(2)
            assert len(errors) == 1 and lock.locked and lock_path.exists()
    finally:
        _, stderr = reader.communicate(input='release\n', timeout=5)
        if worker.ident is not None:
            worker.join(2)
    assert reader.returncode == 0, stderr
    assert finished.is_set()
    if release_during_wait:
        assert not errors, errors
    else:
        lock.unlock()
    assert not lock.locked and not lock_path.exists()


@pytest.mark.p2
def test_packaged_source_inventory_excludes_all_qt_imports():
    import ast

    from scripts.packaging_common import LEGACY_QT_FILES
    root = Path(__file__).resolve().parents[1]
    found = []
    for path in (root/'linguaflow').rglob('*.py'):
        if path.relative_to(root).as_posix() in LEGACY_QT_FILES:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Import):
                found.extend((path, x.name) for x in node.names if x.name.startswith(('PySide6', 'shiboken6')))
            elif isinstance(node, ast.ImportFrom) and (node.module or '').startswith(('PySide6', 'shiboken6')):
                found.append((path,node.module))
    assert not found
    for platform in ('macos','windows'):
        lock = (root/'packaging'/platform/'desktop.lock').read_text().lower()
        assert 'pyside6' not in lock and 'shiboken6' not in lock
    assert 'marked' in json.loads((root/'desktop/package.json').read_text())['dependencies']


@pytest.mark.p1
def test_native_cocoa_dispatches_timer_without_qt(tmp_path):
    import pytest
    if sys.platform != 'darwin':
        pytest.skip('Cocoa owner event loop is macOS only')
    source = '''
import sys
from linguaflow.events import Dispatcher
from linguaflow.native_dispatch import cocoa_pump
from Foundation import NSTimer
app=Dispatcher();app.native_pump=cocoa_pump();fired=[]
def completed(_):
 fired.append(True);app.quit()
timer=NSTimer.scheduledTimerWithTimeInterval_repeats_block_(.02,False,completed)
app.exec()
assert fired == [True]
assert not any(n.startswith('PySide6') for n in sys.modules)
'''
    result = subprocess.run([sys.executable,'-c',source],capture_output=True,text=True,timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.p2
def test_legacy_windows_registry_geometry_codec_preserves_embedded_nuls():
    geometry = bytes.fromhex('01d9d0cb00030000') + bytes(40)
    registry = ('@ByteArray(' + geometry.decode('latin1') + ')').encode('utf-16-le')
    assert SettingsStore._qt_value(registry.decode('utf-16-le')) == geometry
    assert SettingsStore._qt_value('@@plain') == '@plain'
    assert SettingsStore._qt_value('@String(a\0b)') == 'a\0b'


@pytest.mark.p1
def test_qt_free_native_update_probe_uses_real_backend(tmp_path):
    from scripts.update_probe_host import HOST_IMPORTS
    program = 'import sys\n' + HOST_IMPORTS + '''
from pathlib import Path
root=Path(sys.argv[1]);app=QApplication([])
prefs=QSettings(root/'prefs.json',1)
w=Window(discover=False,prefs=prefs,library_root=root/'library')
from linguaflow.recording_state import RecordingState
w.set_recording_state(RecordingState.LISTENING)
assert w.update_activity_snapshot().recording
w.set_recording_state(RecordingState.IDLE)
assert not w.update_activity_snapshot().recording
w.close();app.exec()
assert not any(n.startswith('PySide6') for n in sys.modules)
'''
    result = subprocess.run([sys.executable,'-c',program,str(tmp_path)],capture_output=True,text=True,timeout=15,
                            env={**os.environ,'AGENTSCRIBE_LOG_DIR':str(tmp_path/'logs')})
    assert result.returncode == 0, result.stderr


@pytest.mark.p0
def test_lock_write_failure_releases_only_own_lock_and_reports_io(tmp_path, monkeypatch):
    from linguaflow.library_access import acquire_library_migration_lock
    path = tmp_path / '.library-migration.lock'
    with monkeypatch.context() as patch:
        def fail(_):
            raise OSError('disk full')
        patch.setattr(os, 'fsync', fail)
        with pytest.raises(OSError, match='disk full'):
            acquire_library_migration_lock(tmp_path)
    assert not path.exists()
    lock = acquire_library_migration_lock(tmp_path)
    try:
        original = path.read_bytes()
        with pytest.raises(ValueError, match='其他窗口'):
            acquire_library_migration_lock(tmp_path)
        assert path.read_bytes() == original
    finally:
        lock.unlock()


@pytest.mark.p0
def test_invalid_preferences_recovery_preserves_bytes_on_error_or_concurrent_edit(tmp_path, monkeypatch):
    from linguaflow import storage_io
    from linguaflow.settings_store import InvalidPreferences
    path = tmp_path / 'prefs.json'
    path.write_bytes(b'{bad')
    with pytest.raises(InvalidPreferences) as caught:
        SettingsStore(path, 1)
    write = storage_io.atomic_write

    def fail_backup(target, *args, **kwargs):
        if target.suffix == '.bak':
            raise OSError('disk full')
        return write(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(storage_io, 'atomic_write', fail_backup)
        with pytest.raises(OSError, match='disk full'):
            caught.value.recover(tmp_path)
    assert path.read_bytes() == b'{bad'
    path.write_bytes(b'{"custom":"repaired"}')
    with pytest.raises(ValueError, match='已变化'):
        caught.value.recover(tmp_path)
    assert path.read_bytes() == b'{"custom":"repaired"}' and not list(tmp_path.glob('*.bak'))


@pytest.mark.p0
def test_lock_initialization_failure_preserves_replacement_owner(tmp_path, monkeypatch):
    path = tmp_path / '.library-migration.lock'
    original_open = Path.open
    other = tmp_path / 'another-owner'
    other.write_bytes(b'other owner')

    class ReplaceOnClose:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self.stream

        def __exit__(self, *_):
            self.stream.close()
            os.replace(other, path)
            raise OSError('late write failure')

    def replace_on_close(target, mode='r', *args, **kwargs):
        stream = original_open(target, mode, *args, **kwargs)
        return ReplaceOnClose(stream) if target == path and mode == 'xb' else stream

    monkeypatch.setattr(Path, 'open', replace_on_close)
    with pytest.raises(OSError, match='late write failure'):
        FileLock(path).tryLock()
    assert path.read_bytes() == b'other owner'
