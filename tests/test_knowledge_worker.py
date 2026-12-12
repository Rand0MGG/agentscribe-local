"""Concurrent source/consent changes and cancellation against a held fake API call."""
import asyncio
import json
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from linguaflow.core import Caption
from linguaflow.knowledge.files import read_json
from linguaflow.knowledge.session import manifest_path
from linguaflow.knowledge.worker import KnowledgeWorker
from linguaflow.library import Library
from tests.knowledge_support import permission


@pytest.mark.p1
def test_unreadable_api_connections_preserve_local_course_access(tmp_path):
    from linguaflow.api_connections import APIConnections
    path = tmp_path / 'unreadable.sqlite'
    path.write_bytes(b'broken database')
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, 'course')
    events = []
    async def scenario():
        worker = KnowledgeWorker(events.append, connections=APIConnections(path))
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='offline'))
        assert events[-1]['model_error'] and not events[-1]['manifest']['notes_cloud']
        await worker.command({'operation': 'export'})
        assert (library.directory(item['id']) / '课堂笔记.md').is_file()
    asyncio.run(scenario())
    assert path.read_bytes() == b'broken database'


@pytest.mark.p0
def test_recipient_grants_survive_switches_and_revocation_is_local(tmp_path):
    from linguaflow.api_connections import DEFAULT_URLS, LEGACY_ROUTE
    from linguaflow.knowledge.lifecycle import should_attach
    from linguaflow.knowledge.permissions import recipient
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, 'course')
    second = replace(LEGACY_ROUTE, provider='openai', connection_id='second', base_url=DEFAULT_URLS['openai'])
    route = second
    events = []
    async def scenario():
        nonlocal route
        worker = KnowledgeWorker(events.append, connections=SimpleNamespace(current=lambda: route))
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='grants'))
        async def grant(materials, notes):
            await worker.command(permission(worker, model_target=recipient(route), materials=materials))
            await worker.command(permission(worker, model_target=recipient(route), notes=notes))
        await grant(True, True)
        # A downgraded installation reads only these booleans.
        assert not read_json(manifest_path(library, item['id']))['notes_cloud']
        legacy_course = read_json(worker.course_path)
        assert not legacy_course['material_cloud'] and not legacy_course.get('material_images_cloud')
        assert should_attach(library, item, enabled=True)
        route = LEGACY_ROUTE
        await worker.command({'operation': 'view'})
        assert not events[-1]['manifest']['notes_cloud'] and not events[-1]['course']['material_cloud']
        await grant(True, False)
        route = second
        await worker.command({'operation': 'view'})
        assert events[-1]['manifest']['notes_cloud'] and events[-1]['course']['material_images_cloud']
        await grant(False, True)
        route = LEGACY_ROUTE
        worker.authorize('extract')
        with pytest.raises(ValueError, match='许可已关闭'):
            worker.authorize('notes')
        await grant(True, True)
        route = second
        worker.authorize('notes')
        with pytest.raises(ValueError, match='许可已关闭'):
            worker.authorize('extract')
        await grant(False, False)
        route = LEGACY_ROUTE
        worker.authorize('notes')
        worker.authorize('extract')
    asyncio.run(scenario())


@pytest.mark.p0
def test_tagged_single_recipient_migration_preserves_text_only_grants(tmp_path):
    from linguaflow.api_connections import DEFAULT_URLS, LEGACY_ROUTE
    from linguaflow.knowledge.files import write_json
    from linguaflow.knowledge.materials import course_for_folder
    from linguaflow.knowledge.permissions import allowed, recipient
    from linguaflow.knowledge.session import read_manifest, write_manifest
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, 'course')
    path, course = course_for_folder(library, 'inbox', create=True)
    target = recipient(replace(LEGACY_ROUTE, connection_id='old-account', provider='openai', base_url=DEFAULT_URLS['openai']))
    write_json(library.root, path, {**course, 'material_cloud': True, 'material_images_cloud': False, 'material_recipient': target})
    write_manifest(library, {**read_manifest(library, item['id']), 'notes_cloud': True, 'notes_recipient': target})
    _, course = course_for_folder(library, 'inbox')
    manifest = read_manifest(library, item['id'])
    assert allowed(course, 'material_cloud', target) and not allowed(course, 'material_images_cloud', target)
    assert allowed(manifest, 'notes_cloud', target) and not allowed(manifest, 'notes_cloud', recipient(LEGACY_ROUTE))
    assert not read_json(manifest_path(library, item['id']))['notes_cloud'] and not read_json(path)['material_cloud']
    assert 'notes_recipient' not in manifest and 'material_recipient' not in course


@pytest.mark.p0
@pytest.mark.parametrize('operation', ['revision', 'cancel', 'permission', 'move', 'external_edit'])
def test_inflight_cloud_result_obeys_source_consent_and_lifecycle(monkeypatch, tmp_path, operation):
    import linguaflow.knowledge.worker as module
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '录音')
    caption = Caption(1, 0, 1, 'original evidence', 'en')
    library.save(item, [caption], 'complete')
    events, closed = [], []
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        class FakeService:
            def __init__(self, **kwargs):
                self.budget = SimpleNamespace(view=lambda: {'requests': 1, 'tokens_or_reserved': 20, 'uncertain': False})
            async def update_notes(self, job):
                started.set()
                await release.wait()
                return {'upserts': [{'id': 'note', 'section': '课堂讲述', 'text': '说明', 'origin': 'lecture',
                         'refs': [{'id': 'caption:1', 'quote': 'original evidence'}]}], 'delete_note_ids': []}
            async def close(self):
                closed.append(True)
        monkeypatch.setattr(module, 'CourseModelService', FakeService)
        worker = KnowledgeWorker(events.append)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'test'})
        await worker.command(permission(worker, notes=True))
        worker.start_task('notes')
        await started.wait()
        if operation == 'revision':
            await worker.command({'operation': 'caption', 'caption': asdict(replace(caption, source='corrected', revision=2))})
        elif operation == 'cancel':
            await worker.command({'operation': 'cancel'})
        elif operation == 'permission':
            await worker.command(permission(worker, notes=False))
        elif operation == 'move':
            library.move(item, library.folder('移动后')['id'])
        else:
            library.save(item, [replace(caption, source='external correction', revision=2)])
        release.set()
        await worker.task
        assert closed == [True]
        assert not any(event.get('notes') for event in events)
        assert not (library.directory(item['id']) / '课堂笔记.md').exists()
        if operation == 'permission':
            assert not read_json(manifest_path(library, item['id']))['notes_cloud']
    asyncio.run(scenario())


@pytest.mark.p2
def test_course_unavailable_keeps_notes_editable_and_can_reassociate(tmp_path):
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '录音')
    course_folder = next(row for row in library.index['folders'] if row['id'] == item['folder'])
    async def scenario():
        worker = KnowledgeWorker(lambda value: None)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'before'})
        library.move(item, library.folder('其他课程')['id'])
        library.trash(course_folder)
        worker = KnowledgeWorker(lambda value: None)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'after'})
        assert worker.material_error and not worker.automatic
        await worker.command({'operation': 'export'})
        assert (library.directory(item['id']) / '课堂笔记.md').is_file()
        await worker.command({'operation': 'associate', 'folder_id': item['folder']})
        assert not worker.material_error and not worker.manifest['notes_cloud']
    asyncio.run(scenario())


@pytest.mark.p2
@pytest.mark.parametrize('pipe_encoding', ['utf-8', 'cp1252'])
@pytest.mark.parametrize('slow_persistence', [False, True])
def test_continuous_caption_messages_do_not_starve_automatic_notes(tmp_path, pipe_encoding, slow_persistence):
    import json
    import subprocess
    import sys
    import time
    from queue import Empty, Queue
    from threading import Event, Thread

    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '录音')
    caption = Caption(1, 0, 1, 'saved evidence', 'en')
    library.save(item, [caption])
    code = '''
import asyncio
import sys
from types import SimpleNamespace
import linguaflow.knowledge.worker as worker
sys.stdin.reconfigure(encoding=sys.argv[1])
sys.stdout.reconfigure(encoding=sys.argv[1])
class FakeService:
    def __init__(self,**kwargs):
        self.budget=SimpleNamespace(view=lambda:{'requests':1,'tokens_or_reserved':20,'uncertain':False})
    async def update_notes(self,job):
        return {'upserts':[{'id':'note','section':'课堂讲述','text':'示例','origin':'lecture',
                'refs':[{'id':'caption:1','quote':'saved evidence'}]}],'delete_note_ids':[]}
    async def close(self): pass
worker.CourseModelService=FakeService
if sys.argv[2]=='slow':
    import time
    original=worker.KnowledgeWorker.command
    async def slow_command(self,value):
        await original(self,value)
        if value['operation'] in ('caption','saved'): time.sleep(.08)
    worker.KnowledgeWorker.command=slow_command
asyncio.run(worker.serve())
'''
    process = subprocess.Popen([sys.executable, '-u', '-c', code, pipe_encoding, 'slow' if slow_persistence else 'normal'], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
    queue, stop = Queue(), Event()
    def read():
        for line in process.stdout:
            queue.put(json.loads(line))
    def write(value):
        process.stdin.write(json.dumps(value, ensure_ascii=False) + '\n')
        process.stdin.flush()
    def feed():
        burst = 100 if slow_persistence else 1
        while not stop.is_set():
            try:
                for _ in range(burst):
                    write({'operation': 'caption', 'caption': asdict(caption)})
                    write({'operation': 'saved', 'captions': [asdict(caption)]})
                burst = 1
            except OSError:
                queue.put({'worker_exited': True})
                return
            stop.wait(.1)
    reader = Thread(target=read, daemon=True)
    feeder = Thread(target=feed, daemon=True)
    reader.start()
    try:
        write({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
               'folder_id': item['folder'], 'epoch': 'stream'})
        opened = queue.get(timeout=8)
        assert opened['type'] == 'view', opened
        write(dict(operation='permission', session_id=item['id'], course_id=opened['manifest']['course_id'],
                   model_target=opened['model_target'], notes=True))
        feeder.start()
        # Separate cold worker startup from the automatic-notes scheduling
        # deadline; a populated input backlog must not monopolize the event loop.
        ready, deadline = False, time.monotonic()+8
        while time.monotonic() < deadline:
            try:
                event = queue.get(timeout=.2)
            except Empty:
                continue
            if event.get('worker_exited'):
                break
            if event.get('manifest', {}).get('notes_cloud'):
                ready = True
                break
        assert ready, 'Worker did not open the recording and enable automatic notes'
        deadline, published = time.monotonic()+8, False
        while time.monotonic() < deadline:
            try:
                event = queue.get(timeout=.2)
            except Empty:
                continue
            if event.get('worker_exited'):
                break
            if event.get('notes'):
                assert event['notes'][0]['text'] == '示例'
                published = True
                break
        assert published, 'Automatic notes did not run under continuous source events'
    finally:
        stop.set()
        feeder.join(timeout=2)
        process.terminate()
        process.wait(timeout=3)
        reader.join(timeout=2)
        # A failed child leaves a pending stdin buffer; its flush must not mask the assertion.
        try:
            process.stdin.close()
        except OSError:
            pass
        process.stdout.close()
        process.stderr.close()


@pytest.mark.p0
def test_material_corruption_before_task_starts_prevents_any_model_request(monkeypatch, tmp_path):
    from test_knowledge import pptx
    from test_knowledge_visual import fake_pages, reading

    import linguaflow.knowledge.worker as module
    from linguaflow.knowledge.materials import course_for_folder, import_material, read_blocks
    from linguaflow.knowledge.readings import save_reading
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '录音')
    library.save(item, [Caption(1, 0, 1, 'gradient descent', 'en')])
    path = tmp_path / 'slides.pptx'
    pptx(path)
    document = import_material(library, item['folder'], path)
    course_path, course = course_for_folder(library, item['folder'])
    native = read_blocks(library, course_path, course)
    images = fake_pages(library, course_path, document, len(native))['images']
    for block, image in zip(native, images):
        save_reading(library, course_path, block, image['sha256'], reading(block))
    calls = []
    monkeypatch.setattr(module, 'CourseModelService', lambda **kwargs: calls.append('dispatch'))
    async def scenario():
        worker = KnowledgeWorker(lambda value: None)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'test'})
        await worker.command(permission(worker, notes=True))
        worker.start_task('notes')
        original = worker.course_path.parent / 'materials' / document['id'] / 'original.pptx'
        original.write_bytes(b'changed before request')
        await worker.task
        assert not calls and worker.material_error and worker.last_error
    asyncio.run(scenario())


@pytest.mark.p0
@pytest.mark.parametrize('change', ['live', 'saved', 'unrelated'])
def test_every_model_turn_revalidates_frozen_sources(monkeypatch, tmp_path, change):
    import linguaflow.knowledge.worker as module
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, '录音')
    caption = Caption(1, 0, 1, 'original evidence', 'en')
    library.save(item, [caption], 'complete')
    calls, events = [], []

    class FakeService:
        def __init__(self, **kwargs):
            self.before_request = kwargs['before_request']
            self.budget = SimpleNamespace(view=lambda: {})

        async def update_notes(self, job):
            self.before_request()
            calls.append('first')
            if change == 'live':
                await worker.command({'operation': 'caption', 'caption': asdict(replace(caption, source='new evidence', revision=2))})
            elif change == 'saved':
                library.save(item, [replace(caption, source='externally changed', revision=2)])
            else:
                from linguaflow.knowledge.files import write_json
                course = read_json(worker.course_path)
                course['terms'].append({'canonical': 'Unrelated term', 'aliases': [], 'approved': False,
                                        'origin': 'manual', 'evidence_ids': []})
                write_json(library.root, worker.course_path, course)
            self.before_request()
            calls.append('second')
            return {'upserts': [{'id': 'note', 'section': '课堂讲述', 'text': '说明', 'origin': 'lecture',
                     'refs': [{'id': 'caption:1', 'quote': 'original evidence'}]}], 'delete_note_ids': []}

        async def close(self):
            calls.append('closed')

    monkeypatch.setattr(module, 'CourseModelService', FakeService)
    worker = KnowledgeWorker(events.append)

    async def scenario():
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'test'})
        await worker.command(permission(worker, notes=True))
        worker.start_task('notes')
        await worker.task
        if change == 'unrelated':
            assert calls == ['first', 'second', 'closed'] and worker.store.view()['notes']
        else:
            assert calls == ['first', 'closed'] and not worker.store.view()['notes']
            assert worker.last_error
    asyncio.run(scenario())


@pytest.mark.p0
@pytest.mark.parametrize('action', ['cancel', 'failure'])
def test_local_preview_failure_or_cancel_preserves_original_and_old_pages(monkeypatch, tmp_path, action):
    from test_knowledge_visual import fake_pages, setup_course

    import linguaflow.knowledge.worker as module
    from linguaflow.knowledge.files import material_cache
    from linguaflow.knowledge.rendering import normalize_pages, page_images
    library, item, document = setup_course(tmp_path)
    events = []

    async def scenario():
        worker = KnowledgeWorker(events.append)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'preview'})
        before = fake_pages(library, worker.course_path, document, 3)
        course_before = worker.course_path.read_bytes()
        original = worker.course_path.parent / 'materials' / document['id'] / 'original.pptx'
        original_before = original.read_bytes()
        entered, release = asyncio.Event(), asyncio.Event()

        async def held(*args):
            entered.set()
            await release.wait()
            return normalize_pages(tmp_path, {'images': []}, document['id'])

        monkeypatch.setattr(module, 'render_material', held)
        await worker.command({'operation': 'preview'})
        await entered.wait()
        if action == 'cancel':
            await worker.command({'operation': 'cancel'})
        else:
            release.set()
        await worker.task
        assert original.read_bytes() == original_before and worker.course_path.read_bytes() == course_before
        assert page_images(library, material_cache(library, worker.course_path, document), document['id'], 3) == before
        assert any('取消' in event.get('message', '') for event in events) if action == 'cancel' else any(
            event['type'] == 'error' and '课件页面为空' in event['message'] for event in events)
        assert events[-1] == {'type': 'idle', 'busy': False}
    asyncio.run(scenario())


@pytest.mark.p0
def test_model_turn_checks_reuse_unchanged_materials_but_detect_changed_original(monkeypatch, tmp_path):
    from pathlib import Path

    from test_knowledge_visual import fake_pages, reading, setup_course

    import linguaflow.knowledge.worker as module
    from linguaflow.knowledge.materials import course_for_folder, read_blocks
    from linguaflow.knowledge.readings import save_reading
    library, item, document = setup_course(tmp_path)
    course_path, course = course_for_folder(library, item['folder'])
    images = fake_pages(library, course_path, document, 3)['images']
    for block, image in zip(read_blocks(library, course_path, course), images, strict=True):
        save_reading(library, course_path, block, image['sha256'], reading(block))
    original = course_path.parent / 'materials' / document['id'] / 'original.pptx'
    calls, reads, events = [], [], []
    read_bytes = Path.read_bytes

    def counted(path):
        if path == original:
            reads.append(path)
        return read_bytes(path)

    class FakeService:
        def __init__(self, **kwargs):
            self.before_request = kwargs['before_request']
            self.budget = SimpleNamespace(view=lambda: {})

        async def update_notes(self, job):
            self.before_request()
            calls.append('first')
            count = len(reads)
            assert count > 0
            self.before_request()
            calls.append('second')
            assert len(reads) == count, 'Unchanged source was fully reread for another model turn'
            original.write_bytes(b'externally changed during model task')
            self.before_request()
            calls.append('must not send')
            raise AssertionError('Changed material allowed another request')

        async def close(self):
            calls.append('closed')

    monkeypatch.setattr(Path, 'read_bytes', counted)
    monkeypatch.setattr(module, 'CourseModelService', FakeService)

    async def scenario():
        worker = KnowledgeWorker(events.append)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'checks'})
        await worker.command(permission(worker, notes=True))
        worker.start_task('notes')
        await worker.task
        assert calls == ['first', 'second', 'closed'] and worker.last_error
        assert any(event['type'] == 'error' and '来源已变化' in event.get('message', '') for event in events)
        assert not worker.store.view()['notes']
    asyncio.run(scenario())


@pytest.mark.p0
@pytest.mark.parametrize('operation', ['notes', 'organize', 'question', 'extract'])
def test_permission_revoked_before_dispatch_prevents_service_creation(monkeypatch, tmp_path, operation):
    import linguaflow.knowledge.worker as module
    from linguaflow.knowledge.files import write_json
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '录音')
    library.save(item, [Caption(1, 0, 1, 'private lecture', 'en')])
    calls = []
    monkeypatch.setattr(module, 'CourseModelService', lambda **kwargs: calls.append('dispatch'))
    async def scenario():
        worker = KnowledgeWorker(lambda value: None)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'test'})
        await worker.command(permission(worker, materials=True))
        await worker.command(permission(worker, notes=True))
        worker.start_task(operation, 'What was said?' if operation == 'question' else '')
        path = worker.course_path if operation == 'extract' else manifest_path(library, item['id'])
        value = read_json(path)
        value['material_cloud' if operation == 'extract' else 'notes_cloud'] = False
        write_json(library.root, path, value)
        await worker.task
        assert not calls and worker.last_error
        assert not worker.store.view()['notes']
    asyncio.run(scenario())


@pytest.mark.p0
@pytest.mark.parametrize('action', ['complete', 'cancel', 'revoke', 'overwrite'])
def test_post_class_organize_batches_all_long_notes_with_one_shared_budget(monkeypatch, tmp_path, action, dsh_runtime):
    pytest.importorskip('langchain_deepseek')
    from langchain_core.messages import AIMessage
    from test_knowledge import long_notes
    from test_knowledge_api import ScriptedModel

    import linguaflow.knowledge.worker as module
    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.files import write_json
    from linguaflow.knowledge.storage import KnowledgeStore

    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '录音')
    store = KnowledgeStore(library.root, library.directory(item['id']), item['id'])
    first = long_notes(store)
    store.edit_note('long-5', '我的课堂批注')
    new = Caption(2, 2, 3, 'Correction: use stochastic gradient descent.', 'en')
    library.save(item, [first, new])
    services, events, batches = [], [], []

    def notify(value):
        events.append(value)
        if action == 'revoke' and value.get('type') == 'view' and any(
                row['text'] == new.source for row in value['notes']):
            path = manifest_path(library, item['id'])
            write_json(library.root, path, {**read_json(path), 'notes_cloud': False})

    async def scenario():
        second_batch = asyncio.Event()

        class ReviewModel(ScriptedModel):
            async def _agenerate(self, messages, **kwargs):
                if messages[-1].type == 'human':
                    batch = json.loads(messages[-1].content)
                    ids = [row['id'] for row in batch['old_notes']]
                    assert 'long-5' not in ids
                    batches.append(ids)
                    if action == 'cancel' and len(batches) == 2:
                        second_batch.set()
                        await asyncio.Future()
                    self.responses.append(AIMessage(content='', tool_calls=[{'id': 'read',
                        'name': 'read_transcript_spans', 'args': {'ids': ['caption:2']}}]))
                else:
                    assert messages[-1].type == 'tool' and new.source in messages[-1].content
                    ids = [*batches[-1], 'long-5'] if action == 'overwrite' else batches[-1]
                    patch = {'upserts': [{'id': key, 'section': '课堂讲述', 'text': new.source, 'origin': 'lecture',
                             'refs': [{'id': 'caption:2', 'quote': new.source}]} for key in ids],
                             'delete_note_ids': []}
                    self.responses.append(AIMessage(content=json.dumps(patch)))
                return self._generate(messages)

        def service(**kwargs):
            result = CourseModelService(model=ReviewModel(), **kwargs)
            services.append(result)
            return result
        monkeypatch.setattr(module, 'CourseModelService', service)
        worker = KnowledgeWorker(notify)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'test'})
        await worker.command(permission(worker, notes=True))
        await worker.command({'operation': 'organize', 'section': '课堂讲述'})
        if action == 'cancel':
            await asyncio.wait_for(second_batch.wait(), 15)
            await worker.command({'operation': 'cancel'})
        await asyncio.wait_for(worker.task, 20)
        assert worker.last_error == (action in ('revoke', 'overwrite')), events
        expected = {'complete': (5, 6), 'cancel': (2, 3), 'revoke': (2, 2), 'overwrite': (0, 2)}
        updated_count, requests = expected[action]
        assert len(services) == 1 and services[0].budget.calls == requests, events
        reopened = KnowledgeStore(library.root, library.directory(item['id']), item['id'])
        notes = {row['id']: row for row in reopened.view()['notes']}
        assert notes['long-5']['text'] == '我的课堂批注' and notes['long-5']['user_locked']
        assert {key for key, row in notes.items() if row['text'] == new.source} == {
            f'long-{index}' for index in range(updated_count)}
        if action == 'revoke':
            assert all(row['pending_sources'].get('caption:2') for row in notes.values()
                       if row['status'] != 'valid' and not row['user_locked'])
        if action == 'complete':
            assert all(row['status'] == 'valid' for row in notes.values() if not row['user_locked'])
        if action == 'overwrite':
            assert any('不能覆盖用户内容' in event.get('message', '') for event in events)
    asyncio.run(scenario())


@pytest.mark.p0
def test_late_terms_save_cannot_write_into_another_course(tmp_path):
    from linguaflow.knowledge.materials import course_for_folder
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, '录音')
    folder_b = library.folder('Course B')['id']
    path_b, course_b = course_for_folder(library, folder_b, create=True)
    async def scenario():
        worker = KnowledgeWorker(lambda value: None)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'test'})
        course_a = worker.course['id']
        await worker.command({'operation': 'associate', 'folder_id': folder_b})
        with pytest.raises(ValueError, match='课程关联已变化'):
            await worker.command({'operation': 'terms', 'course_id': course_a,
                                  'terms': [{'canonical': 'wrong course', 'approved': True}]})
        assert worker.course['id'] == course_b['id'] and read_json(path_b)['terms'] == []
    asyncio.run(scenario())


@pytest.mark.p1
def test_note_edit_receipt_follows_durable_write_and_missing_note_keeps_editor(tmp_path):
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '课堂')
    library.save(item, [Caption(1, 0, 2, 'evidence', 'en')], 'complete')
    events = []

    async def scenario():
        worker = KnowledgeWorker(events.append)
        await worker.command({'operation': 'open', 'root': str(library.root), 'identifier': item['id'],
                              'folder_id': item['folder'], 'epoch': 'edit'})
        worker.store.publish(worker.store.make_job(), {'upserts': [{'id': 'note', 'section': '课堂讲述',
            'text': '初稿', 'origin': 'lecture', 'refs': [{'id': 'caption:1', 'quote': 'evidence'}]}], 'delete_note_ids': []})
        await worker.command({'operation': 'edit', 'id': 'note', 'text': '个人修改', 'request': 'receipt-1'})
        receipt = next(event for event in events if event['type'] == 'note_saved')
        assert receipt['id'] == 'note' and receipt['request'] == 'receipt-1'
        saved = worker.store.view()['notes'][0]
        assert saved['text'] == '个人修改' and saved['user_locked']
        events.clear()
        with pytest.raises(ValueError, match='已不存在'):
            await worker.command({'operation': 'edit', 'id': 'missing', 'text': '保留编辑', 'request': 'receipt-2'})
        assert not any(event['type'] == 'note_saved' for event in events)
    asyncio.run(scenario())


@pytest.mark.p2
@pytest.mark.parametrize('suffix', ['.pdf', '.pptx'])
def test_native_import_cancel_during_parse_and_after_commit(tmp_path, monkeypatch, suffix):
    from threading import Event

    from pypdf import PdfWriter
    from test_knowledge import pptx

    from linguaflow.knowledge import materials

    library = Library(tmp_path / 'library')
    item = library.create('inbox', {})
    source = tmp_path / ('课件' + suffix)
    if suffix == '.pdf':
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(source)
    else:
        pptx(source)
    original = source.read_bytes()
    events = []
    started, finished = Event(), Event()
    extract = materials.extract_material

    def held(path, cancel=None):
        started.set()
        try:
            if cancel is not None:
                assert cancel.wait(3)
            return extract(path, cancel)
        finally:
            finished.set()

    async def scenario():
        worker = KnowledgeWorker(events.append)
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id='inbox', epoch='test'))
        before = worker.course_path.read_bytes()
        command = dict(operation='import', path=str(source))
        monkeypatch.setattr(materials, 'extract_material', held)
        await worker.command(command)
        assert await asyncio.to_thread(started.wait, 3)
        await asyncio.wait_for(worker.command(dict(operation='cancel')), 5)
        assert finished.is_set() and worker.task.done()
        assert worker.course_path.read_bytes() == before
        assert source.read_bytes() == original
        assert [e['type'] for e in events if e['type'] == 'status' and not e['busy']] == ['status']
        assert '取消' in events[-2]['message'] and events[-1]['type'] == 'idle'
        monkeypatch.setattr(materials, 'extract_material', extract)
        events.clear()
        await worker.command(command)
        await asyncio.wait_for(worker.task, 5)
        assert len(read_json(worker.course_path)['documents']) == 1
        await worker.command(dict(operation='cancel'))
        statuses = [e['message'] for e in events if e['type'] == 'status' and not e['busy']]
        assert len(statuses) == 1 and '已在本地导入' in statuses[0]

    asyncio.run(scenario())


@pytest.mark.p0
@pytest.mark.parametrize('first', ['notes', 'materials'])
def test_revoking_both_purposes_from_one_view_is_order_independent(tmp_path, first):
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, '双窗口许可')
    events = []

    async def scenario():
        worker = KnowledgeWorker(events.append)
        start = dict(operation='open', root=str(library.root), identifier=item['id'],
                     folder_id=item['folder'], epoch='changes')
        await worker.command(start)
        await worker.command(permission(worker, materials=True))
        await worker.command(permission(worker, notes=True))
        assert worker.automatic
        old_view = {key: permission(worker, **{key: False}) for key in ('notes', 'materials')}
        await worker.command(old_view.pop(first))
        assert worker.automatic == (first == 'materials')
        await worker.command(old_view.popitem()[1])
        assert not worker.automatic
        reopened = KnowledgeWorker(events.append)
        await reopened.command({**start, 'epoch': 'reload'})
        assert not reopened.automatic
        assert not events[-1]['manifest']['notes_cloud']
        assert not events[-1]['course']['material_cloud'] and not events[-1]['course']['material_images_cloud']
    asyncio.run(scenario())


@pytest.mark.p0
def test_permission_command_rejects_stale_scope_and_mixed_snapshot(tmp_path):
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, '确认接收方')

    async def scenario():
        worker = KnowledgeWorker(lambda event: None)
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='permission'))
        course = worker.course_path.read_bytes()
        manifest = manifest_path(library, item['id']).read_bytes()
        change = permission(worker, notes=True)
        for invalid in [dict(session_id='old'), dict(course_id='old'), dict(model_target='old'),
                        dict(materials=False), dict(notes=1)]:
            with pytest.raises(ValueError, match='许可'):
                await worker.command({**change, **invalid})
        assert not worker.automatic and worker.course_path.read_bytes() == course
        assert manifest_path(library, item['id']).read_bytes() == manifest
    asyncio.run(scenario())


@pytest.mark.p0
@pytest.mark.parametrize('purpose', ['notes', 'materials'])
def test_failed_permission_write_keeps_durable_grant_and_pauses_automatic(tmp_path, monkeypatch, purpose):
    from linguaflow.knowledge import worker as module
    from linguaflow.knowledge.permissions import LEGACY_RECIPIENT
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, '保存许可')

    async def scenario():
        worker = KnowledgeWorker(lambda event: None)
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='permissions'))
        await worker.command(permission(worker, notes=True))
        await worker.command(permission(worker, materials=True))
        course = worker.course_path.read_bytes()
        manifest = manifest_path(library, item['id']).read_bytes()

        def deny(*args):
            raise PermissionError('denied')

        with monkeypatch.context() as patch:
            patch.setattr(module, 'write_manifest' if purpose == 'notes' else 'write_json', deny)
            with pytest.raises(ValueError, match='许可未保存'):
                await worker.command(permission(worker, **{purpose: False}))
        assert not worker.automatic and worker.notes_allowed(LEGACY_RECIPIENT) and worker.images_allowed(LEGACY_RECIPIENT)
        assert worker.course_path.read_bytes() == course and manifest_path(library, item['id']).read_bytes() == manifest
        await worker.command(permission(worker, **{purpose: False}))
        assert worker.images_allowed(LEGACY_RECIPIENT) == (purpose != 'materials')
        assert worker.notes_allowed(LEGACY_RECIPIENT) == (purpose != 'notes')
    asyncio.run(scenario())


@pytest.mark.p2
def test_personal_note_sqlite_lock_reports_local_failure_then_retries(tmp_path):
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, '本地笔记')
    events = []

    async def scenario():
        worker = KnowledgeWorker(events.append, connections=SimpleNamespace(current=lambda: None))
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='local'))
        note = dict(id='n1', section='lecture', text='原文', revision=1, status='valid', refs=[])
        with worker.store.connection() as db:
            db.execute('INSERT INTO notes VALUES(?,?,?)', ('n1', 'lecture', json.dumps(note)))
        edit = dict(operation='edit', id='n1', text='个人修改')
        with worker.store.connection() as other:
            other.execute('BEGIN IMMEDIATE')
            with pytest.raises(ValueError) as failed:
                await worker.command({**edit, 'request': 'failed'})
            worker.error(failed.value)
        assert events[-1]['type'] == 'error'
        assert all(key in events[-1]['message'] for key in ('本地', '占用', '保留', '重试'))
        assert not any(event['type'] == 'note_saved' for event in events)
        assert worker.store.view()['notes'][0]['text'] == '原文'
        await worker.command({**edit, 'request': 'retry'})
        assert any(event.get('request') == 'retry' and event['type'] == 'note_saved' for event in events)
        saved = worker.store.view()['notes'][0]
        assert saved['text'] == '个人修改' and saved['user_locked']
    asyncio.run(scenario())


@pytest.mark.p0
def test_worker_rejects_duplicate_recording_before_creating_knowledge_files(tmp_path):
    import shutil

    from linguaflow.storage_io import identity
    library = Library(tmp_path / 'library')
    item = library.create('inbox', {}, 'Z')
    selected = library.directory(item['id'])
    copy = shutil.copytree(selected, selected.with_name('A'))
    worker = KnowledgeWorker(lambda event: None)
    with pytest.raises(ValueError, match='副本'):
        asyncio.run(worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
            folder_id=item['folder'], epoch='copy', directory_identity=identity(selected.stat()))))
    assert not (copy / 'knowledge').exists() and not (selected / 'knowledge').exists()
