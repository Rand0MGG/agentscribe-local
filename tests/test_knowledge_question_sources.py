"""Partial course coverage and on-demand question evidence for both desktop entrances."""
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from linguaflow.core import Caption
from linguaflow.knowledge import worker as module
from linguaflow.knowledge.harness import course_tools
from linguaflow.knowledge.materials import course_for_folder, read_blocks
from linguaflow.knowledge.readings import save_reading
from linguaflow.knowledge.schemas import agent_content
from linguaflow.knowledge.storage import KnowledgeStore
from linguaflow.library import Library
from tests.knowledge_support import permission


@pytest.mark.p0
@pytest.mark.parametrize(('operation', 'read_page'), [('chat', False), ('question', True)])
def test_partial_course_answers_use_available_text_and_keep_image_grant_separate(tmp_path, monkeypatch, operation, read_page):
    pytest.importorskip('langchain_core')
    from test_knowledge_visual import fake_pages, reading, setup_course

    library, item, document = setup_course(tmp_path, 2)
    course_path, course = course_for_folder(library, item['folder'])
    first = read_blocks(library, course_path, course)[0]
    pages = fake_pages(library, course_path, document, 2)
    if read_page:
        save_reading(library, course_path, first, pages['images'][0]['sha256'], reading(first))
    events, dispatches = [], []
    monkeypatch.setattr(module, 'host_script', lambda: Path(__file__))
    monkeypatch.setattr(module, 'CourseModelService', lambda **kwargs: SimpleNamespace(
        **kwargs, close=AsyncMock(), budget=SimpleNamespace(view=lambda: {})))

    async def answer(service, job, *args, **kwargs):
        service.before_request()
        dispatches.append(job)
        content = agent_content(job)
        assert content['visual_readings'] == {'pages_with_validated_readings': int(read_page), 'total_course_pages': 2}
        assert first.text not in json.dumps(content, ensure_ascii=False)
        assert 'image_path' not in json.dumps(content)
        functions, _ = course_tools(service, job)
        tools = {tool.name: tool for tool in functions}
        assert 'read_material_page' not in tools
        with pytest.raises(ValueError, match='上传许可已关闭'):
            service.before_image_request()
        speech = await tools['read_transcript_spans'].ainvoke({'ids': ['caption:1']})
        material = await tools['read_material_blocks'].ainvoke({'ids': ['block:' + first.id]})
        assert 'Full courseware' in speech and first.text in material
        return {'answer': '证据可用', 'refs': [{'id': 'caption:1', 'quote': 'Full courseware'}]}

    monkeypatch.setattr(module, 'run_course_agent', answer)

    async def scenario():
        worker = module.KnowledgeWorker(events.append)
        def raise_error(exc):
            raise exc
        worker.error = raise_error
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='coverage'))
        await worker.command(permission(worker, materials=True))
        with pytest.raises(ValueError, match='请先允许'):
            await worker.command(dict(operation=operation, question='老师怎么说？'))
        assert not dispatches
        await worker.command(permission(worker, materials=False))
        await worker.command(permission(worker, notes=True))
        for full_task in ('notes', 'organize'):
            with pytest.raises(ValueError, match='全页视觉读取'):
                await worker.command(dict(operation=full_task))
        await worker.command(dict(operation=operation, question='老师怎么说？'))
        await worker.task
        assert len(dispatches) == 1 and not [e for e in events if e['type'] == 'error'], events
        if operation == 'chat':
            assert worker.store.conversation(worker.manifest['course_id'])[0]['answer'] == '证据可用'
        else:
            assert any(e.get('answer') == '证据可用' for e in events)
            assert worker.store.conversation(worker.manifest['course_id']) == []
    asyncio.run(scenario())


@pytest.mark.p1
@pytest.mark.parametrize('failure', ['budget', 'empty', 'no_reduction'])
def test_failed_dsh_summary_never_dispatches_answer(failure, dsh_runtime):
    from langchain_core.messages import AIMessage
    from test_knowledge_api import ScriptedModel

    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.dsh_chat import run_course_agent
    from linguaflow.knowledge.schemas import NoteJob

    turns = [dict(question='Earlier?', answer='Course history. ' * 250, refs=[])]
    job = NoteJob('sample', 'epoch', 0, {}, (), question='Why?', mode='question')
    expected = {'budget': '预算', 'empty': '有效的对话摘要', 'no_reduction': '更短的摘要'}
    async def scenario():
        model = ScriptedModel(responses=[AIMessage(content='' if failure == 'empty' else 'Long summary. ' * 500)])
        service = CourseModelService(model=model)
        if failure == 'budget':
            service.budget.max_requests = 1
        try:
            with pytest.raises(ValueError, match=expected[failure]):
                await run_course_agent(service, job, turns)
            assert service.budget.calls == (0 if failure == 'budget' else 1)
        finally:
            await service.close()
    asyncio.run(scenario())


@pytest.mark.p1
def test_question_notes_are_read_on_demand_and_stale_edits_are_excluded(tmp_path):
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, 'lecture')
    store = KnowledgeStore(library.root, library.directory(item['id']), item['id'])
    captions = [Caption(i, i, i+1, f'original source {i}', 'en') for i in range(1, 5)]
    store.saved(captions, authoritative=True)
    notes = [dict(id=f'n{i}', section='课堂讲述', text=f'private note {i}', origin='lecture',
                  refs=[{'id': f'caption:{i}', 'quote': c.source}]) for i, c in enumerate(captions, 1)]
    store.publish(store.make_job(), {'upserts': notes, 'delete_note_ids': []})
    for note in notes:
        store.edit_note(note['id'], note['text'])
    store.observe(replace(captions[-1], source='changed but not saved'))
    job = store.make_job(question='a completely unrelated question', mode='question')
    assert [n['id'] for n in job.notes] == ['n1', 'n2', 'n3']
    assert 'caption:4' not in job.sources
    content = agent_content(job)
    assert content['first_note_sections'] == ('课堂讲述',)
    assert all(text not in json.dumps(content, ensure_ascii=False)
               for text in ('private note', 'original source', 'changed but not saved'))


@pytest.mark.p1
@pytest.mark.parametrize('large_answer', [False, True])
def test_dsh_summarizes_old_turns_and_keeps_recent_pairs_and_evidence(monkeypatch, dsh_runtime, large_answer):
    pytest.importorskip('langchain_core')
    from test_knowledge_api import _responses_fixture

    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.dsh_chat import context_messages, run_course_agent
    from linguaflow.knowledge.schemas import NoteJob
    from linguaflow.model_routes import ModelRoute

    turns = [dict(question=f'追问{i:02d}', answer=f'答复{i:02d}', refs=[]) for i in range(20)]
    turns[0]['answer'] += '，最初选了玻璃。' + ('测' * 5850 if large_answer else '')
    turns[2]['answer'] += '，因透光要求改用石英。'
    assert len(context_messages(turns)) == 40
    sections = tuple(('课程中的实验方法和课堂讨论' * 10)[:117] + str(i) for i in range(10))
    question = ('请回顾课堂示例。' * 115)[:800]
    sources = {f'caption:{i}': dict(kind='caption', start=i, end=i+1, text=f'实验结果{i}')
               for i in range(1, 16)}
    job = NoteJob('job', 'epoch', 0, sources, sections, question=question, mode='question')
    route = ModelRoute('course', 'OpenAI', 'openai', 'https://api.openai.com/v1', 'gpt-6.1-terra', 'offline')
    answer = {'answer': '查到课堂示例。', 'refs': [{'id': 'caption:4', 'quote': '实验结果4'}]}
    checks = []
    summary_inputs = []
    summary = '透光要求使选材由玻璃改为石英。'

    def respond(requests):
        body = requests[-1]
        content = json.dumps(body['input'], ensure_ascii=False)
        if not body.get('tools') and 'Summarize the course' in content:
            summary_inputs.append(content)
            assert question not in content
            text = summary if '因透光要求改用石英' in content else '最初为玻璃。'
            return [dict(type='message', id='summary', role='assistant', status='completed', content=[
                {'type': 'output_text', 'text': text, 'annotations': []}])], None
        if len(requests) == len(summary_inputs) + 1:
            assert len(checks) == len(requests)
            assert summary_inputs and ('最初选了玻璃' in ''.join(summary_inputs))
            assert '<compacted-summary>' in content and summary in content
            questions_kept = [i for i, turn in enumerate(turns) if turn['question'] in content]
            answers_kept = [i for i, turn in enumerate(turns) if turn['answer'] in content]
            assert questions_kept and questions_kept[0] > 0
            assert questions_kept == answers_kept == list(range(questions_kept[0], 20))
            assert question in content and '实验结果4' not in content
            assert any(tool['name'] == 'read_transcript_spans' for tool in body['tools'])
            tool_call = dict(type='function_call', id='fc_lookup', call_id='lookup', name='read_transcript_spans',
                             arguments=json.dumps({'ids': ['caption:4']}), status='completed')
            if large_answer:
                return [dict(type='reasoning', id='rs_big', summary=[], encrypted_content='abc' * 6000), tool_call], None
            return [tool_call], None
        assert summary in content and turns[0]['question'] not in content and turns[0]['answer'] not in content
        assert '实验结果4' in content and turns[-1]['question'] in content and turns[-1]['answer'] in content
        return [dict(type='message', id='msg', role='assistant', status='completed', content=[
            {'type': 'output_text', 'text': json.dumps(answer), 'annotations': []}])], None

    requests = _responses_fixture(monkeypatch, respond)
    async def scenario():
        service = CourseModelService(route, before_request=lambda: checks.append(True))
        activity = []
        try:
            assert await run_course_agent(service, job, turns, on_activity=activity.append) == answer
            assert len(summary_inputs) >= (2 if large_answer else 1)
            if large_answer:
                assert sum(part.count('测') for part in summary_inputs) == 5850
            assert activity.count('model') == len(requests)
            assert len(requests) == service.budget.calls == len(summary_inputs) + 2
            assert service.budget.tokens == len(requests) * 15 and not service.budget.uncertain
        finally:
            await service.close()
    asyncio.run(scenario())
