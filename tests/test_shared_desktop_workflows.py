"""Migration regressions through actual services; isolated data, no native audio."""
import time
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from linguaflow.core import Caption
from linguaflow.events import Dispatcher as QCoreApplication
from linguaflow.knowledge.client import KnowledgeClient
from linguaflow.knowledge.lifecycle import cancel_task
from linguaflow.knowledge.session import read_manifest, write_manifest
from linguaflow.recording_state import RecordingState
from linguaflow.recording_workflow import completion_state
from linguaflow.update_workflow import UpdateActivity
from tests.test_desktop_service import desktop as desktop
from tests.test_desktop_service import drain


@pytest.mark.p1
def test_unacknowledged_source_switch_does_not_mute_next_level(desktop):
    from threading import Event

    desktop._create_recording(name='one')
    desktop.session = SimpleNamespace(stop=lambda: None, deleteLater=lambda: None)
    desktop.state = RecordingState.PAUSED
    desktop.pending_source_revision = 1
    desktop.stop()
    desktop._finished(desktop.session)
    drain(desktop)
    assert desktop.pending_source_revision is None
    desktop.new_recording()
    desktop._create_recording(name='two')
    events = []
    desktop.output.connect(events.append)
    desktop.session = SimpleNamespace(model_ready=Event())
    desktop.state = RecordingState.STARTING
    try:
        desktop._source_changed(0)
        desktop._level(.75)
        assert desktop.state == RecordingState.LISTENING
        assert desktop.snapshot()['capture']['volume_label'] != '正在切换…'
        assert events[-1]['event'] == 'level' and events[-1]['data'] == .75
    finally:
        desktop.session = None
        desktop.state = RecordingState.IDLE


@pytest.mark.p0
def test_recording_save_follows_lock_after_index_selects_duplicate(desktop):
    from shutil import copytree, ignore_patterns

    from linguaflow.library_access import acquire_recording_lock

    library = desktop.library
    other = library.create('inbox', {}, 'other')
    desktop._create_recording(name='Z')
    root = library.directory(desktop.item['id'])
    desktop.recording_lock = acquire_recording_lock(root)
    desktop.session = object()
    desktop.state = RecordingState.LISTENING
    try:
        library.begin(desktop.item, {})
        desktop._caption(Caption(1, 0, 1, 'first', 'en'))
        desktop._save()
        drain(desktop)
        copy = copytree(root, root.with_name('A'), ignore=ignore_patterns('.recording.lock*'))
        copied = library._read(copy / 'session.json')
        copied['captions'][0]['source'] = 'backup-only'
        library._write(copy / 'session.json', copied)
        before = {p.name: p.read_bytes() for p in copy.iterdir()}
        desktop.rename(other['id'], 'other-renamed')
        assert library.directory(desktop.item['id']) == copy
        desktop._caption(Caption(2, 1, 2, 'second', 'en'))
        desktop._save()
        drain(desktop)
        assert not desktop.dirty and not desktop.save_error
        assert [c['source'] for c in library._read(root / 'session.json')['captions']] == ['first', 'second']
        assert all('second' in (root / name).read_text(encoding='utf-8-sig') for name in ('定稿.srt', '定稿.txt'))
        assert before == {p.name: p.read_bytes() for p in copy.iterdir()}
        desktop.values['beta_features'] = True
        with pytest.raises(ValueError, match='副本'):
            desktop.open_knowledge()
    finally:
        desktop.session = None
        desktop.state = RecordingState.IDLE


@pytest.mark.p0
@pytest.mark.parametrize('change', ['directory', 'lock', 'metadata', 'during_save'])
def test_changed_save_target_retains_ownership_and_allows_retry(desktop, change, monkeypatch):
    from shutil import copytree

    from linguaflow.library_access import acquire_recording_lock

    library = desktop.library
    desktop._create_recording(name='selected')
    root = library.directory(desktop.item['id'])
    lock = desktop.recording_lock = acquire_recording_lock(root)
    original = {'directory': root, 'lock': lock.path}.get(change, root / 'session.json')
    moved = original.with_name('retained')
    if change != 'during_save':
        original.rename(moved)
    if change == 'directory':
        copytree(moved, root)
    elif change == 'lock':
        original.write_bytes(b'other owner')
    elif change == 'metadata':
        data = library._read(moved)
        data['session']['id'] = 'b' * 32
        library._write(original, data)
    else:
        read = library._read

        def replace_after_read(path):
            document = read(path)
            if path == original and not moved.exists():
                original.rename(moved)
                library._write(original, dict(document, settings={'external': True}))
            return document

        monkeypatch.setattr(library, '_read', replace_after_read)
    before = (root / 'session.json').read_bytes()
    desktop._caption(Caption(1, 0, 1, 'mine', 'en'))
    desktop._save('complete')
    drain(desktop)
    assert desktop.save_error and desktop.dirty and desktop.recording_lock is lock
    if change == 'during_save':
        assert moved.read_bytes() == before and read(original)['settings'] == {'external': True}
        monkeypatch.setattr(library, '_read', read)
    else:
        assert (root / 'session.json').read_bytes() == before
    assert not (root / '定稿.txt').exists() and not (root / '定稿.srt').exists()
    original.rename(original.with_name('replacement'))
    moved.rename(original)
    desktop.retry_save()
    drain(desktop)
    assert not desktop.save_error and not desktop.dirty and desktop.recording_lock is None
    assert library.load(desktop.item)[1][0].source == 'mine'


@pytest.mark.parametrize('enabled,consent,expected', [(True, True, 1), (True, False, 0), (False, True, 0)])
@pytest.mark.p0
def test_saved_consent_attaches_without_opening_course_window(desktop, monkeypatch, enabled, consent, expected):
    desktop._create_recording(name='自动连接')
    manifest = read_manifest(desktop.library, desktop.item['id'])
    manifest['notes_cloud'] = consent
    write_manifest(desktop.library, manifest)
    desktop.values['beta_features'] = enabled
    desktop.knowledge = KnowledgeClient(desktop)
    opened = Mock()
    monkeypatch.setattr(desktop.knowledge, 'open', opened)
    desktop.open_recording(desktop.item['id'])
    assert opened.call_count == expected


@pytest.mark.p1
def test_cancel_import_uses_owned_cleanup_not_queued_command(desktop, monkeypatch):
    desktop._create_recording(name='取消导入')
    desktop.values['beta_features'] = True
    client = desktop.knowledge = KnowledgeClient(desktop)
    client.identifier = desktop.item['id']
    client.process = SimpleNamespace(poll=lambda: None)
    client.operation = 'import'
    closed, sent = Mock(return_value=True), Mock()
    monkeypatch.setattr(client, 'close', closed)
    monkeypatch.setattr(client, 'send', sent)
    assert desktop.knowledge_command('cancel')
    closed.assert_called_once()
    sent.assert_not_called()
    assert client.disconnected
    client.process = None


@pytest.mark.p1
def test_cancel_cleanup_failure_is_not_success():
    client = SimpleNamespace(close=lambda: False, send=Mock(), report_disconnected=Mock())
    with pytest.raises(ValueError, match='仍在退出'):
        cancel_task(client, 'import')
    client.report_disconnected.assert_not_called()


@pytest.mark.parametrize('failure,audio,caption,expected', [
    ('', False, False, 'draft'), ('failed', False, False, 'incomplete'),
    ('', True, False, 'complete'), ('', False, True, 'complete')])
@pytest.mark.p1
def test_final_save_classification(desktop, failure, audio, caption, expected):
    desktop._create_recording(name='录音收尾')
    desktop.library.begin(desktop.item, {})
    if audio:
        with wave.open(str(desktop.library.directory(desktop.item['id']) / '录音.wav'), 'wb') as wav:
            wav.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            wav.writeframes(bytes(8))
    if caption:
        desktop.captions[1] = Caption(1, 0, 1, 'saved', 'en', final=True)
    desktop.failure, desktop.translating = failure, False
    session = desktop.session = SimpleNamespace(isRunning=lambda: False, deleteLater=lambda: None)
    desktop._finished(session)
    drain(desktop)
    assert desktop.item['state'] == expected
    assert not desktop.dirty and not desktop.save_error
    assert desktop.library.load(desktop.item)[0]['session']['state'] == expected


@pytest.mark.p1
def test_final_translation_errors_are_shared(desktop):
    desktop._create_recording(name='未定稿翻译')
    rows = [Caption(1, 0, 1, 'original', 'en', 'initial', final=True, translation_phase='initial')]
    assert completion_state(desktop.library, desktop.item, rows, translating=True, failure='') == ('incomplete', True)


@pytest.mark.p2
def test_locate_checks_owner_and_generation_before_seeking(desktop):
    desktop._create_recording(name='定位')
    desktop.captions[5] = Caption(5, 10, 12, 'find', 'en', final=True)
    seek = Mock()
    desktop.player = SimpleNamespace(seek=seek)
    params = dict(identifier=desktop.item['id'], generation=desktop.generation, caption_id=5)
    result = desktop.locate(**params)
    seek.assert_called_once_with(10000, play=False)
    assert result['identifier'] == 5
    for changed in ({'identifier': 'old'}, {'generation': desktop.generation - 1}, {'caption_id': 6}):
        with pytest.raises(ValueError):
            desktop.locate(**{**params, **changed})
    assert seek.call_count == 1
    desktop.state = RecordingState.LISTENING
    assert desktop.locate(**params)['identifier'] == 5
    assert seek.call_count == 1
    with pytest.raises(ValueError, match='录音结束'):
        desktop.locate(identifier=desktop.item['id'], generation=desktop.generation, seconds=10)
    with pytest.raises(ValueError, match='录音结束'):
        desktop.locate(**params, seconds=10)
    desktop.state = RecordingState.IDLE
    desktop.player = None


@pytest.mark.p2
def test_text_location_does_not_create_audio_player(desktop):
    desktop._create_recording(name='只定位文字')
    desktop.captions[1] = Caption(1, 7, 8, 'find', 'en', final=True)
    desktop.locate(identifier=desktop.item['id'], generation=desktop.generation, caption_id=1)
    assert desktop.player is None and desktop.located_position == 7000
    desktop._select(None)
    assert desktop.located_position is None


@pytest.mark.p2
def test_text_location_does_not_emit_playback_seek_that_clears_highlight(desktop, monkeypatch):
    from linguaflow.playback_controller import PlaybackController
    desktop._create_recording(name='定位事件顺序')
    desktop.captions[1] = Caption(1, 0, 2, 'find', 'en', final=True)
    with wave.open(str(desktop.library.directory(desktop.item['id']) / '录音.wav'), 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        audio.writeframes(bytes(32000))
    monkeypatch.setattr(desktop, '_audio_allowed', lambda: None)
    events = []
    desktop.output.connect(events.append)
    try:
        controller = desktop._player()
        assert isinstance(controller, PlaybackController)
        events.clear()
        desktop.locate(identifier=desktop.item['id'], generation=desktop.generation, caption_id=1)
        assert not any(row.get('event') == 'playback' and row['data'].get('seek') for row in events)
        assert any(row.get('event') == 'playback' and row['data'].get('caption_id') == 1 for row in events)
        events.clear()
        desktop.seek(1000)
        seeks = [row['data'] for row in events if row.get('event') == 'playback' and row['data'].get('seek')]
        assert seeks == [{'position': 1000, 'caption_id': 1, 'seek': True}]
        controller.release()
        audio_path = desktop.library.directory(desktop.item['id']) / '录音.wav'
        audio_path.write_bytes(audio_path.read_bytes()[:100])
        desktop.item['state'] = 'complete'
        events.clear()
        desktop.seek(1000)
        assert any(row.get('event') == 'notice' and row['data'].get('error') for row in events)
        assert not any(row.get('event') == 'playback' and row['data'].get('seek') for row in events)
    finally:
        desktop.player.release()
        desktop.player = None


@pytest.mark.p1
def test_document_preparation_does_not_block_capture(desktop, monkeypatch):
    desktop.values['beta_features'] = True
    desktop.state = RecordingState.LISTENING
    launched = Mock()
    monkeypatch.setattr(desktop, '_start_preparation', launched)
    desktop.prepare(kind='documents')
    assert launched.call_args.args[1] == 'documents'
    with pytest.raises(ValueError, match='聆听'):
        desktop.prepare(kind='runtime')
    desktop.state = RecordingState.IDLE
    desktop.preparation = SimpleNamespace(affects_runtime=False, cancelled=False)
    assert not desktop.snapshot()['preparation_blocks_recording']
    desktop.preparation.affects_runtime = True
    assert desktop.snapshot()['preparation_blocks_recording']
    desktop.preparation = None


@pytest.mark.parametrize('gate', list(UpdateActivity.__dataclass_fields__))
@pytest.mark.p0
def test_each_update_gate_prevents_release(desktop, monkeypatch, gate):
    release = Mock()
    monkeypatch.setattr(desktop.native_updater, 'release_runtime', release)
    desktop.update_workflow.activity = lambda: UpdateActivity(**{gate: True})
    desktop.update_workflow.try_install()
    release.assert_not_called()
    assert desktop.native_updater.pending and not desktop.update_fenced
    desktop.update_workflow.cancel_wait()
    assert not desktop.native_updater.pending


@pytest.mark.p0
def test_update_checks_work_while_recording_and_never_handoff(desktop, monkeypatch):
    desktop.native_updater.installed = True
    checked = Mock(return_value=True)
    monkeypatch.setattr(desktop.native_updater, 'check', checked)
    desktop.state = RecordingState.LISTENING
    assert desktop.check_updates()
    checked.assert_called_once_with(manual=True)
    assert desktop.frontend_handoff is None and not desktop.closing
    desktop.state = RecordingState.IDLE


@pytest.mark.p1
def test_update_release_cancel_keeps_fence_until_owned_thread_finishes(desktop, monkeypatch):
    from threading import Event
    released = Event()
    class Runtime:
        closed = False
        def close(self, wait=True):
            assert released.wait(5)
            self.closed = True
    desktop.runtime = Runtime()
    desktop.update_workflow.try_install()
    assert desktop.update_fenced
    desktop.update_action('cancel')
    assert desktop.update_fenced
    released.set()
    deadline = time.monotonic() + 5
    while desktop.native_updater.shutdown_job:
        QCoreApplication.instance().process()
        assert time.monotonic() < deadline
        time.sleep(.005)
    assert not desktop.update_fenced and desktop.runtime is None
    assert not desktop.native_updater.ready.is_set()


@pytest.mark.p0
def test_update_rechecks_edits_after_runtime_release(desktop, monkeypatch):
    install = Mock()
    monkeypatch.setattr(desktop.native_updater, 'install', install)
    desktop.native_updater.pending = True
    desktop.update_workflow.fenced = desktop.update_fenced = True
    desktop.unsaved_edits = True
    desktop.update_workflow.released('')
    desktop.update_workflow.try_install()
    install.assert_not_called()
    desktop.unsaved_edits = False
    desktop.update_workflow.try_install()
    install.assert_called_once()
    desktop.native_updater.pending = False
    desktop.update_workflow.resume()


@pytest.mark.p2
def test_reference_location_returns_matching_caption(desktop):
    desktop._create_recording(name='引用定位')
    desktop.captions[1] = Caption(1, 7, 9, 'reference', 'en', final=True)
    result = desktop.locate(identifier=desktop.item['id'], generation=desktop.generation, seconds=8)
    assert result['identifier'] == 1 and desktop.located_position == 8000


@pytest.mark.p0
def test_cancelled_update_rejects_late_download_and_install(desktop):
    updater = desktop.native_updater
    updater.adapter = SimpleNamespace(cancel=Mock(), download=Mock(), install=Mock())
    updater.last_event = {'stage': 'available'}
    updater.cancel()
    assert not updater.download()
    updater.last_event = {'stage': 'ready'}
    assert not updater.confirm_install()
    updater.adapter.download.assert_not_called()
    updater.adapter.install.assert_not_called()
    updater.adapter = None


@pytest.mark.p0
def test_cancel_wait_requires_new_install_confirmation(desktop, monkeypatch):
    install = Mock()
    monkeypatch.setattr(desktop.native_updater, 'install', install)
    desktop.native_updater.pending = True
    desktop.native_updater.last_event = {'stage': 'waiting'}
    desktop.update_workflow.cancel_wait()
    assert not desktop.native_updater.pending
    assert desktop.native_updater.last_event['stage'] == 'ready'
    desktop._clock()
    install.assert_not_called()


@pytest.mark.p1
def test_late_migration_cancel_preserves_source_and_allows_retry(desktop, tmp_path, monkeypatch):
    from threading import Event

    from linguaflow import library_migration
    item = desktop.library.create('inbox', {}, '取消边界')
    source = desktop.library.root
    original = desktop.library.directory(item['id']) / 'session.json'
    before = original.read_bytes()
    target = tmp_path / 'target'
    at_journal, resume = Event(), Event()
    write = library_migration.atomic_write

    def hold_journal(path, *args, **kwargs):
        if path.name == '.agentscribe-migration.json':
            at_journal.set()
            assert resume.wait(10)
        return write(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(library_migration, 'atomic_write', hold_journal)
        desktop.migrate_library(str(target))
        try:
            assert at_journal.wait(10)
            desktop.cancel_migration()
        finally:
            resume.set()
            drain(desktop)
    assert desktop.library.root == source and original.read_bytes() == before
    assert desktop.prefs.value('library_directory') != str(target)
    assert not desktop.library_workflow.locks
    desktop.migrate_library(str(target))
    drain(desktop)
    assert desktop.library.root == target
    assert (desktop.library.directory(item['id']) / 'session.json').read_bytes() == before


@pytest.mark.p1
def test_committed_migration_rejects_user_cancel_and_finishes(desktop, tmp_path, monkeypatch):
    from threading import Event

    from linguaflow import library_migration
    item = desktop.library.create('inbox', {}, '提交后')
    target = tmp_path / 'new'
    cleaning, resume = Event(), Event()
    finish = library_migration.finish_migration

    def hold_cleanup(*args):
        cleaning.set()
        assert resume.wait(10)
        return finish(*args)

    monkeypatch.setattr(library_migration, 'finish_migration', hold_cleanup)
    desktop.migrate_library(str(target))
    try:
        deadline = time.monotonic() + 10
        while not cleaning.is_set():
            QCoreApplication.instance().process()
            assert time.monotonic() < deadline
            time.sleep(.005)
        with pytest.raises(ValueError, match='无法取消'):
            desktop.cancel_migration()
        assert desktop.prefs.value('library_directory') == str(target)
    finally:
        resume.set()
        drain(desktop)
    assert desktop.library.directory(item['id']).is_dir() and not desktop.library_workflow.locks


@pytest.mark.p2
@pytest.mark.parametrize('suffix', ['.PDF', '.pptx'])
def test_native_import_cancel_keeps_worker_and_queues_cancel(desktop, suffix):
    desktop._create_recording(name='取消原生导入')
    desktop.values['beta_features'] = True
    client = desktop.knowledge = KnowledgeClient(desktop)
    client.identifier = desktop.item['id']
    client.process = SimpleNamespace(poll=lambda: None)
    try:
        assert desktop.knowledge_command('import', {'path': 'slides' + suffix})
        assert desktop.knowledge_command('cancel')
        assert [command['operation'] for command in client.pending] == ['import', 'cancel']
        assert client.connected
    finally:
        client.process = None
