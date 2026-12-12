"""R36–R38: real queued exports and locks over synthetic recordings only."""
import ctypes
import errno
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Event

import pytest

from linguaflow import recording_export, storage_io
from linguaflow.core import Caption
from linguaflow.library_access import acquire_recording_lock
from linguaflow.storage_io import Directory
from tests.test_desktop_service import desktop as desktop
from tests.test_desktop_service import drain


def prepare(service):
    service._create_recording(name='恢复测试')
    service._caption(Caption(1, 0, 1, 'Preserved source', 'en'))
    service._caption(Caption(2, 1, 2, 'Preserved draft', 'en', final=False))
    service.autosave.stop()
    service.save_error = 'synthetic prior save failure'
    service.recording_lock = acquire_recording_lock(service.library.directory(service.item['id']))


@pytest.mark.p1
@pytest.mark.parametrize('mapped_temp', [False, True])
def test_disconnected_recovery_uses_physical_temp_directory(desktop, tmp_path, monkeypatch, mapped_temp):
    prepare(desktop)
    desktop.connection_lost = True
    physical = tmp_path / 'physical-temp'
    physical.mkdir()
    configured = tmp_path / 'configured-temp'
    if mapped_temp:
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(configured), str(physical)],
                                    capture_output=True, timeout=5)
            assert result.returncode == 0, result.stdout + result.stderr
        else:
            configured.symlink_to(physical, target_is_directory=True)
    else:
        configured = physical
    # The writer follows its locked path, independently of the live index.
    # Simulate the volume disappearing and optionally returning a different directory.
    folder = desktop.recording_lock.path.parent
    offline = folder.rename(tmp_path / 'offline')
    if mapped_temp:
        folder.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(configured))
    try:
        assert desktop._shutdown_save()
        backups = list(physical.glob('agentscribe-recovery-*/*.txt'))
        assert len(backups) == 1
        text = backups[0].read_text('utf-8-sig')
        assert 'Preserved source' in text and 'Preserved draft' in text
        assert not desktop.dirty and not desktop.save_error
    finally:
        if mapped_temp:
            assert not list(folder.iterdir())
            folder.rmdir()
        offline.rename(folder)
        if mapped_temp:
            assert configured.resolve() == physical.resolve()
            if os.name == 'nt':
                assert configured.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
                configured.rmdir()
            else:
                assert configured.is_symlink()
                configured.unlink()


@pytest.mark.p1
def test_disconnected_recovery_failure_keeps_unsaved_state_and_lock(desktop, tmp_path, monkeypatch):
    prepare(desktop)
    desktop.connection_lost = True
    before = desktop.dirty, desktop.save_error, desktop.recording_lock
    attempts = []
    def denied(item, captions, state=None):
        attempts.append(item['path'])
        raise PermissionError('backup storage unavailable')
    monkeypatch.setattr(recording_export, 'write_recovery', denied)
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    with pytest.raises(PermissionError, match='backup storage unavailable'):
        desktop._shutdown_save()
    assert len(attempts) == 2 and attempts[0] != attempts[1]
    assert (desktop.dirty, desktop.save_error, desktop.recording_lock) == before
    assert desktop.recording_lock.locked


@pytest.mark.p0
@pytest.mark.parametrize('recovery', [False, True])
def test_queued_export_rejects_replaced_parent(desktop, tmp_path, recovery):
    prepare(desktop)
    folder = tmp_path / 'original parent'
    folder.mkdir()
    release = Event()
    def wait(item, captions, state):
        assert release.wait(5)
        item['state'] = 'export'
    desktop.exporter.submit(wait, (100, 'blocker'), 0, {}, [])
    try:
        desktop.export(str(folder / 'result.txt'), format='txt', recovery=recovery)
        folder.rename(tmp_path / 'moved parent')
        folder.mkdir()
        target = folder / 'result.txt'
        target.write_bytes(b'non-owned result')
    finally:
        release.set()
        drain(desktop)
    assert target.read_bytes() == b'non-owned result'
    assert not list((tmp_path / 'moved parent').iterdir())
    assert desktop.export_errors and desktop.recovery_receipt is None
    assert desktop.dirty and desktop.recording_lock.locked


@pytest.mark.p0
@pytest.mark.parametrize('recovery', [False, True])
@pytest.mark.parametrize('change', ['created', 'edited', 'removed'])
def test_queued_export_respects_intervening_user_change(desktop, tmp_path, recovery, change):
    prepare(desktop)
    target = tmp_path / 'result.txt'
    if change != 'created':
        target.write_text('selected version')
    release = Event()
    desktop.exporter.submit(lambda *_: release.wait(5), (100, 'waiting'), 0, {'state': 'export'}, [])
    try:
        desktop.export(str(target), format='txt', recovery=recovery)
        if change == 'removed':
            target.unlink()
        else:
            target.write_text('saved by user while export was queued')
    finally:
        release.set()
        drain(desktop)
    assert desktop.export_errors and desktop.recovery_receipt is None
    assert desktop.dirty and desktop.recording_lock.locked
    if change == 'removed':
        assert not target.exists()
    else:
        assert target.read_text() == 'saved by user while export was queued'


@pytest.mark.p1
def test_same_destination_queue_accepts_previous_verified_export(desktop, tmp_path):
    prepare(desktop)
    target = tmp_path / 'result.txt'
    release = Event()
    desktop.exporter.submit(lambda *_: release.wait(5), (100, 'waiting'), 0, {'state': 'export'}, [])
    try:
        desktop.export(str(target), format='txt')
        desktop.export(str(target), recovery=True)
    finally:
        release.set()
        drain(desktop)
    assert not desktop.export_errors and desktop._recovery_ready()
    assert 'Preserved draft' in target.read_text('utf-8-sig')


@pytest.mark.p0
def test_export_refuses_physical_library_under_an_alias(desktop, tmp_path):
    from linguaflow.library import Library
    root = tmp_path / 'Café'
    desktop.library = Library(root)
    prepare(desktop)
    aliases = (root.with_name('Cafe\u0301'), root.with_name('CAFÉ'))
    alias = next((p for p in aliases if p.exists() and root.samefile(p)), None)
    if alias is None:
        pytest.skip('This volume distinguishes both case and Unicode spelling')
    folder = root / '材料'
    folder.mkdir()
    with pytest.raises(ValueError, match='录音库之外'):
        desktop.export(str(alias / folder.name / 'result.txt'), format='txt')
    assert not list(folder.iterdir())


@pytest.mark.p1
@pytest.mark.parametrize('alias', ['CAFÉ.txt', 'Cafe\u0301.txt'])
def test_queue_uses_filesystem_alias_semantics(desktop, tmp_path, alias):
    prepare(desktop)
    first, second = tmp_path / 'Café.txt', tmp_path / alias
    release = Event()
    desktop.exporter.submit(lambda *_: release.wait(5), (100, 'waiting'), 0, {'state': 'export'}, [])
    try:
        desktop.export(str(first), format='txt')
        desktop.export(str(second), recovery=True)
    finally:
        release.set()
        drain(desktop)
    assert not desktop.export_errors and desktop._recovery_ready()
    assert 'Preserved draft' in second.read_text('utf-8-sig')
    if not first.samefile(second):
        assert 'Preserved draft' not in first.read_text('utf-8-sig')


@pytest.mark.p1
def test_plain_export_invalidates_replaced_recovery_only(desktop, tmp_path):
    prepare(desktop)
    backup = tmp_path / 'Café.txt'
    desktop.export(str(backup), recovery=True)
    drain(desktop)
    desktop.export(str(tmp_path / 'other.txt'), format='txt')
    drain(desktop)
    assert desktop._recovery_ready()
    alias = backup.with_name('Cafe\u0301.txt')
    target = alias if alias.exists() and alias.samefile(backup) else backup
    desktop.export(str(target), format='txt')
    drain(desktop)
    assert not desktop.export_errors and 'Preserved draft' not in backup.read_text('utf-8-sig')
    assert desktop.recovery_receipt is None and not desktop._recovery_ready()
    assert desktop.dirty and desktop.recording_lock.locked


@pytest.mark.p0
def test_receipt_read_failure_restores_displaced_file(tmp_path, monkeypatch):
    target = tmp_path / 'backup.txt'
    target.write_bytes(b'previous backup')
    original = target.stat()
    def unreadable(directory, name):
        assert name == target.name and directory.stat(name).st_ino != original.st_ino
        raise OSError('receipt read failed')
    monkeypatch.setattr(recording_export, 'file_digest', unreadable)
    with pytest.raises(OSError, match='receipt read failed'):
        recording_export._write_text(target, 'new backup')
    assert target.stat().st_ino == original.st_ino and target.read_bytes() == b'previous backup'
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.p0
@pytest.mark.parametrize('read_failure', [True, False])
def test_receipt_failure_keeps_subsequent_save_and_reports_previous_file(tmp_path, monkeypatch, read_failure):
    target = tmp_path / 'backup.txt'
    target.write_bytes(b'previous backup')
    check = recording_export.check_export
    def another_save(path, receipt, **options):
        version = check(path, receipt, **options)
        target.write_bytes(b'a subsequent edit during verification')
        if read_failure:
            raise OSError('receipt read failed')
        return version
    monkeypatch.setattr(recording_export, 'check_export', another_save)
    with pytest.raises(OSError, match='保留项') as error:
        recording_export._write_text(target, 'provisional backup')
    previous, = [entry for entry in tmp_path.iterdir() if entry != target]
    assert str(previous) in str(error.value) and previous.read_bytes() == b'previous backup'
    assert target.read_bytes() == b'a subsequent edit during verification'


@pytest.mark.p0
@pytest.mark.skipif(os.name != 'nt', reason='Windows path and file-handle timestamps')
def test_windows_named_and_open_versions_agree_after_replacement(tmp_path):
    target = tmp_path / 'backup.txt'
    target.write_bytes(b'original')
    published = recording_export._write_text(target, 'replacement')
    with Directory(tmp_path) as directory, directory._movable_windows(target.name) as locked:
        assert storage_io._file_version(os.fstat(locked.fileno())) == published.version
        assert directory.file_version(target.name) == published.version


@pytest.mark.p0
@pytest.mark.skipif(os.name != 'nt', reason='Windows handle-based no-replace recovery')
def test_windows_restore_preserves_file_created_during_recovery(tmp_path, monkeypatch):
    target = tmp_path / 'result.txt'
    target.write_bytes(b'previous export')
    rename = Directory._rename_handle_exclusive
    def save_after_provisional_move(directory, name, fd):
        rename(directory, name, fd)
        if name.startswith('.agentscribe-write-'):
            with target.open('xb') as new_file:
                new_file.write(b'new user file')
    def unreadable(*_args):
        raise OSError('receipt read failed')
    monkeypatch.setattr(Directory, '_rename_handle_exclusive', save_after_provisional_move)
    monkeypatch.setattr(recording_export, 'file_digest', unreadable)
    with pytest.raises(OSError, match='保留项') as error:
        recording_export._write_text(target, 'new export')
    previous, = tmp_path.glob('.agentscribe-previous-*.tmp')
    assert str(previous) in str(error.value) and previous.read_bytes() == b'previous export'
    assert target.read_bytes() == b'new user file'


@pytest.mark.p0
@pytest.mark.skipif(os.name == 'nt', reason='POSIX filesystems with no exchange support')
def test_unsupported_exchange_keeps_old_file_and_allows_new_name(tmp_path, monkeypatch):
    original = Directory._rename_with_flags
    def no_exchange(directory, source, target, flags):
        if flags == 2:
            raise OSError(errno.ENOTSUP, 'unsupported exchange')
        return original(directory, source, target, flags)
    monkeypatch.setattr(Directory, '_rename_with_flags', no_exchange)
    target = tmp_path / 'backup.txt'
    target.write_bytes(b'previous backup')
    with pytest.raises(OSError, match='新文件名'):
        recording_export._write_text(target, 'new backup')
    assert target.read_bytes() == b'previous backup' and list(tmp_path.iterdir()) == [target]
    fresh = tmp_path / 'another.txt'
    recording_export.check_export(fresh, recording_export._write_text(fresh, 'new backup'))


@pytest.mark.p0
@pytest.mark.parametrize('recovery', [False, True])
def test_queued_export_cannot_follow_new_mapping_into_library(desktop, tmp_path, recovery):
    prepare(desktop)
    folder = tmp_path / 'selected export folder'
    folder.mkdir()
    source = desktop.library.directory(desktop.item['id'])
    original = source / 'result.txt'
    original.write_bytes(b'original recording material')
    release = Event()
    def wait(item, captions, state):
        assert release.wait(5)
        item['state'] = 'export'
    desktop.exporter.submit(wait, (100, 'blocker'), 0, {}, [])
    try:
        desktop.export(str(folder / original.name), format='txt', recovery=recovery)
        folder.rename(tmp_path / 'moved export folder')
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(folder), str(source)],
                                    capture_output=True, timeout=5)
            assert result.returncode == 0, result.stdout + result.stderr
        else:
            folder.symlink_to(source, target_is_directory=True)
    finally:
        release.set()
        drain(desktop)
    assert original.read_bytes() == b'original recording material'
    assert desktop.export_errors and desktop.recovery_receipt is None
    assert desktop.dirty and desktop.recording_lock.locked


@pytest.mark.p0
@pytest.mark.parametrize('recovery', [False, True])
def test_temp_replacement_before_verification_preserves_existing_export(desktop, tmp_path, monkeypatch, recovery):
    prepare(desktop)
    target = tmp_path / 'export.txt'
    target.write_bytes(b'previous export')
    sync = os.fsync
    replacements = []
    def replace_written(fd):
        sync(fd)
        temporary = next(tmp_path.glob('.agentscribe-write-*.tmp'))
        # Windows may deny renaming an open writer. Mutation before publication
        # is also exercised below after the stream has closed.
        replacements.append(temporary)
    original = Directory.stat
    def substitute(directory, name):
        if str(name).startswith('.agentscribe-write-') and replacements:
            temporary = replacements.pop()
            temporary.rename(tmp_path / 'owned-preserved.tmp')
            temporary.write_bytes(b'non-owned replacement')
        return original(directory, name)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'fsync', replace_written)
        patch.setattr(Directory, 'stat', substitute)
        desktop.export(str(target), format='txt', recovery=recovery)
        drain(desktop)
    assert target.read_bytes() == b'previous export'
    assert desktop.export_errors and desktop.recovery_receipt is None
    if os.name == 'nt':
        assert not list(tmp_path.glob('.agentscribe-write-*.tmp'))
        assert not (tmp_path / 'owned-preserved.tmp').exists()
    else:
        assert next(tmp_path.glob('.agentscribe-write-*.tmp')).read_bytes() == b'non-owned replacement'
        assert b'Preserved source' in (tmp_path / 'owned-preserved.tmp').read_bytes()


@pytest.mark.p0
@pytest.mark.parametrize('fail_publish', [False, True])
def test_export_cleanup_keeps_non_owned_replacement(tmp_path, monkeypatch, fail_publish):
    target = tmp_path / 'export.txt'
    target.write_bytes(b'previous export')
    publish = Directory.publish
    remove = storage_io.remove_owned
    replaced = []
    def fail(directory, source, destination, fd, **kwargs):
        if fail_publish:
            raise OSError('publication failed')
        return publish(directory, source, destination, fd, **kwargs)
    def race(directory, name, *args, **kwargs):
        temporary = directory.path / name
        if temporary.exists():
            temporary.rename(tmp_path / 'owned-preserved.tmp')
        temporary.write_bytes(b'non-owned replacement')
        replaced.append(temporary)
        return remove(directory, name, *args, **kwargs)
    monkeypatch.setattr(Directory, 'publish', fail)
    monkeypatch.setattr(storage_io, 'remove_owned', race)
    if fail_publish:
        with pytest.raises(OSError, match='publication failed'):
            recording_export._write_text(target, 'new export')
        assert target.read_bytes() == b'previous export'
    else:
        receipt = recording_export._write_text(target, 'new export')
        recording_export.check_export(target, receipt)
    assert replaced[0].read_bytes() == b'non-owned replacement'


@pytest.mark.p0
def test_publication_boundary_substitution_cannot_authorize_recovery_close(desktop, tmp_path, monkeypatch):
    prepare(desktop)
    target = tmp_path / 'backup.txt'
    target.write_bytes(b'previous backup')
    publish = Directory.publish
    def race(directory, source, destination, fd, **kwargs):
        if destination == target.name:
            path = directory.path / source
            path.rename(tmp_path / 'owned-preserved.tmp')
            path.write_bytes(b'foreign publication')
        return publish(directory, source, destination, fd, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Directory, 'publish', race)
        desktop.export(str(target), recovery=True)
        drain(desktop)
    assert desktop.export_errors and desktop.recovery_receipt is None
    with pytest.raises(ValueError, match='内容已变化'):
        desktop.close_recovered()
    assert desktop.dirty and desktop.recording_lock.locked
    assert target.read_bytes() == b'previous backup'
    if os.name != 'nt':
        assert b'Preserved draft' in (tmp_path / 'owned-preserved.tmp').read_bytes()


@pytest.mark.p1
@pytest.mark.parametrize('blocked', [False, True])
def test_recovery_close_unlock_failure_retains_state_and_allows_retry(desktop, tmp_path, monkeypatch, blocked):
    prepare(desktop)
    target = tmp_path / 'backup.txt'
    desktop.export(str(target), recovery=True)
    drain(desktop)
    if blocked:
        lock = desktop.recording_lock
        state = desktop.dirty, desktop.save_error, desktop.recovery_receipt
        if os.name == 'nt':
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                          ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            kernel.CreateFileW.restype = ctypes.c_void_p
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel.CreateFileW(str(lock.path), 0x80000000, 3, None, 3, 0x80, None)
            assert handle != ctypes.c_void_p(-1).value, ctypes.get_last_error()
            try:
                with pytest.raises(PermissionError):
                    desktop.close_recovered()
            finally:
                kernel.CloseHandle(handle)
        else:
            unlink = Path.unlink
            def denied(path, *args, **kwargs):
                if path == lock.path:
                    raise PermissionError('synthetic unlink denial')
                return unlink(path, *args, **kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(Path, 'unlink', denied)
                with pytest.raises(PermissionError):
                    desktop.close_recovered()
        assert (desktop.dirty, desktop.save_error, desktop.recovery_receipt) == state
        assert desktop.item is not None and lock.locked and desktop._recovery_ready()
    desktop.close_recovered()
    assert desktop.item is None and desktop.recording_lock is None and not desktop.dirty
    assert 'Preserved draft' in target.read_text('utf-8-sig')


@pytest.mark.p1
@pytest.mark.parametrize('exception_type', [OSError, MemoryError])
def test_receipt_digest_failure_reports_error_and_drains_queue(desktop, tmp_path, monkeypatch, exception_type):
    prepare(desktop)
    first, second = tmp_path / 'first.txt', tmp_path / 'second.txt'
    digest = recording_export.file_digest
    def fail(directory, name):
        if name == first.name:
            raise exception_type('injected receipt read failure')
        return digest(directory, name)
    with monkeypatch.context() as patch:
        patch.setattr(recording_export, 'file_digest', fail)
        desktop.export(str(first), recovery=True)
        desktop.export(str(second), format='txt')
        assert desktop.exporter.flush(3000)
    assert first.exists() and second.exists() and not desktop.exporter.busy, desktop.export_errors
    assert desktop.export_errors and desktop.recovery_receipt is None
    assert desktop.dirty and desktop.recording_lock.locked


@pytest.mark.p1
def test_completion_listener_failure_reports_error_and_drains_queue(desktop, tmp_path, monkeypatch):
    prepare(desktop)
    errors, events = [], []
    desktop.output.connect(events.append)
    monkeypatch.setattr(sys, 'excepthook', lambda kind, value, tb: errors.append(kind))
    first, second = tmp_path / 'first.txt', tmp_path / 'second.txt'
    def fail(snapshot, state, error):
        if snapshot.item['path'] == str(first):
            raise MemoryError('listener failed')
    desktop.exporter.completed.connect(fail)
    desktop.export(str(first), recovery=True)
    desktop.export(str(second), format='txt')
    assert desktop.exporter.flush(3000)
    assert first.exists() and second.exists() and errors == [MemoryError], desktop.export_errors
    assert desktop.export_errors and desktop.recovery_receipt is None
    assert any(event.get('event') == 'notice' and event['data'].get('error') for event in events)
    assert desktop.dirty and desktop.recording_lock.locked


@pytest.mark.p0
def test_backup_receipt_rejects_identical_content_in_replaced_file(desktop, tmp_path):
    prepare(desktop)
    target = tmp_path / 'backup.txt'
    desktop.export(str(target), recovery=True)
    drain(desktop)
    content = target.read_bytes()
    target.rename(tmp_path / 'original.txt')
    target.write_bytes(content)
    with pytest.raises(ValueError, match='备份已被修改'):
        desktop.close_recovered()
    assert desktop.dirty and desktop.recording_lock.locked


@pytest.mark.p1
def test_receipt_validation_never_reads_whole_file(desktop, tmp_path, monkeypatch):
    prepare(desktop)
    target = tmp_path / 'backup.txt'
    def forbidden(*args, **kwargs):
        raise AssertionError('whole-file receipt read')
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'read_bytes', forbidden)
        desktop.export(str(target), recovery=True)
        drain(desktop)
        assert not desktop.export_errors and desktop._recovery_ready()
        desktop.close_recovered()
    assert desktop.item is None and 'Preserved draft' in target.read_text('utf-8-sig')


@pytest.mark.p0
def test_directory_replacement_after_open_cannot_redirect_write(tmp_path, monkeypatch):
    folder = tmp_path / 'selected folder'
    folder.mkdir()
    target = folder / 'backup.txt'
    original = Directory.create_temporary
    attempted = []
    def race(directory, name):
        if directory.path == folder and not attempted:
            attempted.append(True)
            folder.rename(tmp_path / 'moved folder')
            folder.mkdir()
            target.write_bytes(b'other directory content')
        return original(directory, name)
    monkeypatch.setattr(Directory, 'create_temporary', race)
    with pytest.raises(OSError):
        recording_export._write_text(target, 'owned content')
    assert attempted
    if os.name == 'nt':
        # Native held directory handle denies the move before it takes effect.
        assert not (tmp_path / 'moved folder').exists() and not target.exists()
    else:
        assert target.read_bytes() == b'other directory content'


@pytest.mark.p1
def test_save_completion_failure_retains_unsaved_state(desktop, monkeypatch):
    prepare(desktop)
    errors = []
    monkeypatch.setattr(sys, 'excepthook', lambda kind, value, tb: errors.append(kind))
    def fail(snapshot, state, error):
        raise MemoryError('completion observer failed')
    desktop.saver.completed.connect(fail)
    desktop._save('complete')
    assert desktop.saver.flush(3000)
    assert desktop.dirty and desktop.save_error and desktop.recording_lock.locked
    assert errors == [MemoryError]
    desktop.saver.completed.disconnect(fail)
    desktop.retry_save()
    drain(desktop)
    assert not desktop.dirty and not desktop.save_error and desktop.recording_lock is None
