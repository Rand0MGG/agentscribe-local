"""A trajectory stays in its recording and is read in bounded pages, never as model history."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from linguaflow.core import Caption
from linguaflow.knowledge.dsh_chat import context_messages
from linguaflow.knowledge.storage import TRAJECTORY_PAGE_CHARS, KnowledgeStore, TurnTrajectory
from linguaflow.library import Library


@pytest.mark.p0
def test_saved_trajectory_large_event_old_database_and_recording_ownership(tmp_path):
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, 'lecture')
    store_args = (library.root, library.directory(item['id']), item['id'])
    store = KnowledgeStore(*store_args)
    store.saved([Caption(1, 0, 2, 'source', 'en')], authoritative=True)
    result = dict(answer='completed answer', refs=[])
    old = store.make_job('course-v1', 'old question', 'question')
    store.save_turn(old, 'course', 'scope', result)
    with store.connection() as db:
        db.execute('DROP TABLE trajectory_pages')  # Layout of an existing installation
    store = KnowledgeStore(*store_args)
    assert store.conversation('course')[0]['answer'] == result['answer']
    with pytest.raises(ValueError):
        store.trajectory_page('course', old.id, 0)
    job = store.make_job('course-v1', 'new question', 'question')
    events = [{'kind': 'first', 'data': '课程📚\n' * (TRAJECTORY_PAGE_CHARS // 2)},
              {'kind': 'last', 'data': 'trace-only-marker'}]
    trace = TurnTrajectory(item['id'], 'course', job.id)
    for event in events:
        trace.append(event)
    store.save_turn(job, 'course', 'scope', result, trace)
    reopened = KnowledgeStore(*store_args)
    turns = reopened.conversation('course')
    assert turns[-1]['trajectory_count'] == 2
    assert 'trace-only-marker' not in json.dumps(turns) + json.dumps(context_messages(turns))
    chunks = []
    offset = 0
    while True:
        page = reopened.trajectory_page('course', job.id, offset)
        assert page == trace.page(offset)
        assert len(page['text']) <= TRAJECTORY_PAGE_CHARS
        chunks.append(page['text'])
        if page['next_offset'] is None:
            break
        offset = page['next_offset']
    assert len(chunks) > 1
    assert [json.loads(line) for line in ''.join(chunks).splitlines()] == events
    assert reopened.trajectory_page('course', job.id, page['end_offset'])['text'] == ''
    with pytest.raises(ValueError):
        reopened.trajectory_page('other-course', job.id, 0)
    other_item = library.create(item['folder'], {}, 'another lecture')
    other = KnowledgeStore(library.root, library.directory(other_item['id']), other_item['id'])
    with pytest.raises(ValueError):
        other.trajectory_page('course', job.id, 0)
    wrong = reopened.make_job('course-v1', 'mismatched trajectory', 'question')
    with pytest.raises(ValueError):
        reopened.save_turn(wrong, 'course', 'scope', result, trace)
    assert reopened.conversation('course') == turns


@pytest.mark.p1
@pytest.mark.parametrize('finish', ['success', 'failure', 'cancel'])
def test_view_live_trace_and_retry_page_without_interrupting_chat(tmp_path, monkeypatch, finish):
    import linguaflow.knowledge.worker as module

    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, 'lecture')
    library.save(item, [Caption(1, 0, 2, 'source', 'en')], 'complete')
    events = []
    monkeypatch.setattr(module, 'host_script', lambda: Path(__file__))
    monkeypatch.setattr(module, 'CourseModelService', lambda **kwargs: SimpleNamespace(
        **kwargs, close=AsyncMock(), budget=SimpleNamespace(view=lambda: {})))

    async def run():
        ready, resume = asyncio.Event(), asyncio.Event()
        async def agent(service, job, turns, *, on_activity, on_trajectory):
            service.before_request()
            on_trajectory({'kind': 'one', 'data': 'local trace'})
            ready.set()
            await resume.wait()
            on_trajectory({'kind': 'two'})
            if finish == 'failure':
                raise ValueError('模型未返回完整回答。')
            return dict(answer='ok', refs=[])
        monkeypatch.setattr(module, 'run_course_agent', agent)
        worker = module.KnowledgeWorker(events.append)
        owner = dict(root=str(library.root), identifier=item['id'], folder_id=item['folder'])
        await worker.command(dict(operation='open', epoch='first', **owner))
        await worker.command(dict(operation='permission', materials=False, notes=True))
        await worker.command(dict(operation='chat', question='First?', request='chat-from-main-window'))
        await asyncio.wait_for(ready.wait(), 5)
        marker = next(event for event in events if event['type'] == 'chat_trajectory')
        assert marker['request'] == 'chat-from-main-window'
        command = {**marker, 'operation':'trajectory', 'request':'from-window', 'offset':0}
        await worker.command({**command, 'course_id':'another course'})
        assert events[-1]['message'] and 'busy' not in events[-1] and not worker.task.done()
        await worker.command(command)
        first_page = events[-1]
        assert json.loads(first_page['text'])['data'] == 'local trace'
        assert first_page['count'] == 1 and first_page['next_offset'] is None
        assert worker.store.conversation(worker.manifest['course_id']) == []
        if finish == 'cancel':
            await worker.command(dict(operation='cancel'))
        else:
            resume.set()
            await worker.task
        await worker.command({**command, 'offset':first_page['end_offset']})
        if finish == 'cancel':
            assert events[-1]['count'] == 1 and events[-1]['text'] == ''
        else:
            assert json.loads(events[-1]['text']) == {'kind':'two'}
        await worker.command(dict(operation='open', epoch='reopened', **owner))
        persisted = events[-1]['conversation']
        assert len(persisted) == int(finish == 'success')
        assert 'chat-from-main-window' not in json.dumps(persisted)
        assert events[-1]['active_trajectory'] is None
        await worker.command(command)
        if finish == 'success':
            assert events[-1]['count'] == 2
        else:
            assert events[-1]['message'] and not events[-1]['text']

    asyncio.run(run())
