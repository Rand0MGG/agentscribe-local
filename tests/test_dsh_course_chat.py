"""Real bundled Electron + DSH loop with an offline scripted model and recording-owned evidence."""
import asyncio
import hashlib
import json

import pytest

from linguaflow.core import Caption
from linguaflow.knowledge.dsh_chat import evidence_scope
from linguaflow.knowledge.storage import KnowledgeStore
from linguaflow.library import Library


@pytest.mark.p0
def test_persisted_chat_context_is_bound_to_recording_course_and_source_versions(tmp_path):
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, 'lecture')
    store = KnowledgeStore(library.root, library.directory(item['id']), item['id'])
    caption = Caption(1, 0, 2, 'confirmed source', 'en')
    store.saved([caption], authoritative=True)
    job = store.make_job('course-v1', 'What source?', 'question')
    scope = evidence_scope(job, False)
    reply = {'answer': 'Source.', 'refs': [{'id': 'caption:1', 'quote': 'confirmed source'}]}
    store.save_turn(job, 'course', scope, reply)
    reopened = KnowledgeStore(library.root, library.directory(item['id']), item['id'])
    assert reopened.conversation('course', scope)[0]['sources']['caption:1']['start'] == 0
    assert reopened.conversation('other') == []
    other_recording = library.create(item['folder'], {}, 'another lecture')
    separate = KnowledgeStore(library.root, library.directory(other_recording['id']), other_recording['id'])
    assert separate.conversation('course') == []
    reopened.saved([Caption(1, 0, 2, 'corrected source', 'en')], authoritative=True)
    updated = reopened.make_job('course-v1', 'And now?', 'question')
    assert reopened.conversation('course', evidence_scope(updated, False)) == []
    assert reopened.conversation('course', evidence_scope(job, True)) == []
    with pytest.raises(ValueError):
        store.save_turn(job, 'course', scope, reply)
    assert len(reopened.conversation('course')) == 1


@pytest.mark.p0
def test_two_connections_route_same_model_without_reusing_grants_or_history(tmp_path, monkeypatch, dsh_runtime):
    import httpx
    from test_api_connections import MemoryKeyring

    from linguaflow import api_connections
    from linguaflow.api_connections import LEGACY_ROUTE, APIConnections
    from linguaflow.knowledge.session import write_manifest
    from linguaflow.knowledge.worker import KnowledgeWorker

    registry = APIConnections(tmp_path / 'connections.sqlite', keyring=MemoryKeyring())
    registry.save(id=LEGACY_ROUTE.connection_id, name='DS', provider='deepseek', api_key='first-key')
    second = registry.save(name='OpenAI', provider='openai', api_key='second-key')['saved_id']
    shared_id = LEGACY_ROUTE.model
    monkeypatch.setattr(api_connections, '_discover_models', lambda *args: [shared_id])
    registry.refresh(second)
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, 'lecture')
    library.save(item, [Caption(1, 0, 2, 'prism', 'en')], 'complete')
    events, requests = [], []
    destinations = {'api.deepseek.com': 'first-key', 'api.openai.com': 'second-key'}

    async def respond(request):
        host = request.url.host
        assert request.headers['authorization'] == 'Bearer ' + destinations[host]
        data = json.loads(request.content)
        assert data['model'] == shared_id and request.url.path.endswith('/chat/completions')
        requests.append((host, data))
        answer = {'answer': f'answered by {host}', 'refs': [{'id': 'caption:1', 'quote': 'prism'}]}
        if data['messages'][-1]['role'] == 'tool':
            assert 'prism' in data['messages'][-1]['content']
            message = {'role': 'assistant', 'content': json.dumps(answer)}
            reason = 'stop'
            if len(requests) == 6:
                # Both changes finish before the response is delivered.
                registry.select(LEGACY_ROUTE.connection_id, shared_id)
                registry.select(second, shared_id)
        else:
            message = {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'read', 'type': 'function',
                'function': {'name': 'read_transcript_spans', 'arguments': '{"ids":["caption:1"]}'}}]}
            reason = 'tool_calls'
        return httpx.Response(200, json={'id': 'local', 'object': 'chat.completion', 'created': 0,
            'model': shared_id, 'choices': [{'index': 0, 'finish_reason': reason, 'message': message}],
            'usage': {'prompt_tokens': 40, 'completion_tokens': 20, 'total_tokens': 60}})

    class OfflineClient(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', OfflineClient)

    async def scenario():
        worker = KnowledgeWorker(events.append, connections=registry)
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='routes'))
        first_target = events[-1]['model_target']
        # Existing installations stored just this boolean for the original DeepSeek.
        write_manifest(library, {**worker.manifest, 'notes_cloud': True})
        await worker.command(dict(operation='chat', question='First question'))
        await worker.task
        registry.select(second, shared_id)
        await worker.command(dict(operation='view'))
        second_target = events[-1]['model_target']
        assert second_target != first_target and not events[-1]['manifest']['notes_cloud']
        with pytest.raises(ValueError, match='允许'):
            await worker.command(dict(operation='chat', question='Should stay local'))
        with pytest.raises(ValueError, match='连接已变化'):
            await worker.command(dict(operation='permission', materials=True, notes=True, model_target=first_target))
        await worker.command(dict(operation='permission', materials=False, notes=True, model_target=second_target))
        for question in ['Second question', 'Question interrupted by switching twice']:
            await worker.command(dict(operation='chat', question=question))
            await worker.task
        assert [host for host, data in requests] == ['api.deepseek.com'] * 2 + ['api.openai.com'] * 4, events
        assert 'First question' not in json.dumps(requests[2][1])
        assert 'answered by api.deepseek.com' not in json.dumps(requests[2][1])
        assert 'Second question' in json.dumps(requests[4][1])
        history = worker.store.conversation(worker.manifest['course_id'])
        assert [row['answer'] for row in history] == ['answered by api.deepseek.com', 'answered by api.openai.com']
        assert any('模型已变化' in event.get('message', '') for event in events)

    asyncio.run(scenario())


@pytest.mark.p0
def test_real_dsh_question_reads_evidence_then_resumes_and_rejects_bad_quotes(tmp_path, monkeypatch, dsh_runtime):
    from langchain_core.messages import AIMessage
    from pydantic import Field
    from test_knowledge_api import ScriptedModel

    import linguaflow.knowledge.worker as module
    from linguaflow.knowledge.api import CourseModelService

    class Model(ScriptedModel):
        conversation_inputs: list = Field(default_factory=list)

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            self.conversation_inputs.append([(m.type, m.content) for m in messages])
            return super()._generate(messages, stop, run_manager, **kwargs)

    quote = 'gradient descent'
    first = json.dumps({'answer': 'first answer', 'refs': [{'id': 'caption:1', 'quote': quote}]})
    model = Model(responses=[
        AIMessage(content='', tool_calls=[{'name': 'read_transcript_spans', 'args': {'ids': ['caption:1']}, 'id': 'r1'}]),
        AIMessage(content=first), AIMessage(content=first),
        AIMessage(content=first.replace(quote, 'invented')),
        AIMessage(content='malformed private provider output'),
        AIMessage(content='', tool_calls=[{'name': 'outside_course', 'args': {}, 'id': 'blocked'}])])
    monkeypatch.setattr(module, 'CourseModelService', lambda **kwargs: CourseModelService(model=model, **kwargs))
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, 'lecture')
    library.save(item, [Caption(1, 0, 1, quote, 'en')], 'complete')
    events = []

    async def run():
        command = dict(operation='open', root=str(library.root), identifier=item['id'], folder_id=item['folder'])
        worker = module.KnowledgeWorker(events.append)
        def unexpected_error(error):
            raise error
        worker.error = unexpected_error
        await worker.command(dict(command, epoch='first'))
        with pytest.raises(ValueError, match='允许'):
            await worker.command(dict(operation='chat', question='What method?'))
        await worker.command(dict(operation='permission', materials=False, notes=True))
        await worker.command(dict(operation='chat', question='What method?'))
        await worker.task
        assert worker.store.conversation(worker.manifest['course_id']), events[-3:]
        reopened = module.KnowledgeWorker(events.append)
        await reopened.command(dict(command, epoch='second'))
        turn = events[-1]['conversation'][0]
        assert turn['answer'] == 'first answer'
        assert turn['activity'] == ['model', 'read_transcript_spans', 'model']
        trace = [e for e in events if e['type'] == 'chat_trajectory']
        assert trace and trace[-1]['count'] == turn['trajectory_count']
        assert all(e['turn_id'] == turn['id'] and 'text' not in e for e in trace)
        rows, offset = '', 0
        while offset is not None:
            await reopened.command(dict(operation='trajectory', session_id=item['id'], course_id=turn['course_id'],
                                        turn_id=turn['id'], request='reopened-view', offset=offset))
            page = events[-1]
            rows += page['text']
            offset = page['next_offset']
        native_events = [json.loads(line) for line in rows.split('\n') if line]
        assert len(native_events) == turn['trajectory_count']
        assert native_events[-1]['type'] == 'turn/end'
        assert any(e['type'].startswith('tool/') for e in native_events)
        assert [event['action'] for event in events if event['type'] == 'chat_activity'] == turn['activity']
        for question in ('Tell me more.', 'Bad quote?', 'Malformed reply?', 'Unknown tool?'):
            await reopened.command(dict(operation='chat', question=question))
            await reopened.task
        assert [t['question'] for t in reopened.store.conversation(reopened.manifest['course_id'])] == [
            'What method?', 'Tell me more.']
        errors = [event['message'] for event in events if event['type'] == 'error']
        assert len(errors) == 3 and '引用无效' in errors[0] and '完整' in errors[1] and '未授权' in errors[2]
        assert all('private provider output' not in error for error in errors)
        model.responses.append(AIMessage(content=first))
        await reopened.command(dict(operation='question', question='A separate question?'))
        await reopened.task
        answer_event = next(e for e in reversed(events) if e['type'] == 'answer')
        assert answer_event['answer'] == 'first answer' and answer_event['sources']['caption:1']['start'] == 0
        assert not any(kind == 'ai' for kind, _ in model.conversation_inputs[-1])
        assert len(reopened.store.conversation(reopened.manifest['course_id'])) == 2
        assert ('ai', 'first answer\n引用 ID：caption:1') in model.conversation_inputs[2]
        assert any(kind == 'tool' and quote in content for kind, content in model.conversation_inputs[1])

    asyncio.run(run())


@pytest.mark.p0
@pytest.mark.parametrize('action', ['cancel', 'external_revoke'])
@pytest.mark.parametrize('summarizing', [False, True])
def test_inflight_dsh_cancellation_or_revocation_reaps_host_and_publishes_nothing(
        tmp_path, monkeypatch, dsh_runtime, action, summarizing):
    from langchain_core.messages import AIMessage
    from test_knowledge_api import ScriptedModel

    import linguaflow.knowledge.worker as module
    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.session import write_manifest
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, 'lecture')
    library.save(item, [Caption(1, 0, 1, 'lecture', 'en')], 'complete')
    events, hosts = [], []
    spawn = asyncio.create_subprocess_exec

    async def capture_host(*args, **kwargs):
        host = await spawn(*args, **kwargs)
        hosts.append(host)
        return host

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', capture_host)

    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        class HeldModel(ScriptedModel):
            async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                assert ('Summarize the course' in messages[0].content) == summarizing
                started.set()
                await release.wait()
                return self._generate(messages, stop, run_manager, **kwargs)

        reply = AIMessage(content='Earlier course decision.') if summarizing else AIMessage(content='', tool_calls=[
            {'name': 'read_transcript_spans', 'args': {'ids': ['caption:1']}, 'id': 'r'}])
        model = HeldModel(responses=[reply, AIMessage(content='must not be sent')])
        monkeypatch.setattr(module, 'CourseModelService', lambda **kwargs: CourseModelService(model=model, **kwargs))
        worker = module.KnowledgeWorker(events.append)
        await worker.command(dict(operation='open', root=str(library.root), identifier=item['id'],
                                  folder_id=item['folder'], epoch='test'))
        await worker.command(dict(operation='permission', materials=False, notes=True))
        course = worker.manifest['course_id']
        if summarizing:
            route = worker.connections.current()
            job = worker.store.make_job(worker.course_version(route), 'Earlier?', 'question')
            scope = evidence_scope(job, worker.images_allowed(module.recipient(route)), route)
            worker.store.save_turn(job, course, scope, {'answer': 'Course history. ' * 250, 'refs': []})
        before = worker.store.conversation(course)
        await worker.command(dict(operation='chat', question='What?'))
        await asyncio.wait_for(started.wait(), 10)
        if action == 'external_revoke':
            write_manifest(library, {**worker.manifest, 'notes_cloud': False})
        else:
            cancel_index = len(events)
            await worker.command({'operation': 'cancel'})
        release.set()
        await asyncio.wait_for(worker.task, 10)
        assert worker.store.conversation(course) == before
        assert len(hosts) == 1 and hosts[0].returncode is not None
        assert len(model.responses) == (1 if action == 'external_revoke' else 2)
        assert any(('许可已关闭' if action == 'external_revoke' else '取消') in e.get('message', '') for e in events)
        if action == 'cancel':
            terminal = [e for e in events[cancel_index:] if e.get('busy') is False]
            assert len(terminal) == 1 and '取消' in terminal[0]['message']
            assert terminal[0] == events[-1]

    asyncio.run(run())


@pytest.mark.p1
@pytest.mark.parametrize('allow_image', [False, True])
def test_dsh_rechecks_image_permission_and_charges_every_provider_request(tmp_path, monkeypatch, dsh_runtime, allow_image):
    import httpx
    from test_knowledge_visual import png

    import linguaflow.knowledge.api as api
    from linguaflow.knowledge.dsh_chat import run_course_agent
    from linguaflow.knowledge.schemas import NoteJob
    path = tmp_path / 'page.png'
    path.write_bytes(png())
    key = 'block:doc:1:visual'
    requests, checks, image_checks = [], [], []

    def respond(request):
        assert request.headers['user-agent'].startswith('AgentScribe/')
        body = json.loads(request.content)
        requests.append(body)
        message = {'role': 'assistant'}
        if len(requests) == 1:
            message.update(content='', tool_calls=[dict(id='bad-page', type='function', function={
                'name': 'read_material_page', 'arguments': '{'}), dict(id='lookup', type='function', function={
                'name': 'search_course_materials', 'arguments': '{"query":"triangle"}'}),
                dict(id='null-notes', type='function', function={'name': 'read_section_notes', 'arguments': 'null'}),
                dict(id='list-notes', type='function', function={'name': 'read_section_notes', 'arguments': '["n"]'})])
        elif len(requests) == 2:
            assert 'image_url' not in json.dumps(body['messages'])
            attempt, diagnostic, lookup, null_notes, list_notes = body['messages'][-5:]
            assert [call['id'] for call in attempt['tool_calls']] == ['bad-page', 'lookup', 'null-notes', 'list-notes']
            assert [call['function']['arguments'] for call in attempt['tool_calls'][-2:]] == ['null', '["n"]']
            assert diagnostic['tool_call_id'] == 'bad-page' and 'invalid arguments' in diagnostic['content'].lower()
            assert 'is_error' not in diagnostic
            assert lookup['tool_call_id'] == 'lookup' and json.loads(lookup['content'])[0]['id'] == key
            assert null_notes['tool_call_id'] == 'null-notes' and 'invalid arguments' in null_notes['content'].lower()
            assert list_notes['tool_call_id'] == 'list-notes' and 'invalid arguments' in list_notes['content'].lower()
            message.update(content='', tool_calls=[dict(id='p', type='function', function={
                'name': 'read_material_page', 'arguments': json.dumps({'identifier': key})})])
        else:
            message.update(content=json.dumps({'answer': 'Triangle', 'refs': [{'id': key, 'quote': 'triangle'}]}))
        return httpx.Response(200, json={'id': 'offline', 'object': 'chat.completion', 'created': 0,
            'model': 'deepseek-flash', 'choices': [{'index': 0, 'finish_reason': 'tool_calls' if len(requests)<=2 else 'stop',
                'message': message}], 'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}})

    class OfflineClient(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', OfflineClient)
    from dataclasses import replace
    route = replace(api.LEGACY_ROUTE, api_key='offline-test')

    def guard_image():
        image_checks.append(True)
        if not allow_image:
            raise ValueError('课件图像许可已关闭。')

    async def run():
        source = dict(kind='block', text='triangle', page=1, title='geometry', evidence_type='visual',
                      image_path=str(path), image_hash=hashlib.sha256(path.read_bytes()).hexdigest())
        job = NoteJob('job', 'epoch', 0, {key: source}, ('课堂讲述',), question='Explain.', mode='question')
        service = api.CourseModelService(route, images_enabled=True, before_request=lambda: checks.append(True),
                                      before_image_request=guard_image)
        try:
            if allow_image:
                assert (await run_course_agent(service, job, []))['answer'] == 'Triangle'
                assert any(isinstance(m['content'], list) and any(p['type']=='image_url' for p in m['content'])
                           for m in requests[-1]['messages'])
            else:
                with pytest.raises(ValueError, match='许可已关闭'):
                    await run_course_agent(service, job, [])
            assert len(checks) == 3 and len(image_checks) == 1
            assert len(requests) == service.budget.calls == (3 if allow_image else 2)
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.p1
@pytest.mark.parametrize('large_settlement', [False, True])
def test_stateless_responses_chat_replays_reasoning_and_tool_results(monkeypatch, dsh_runtime, large_settlement):
    import httpx

    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.dsh_chat import run_course_agent
    from linguaflow.knowledge.schemas import NoteJob
    from linguaflow.model_routes import ModelRoute

    route = ModelRoute('course', 'OpenAI', 'openai', 'https://api.openai.com/v1', 'gpt-6.1-terra', 'offline-test-secret')
    answer = {'answer': 'Red and blue.', 'refs': [{'id': 'caption:1', 'quote': 'red spectrum'}]}
    # One valid model RPC may produce a larger native event when its timed stream
    # and its final message both carry the same text. Exercise the Python receiver.
    final_text = json.dumps(answer) + (' ' * 1100000 if large_settlement else '')
    reasoning = {'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'encrypted_content': 'opaque-reasoning-fixture'}
    calls = [{'type': 'function_call', 'id': f'fc_{n}', 'call_id': f'call_{n}',
              'name': 'read_transcript_spans', 'arguments': json.dumps({'ids': [f'caption:{n}']}),
              'status': 'completed'} for n in (1, 2)]
    requests = []
    spawn = asyncio.create_subprocess_exec

    async def observe_host(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        write = process.stdin.write

        def audit_frame(data):
            assert b'opaque-reasoning-fixture' not in data
            assert route.base_url.encode() not in data
            assert route.api_key.encode() not in data
            frame = json.loads(data)
            if frame['type'] == 'run':
                assert frame['model'] == route.model
            return write(data)
        monkeypatch.setattr(process.stdin, 'write', audit_frame)
        return process

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', observe_host)

    def respond(request):
        assert str(request.url) == 'https://api.openai.com/v1/responses'
        body = json.loads(request.content)
        requests.append(body)
        assert body['store'] is False and 'reasoning.encrypted_content' in body['include']
        assert not body.get('stream')
        if len(requests) == 1:
            output = [reasoning, *calls]
        else:
            items = body['input']
            assert reasoning in items
            assert [item['call_id'] for item in items if item.get('type') == 'function_call'] == ['call_1', 'call_2']
            results = {item['call_id']: item['output'] for item in items if item.get('type') == 'function_call_output'}
            assert 'red spectrum' in results['call_1'] and 'blue spectrum' in results['call_2']
            output = [{'type': 'message', 'id': 'msg_2', 'role': 'assistant', 'status': 'completed',
                       'content': [{'type': 'output_text', 'text': final_text, 'annotations': []}]}]
        return httpx.Response(200, json={'object': 'response', 'id': f'resp_{len(requests)}', 'created_at': 1,
            'model': route.model, 'status': 'completed', 'output': output,
            'usage': {'input_tokens': 80, 'output_tokens': 20, 'total_tokens': 100,
                      'input_tokens_details': {'cached_tokens': 7}, 'output_tokens_details': {'reasoning_tokens': 5}}})

    class OfflineClient(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', OfflineClient)

    async def scenario():
        sources = {f'caption:{n}': {'kind': 'caption', 'text': color + ' spectrum', 'source_version': 1}
                   for n, color in enumerate(('red', 'blue'), start=1)}
        service = CourseModelService(route)
        try:
            events = []
            job = NoteJob('id', 'epoch', 0, sources, (), question='Colors?', mode='question')
            assert await run_course_agent(service, job, on_trajectory=events.append) == answer
            assert [event['seq'] for event in events] == list(range(events[0]['seq'], events[-1]['seq'] + 1))
            assert events[-1]['type'] == 'turn/end' and events[-1]['data']['reason']['kind'] == 'completed'
            header = next(event['data']['header']['config'] for event in events if event['type'] == 'request/header')
            assert (header['provider'], header['model']) == ('course', route.model)
            assert [event['data']['callId'] for event in events if event['type'] == 'tool/call'] == ['call_1', 'call_2']
            settlements = [event['data'] for event in events if event['type'] == 'assistant/message']
            assert settlements[-1]['message']['content'][0]['text'] == final_text
            assert [record['chunk']['type'] for record in settlements[-1]['stream']] == [
                'block-start', 'block-end', 'usage', 'finish']
            assert [entry['usage'] for entry in settlements] == [
                dict(inputTokens=73, outputTokens=20, cacheReadTokens=7, reasoningTokens=5, totalTokens=100)] * 2
            assert 'opaque-reasoning-fixture' not in json.dumps(events)
            assert len(requests) == service.budget.calls == 2
            assert service.budget.tokens == 200 and not service.budget.uncertain
        finally:
            await service.close()
    asyncio.run(scenario())


@pytest.mark.p1
@pytest.mark.parametrize(('bad_args', 'compact'), [('{', False), ('{"ids":"wrong type"}', True)])
def test_responses_course_tool_corrects_invalid_arguments_before_reading(monkeypatch, dsh_runtime, bad_args, compact):
    from dataclasses import replace

    from test_knowledge_api import _responses_fixture

    from linguaflow.knowledge.api import LEGACY_ROUTE, CourseModelService
    from linguaflow.knowledge.dsh_chat import run_course_agent
    from linguaflow.knowledge.schemas import NoteJob

    route = replace(LEGACY_ROUTE, provider='openai', base_url='https://api.openai.com/v1',
                    model='gpt-6.1-terra', api_key='offline')
    answer = {'answer': 'Tuesday.', 'refs': [{'id': 'caption:1', 'quote': 'on Tuesday'}]}
    def call(call_id, arguments):
        return {'type': 'function_call', 'id': 'fc_' + call_id, 'call_id': call_id, 'status': 'completed',
                'name': 'read_transcript_spans', 'arguments': arguments}

    def respond(requests):
        inputs = requests[-1]['input']
        body = json.dumps(inputs)
        if len(requests) == 1:
            reasoning = {'type': 'reasoning', 'id': 'rs_wrong', 'summary': [],
                         'encrypted_content': 'opaque' * (3000 if compact else 1)}
            return [reasoning, call('bad', bad_args)], None
        assert 'invalid arguments' in body.lower()
        assert 'is_error' not in body
        if compact:
            assert 'Not course evidence' in body and 'opaque' not in body
        else:
            assert any(row.get('call_id') == 'bad' and row.get('arguments') == bad_args for row in inputs)
            assert any(row.get('type') == 'function_call_output' and row.get('call_id') == 'bad' for row in inputs)
        if len(requests) == 2:
            assert 'on Tuesday' not in body
            return [call('fixed', '{"ids":["caption:1"]}')], None
        assert 'on Tuesday' in body
        if not compact:
            receipt = next(row['output'] for row in inputs if row.get('type') == 'function_call_output'
                           and row.get('call_id') == 'fixed')
            assert json.loads(receipt)['caption:1']['text'] == 'Meet on Tuesday'
        return [{'type': 'message', 'role': 'assistant', 'id': 'msg', 'status': 'completed', 'content': [
            {'type': 'output_text', 'text': json.dumps(answer), 'annotations': []}]}], None

    requests = _responses_fixture(monkeypatch, respond)
    async def scenario():
        checks, activity, events = [], [], []
        service = CourseModelService(route, before_request=lambda: checks.append(True))
        service.budget.max_requests = 3
        job = NoteJob('id', 'epoch', 0, {'caption:1': {'kind': 'caption', 'text': 'Meet on Tuesday'}},
                      (), question='Which day?', mode='question')
        try:
            assert await run_course_agent(service, job, on_activity=activity.append, on_trajectory=events.append) == answer
            assert activity.count('read_transcript_spans') == 1
            assert len(requests) == service.budget.calls == 3
            assert len(checks) == len(requests) + int(compact)
            bad, fixed = [event['data'] for event in events if event['type'] == 'tool/result']
            assert bad['error']['code'] == 'INVALID_ARGS' and not bad.get('meta')
            assert fixed['meta']['source_ids'] == ['caption:1']
        finally:
            await service.close()
    asyncio.run(scenario())


@pytest.mark.p1
@pytest.mark.parametrize('arguments', ['null', '[]', '["private-input"]', None, {'private-input': True}, 'omit-field'])
def test_responses_nonobject_arguments_rejected_by_sdk_do_not_retry_or_run_tools(monkeypatch, dsh_runtime, arguments):
    from dataclasses import replace

    from test_knowledge_api import _responses_fixture

    from linguaflow.knowledge.api import LEGACY_ROUTE, CourseModelService
    from linguaflow.knowledge.dsh_chat import run_course_agent
    from linguaflow.knowledge.schemas import NoteJob

    def respond(requests):
        assert len(requests) == 1
        call = {'type': 'function_call', 'name': 'read_section_notes', 'id': 'fc_1', 'call_id': 'c1',
                'status': 'completed'}
        if arguments != 'omit-field':
            call['arguments'] = arguments
        return [call], None

    requests = _responses_fixture(monkeypatch, respond)
    async def run():
        route = replace(LEGACY_ROUTE, provider='openai', base_url='https://api.openai.com/v1',
                        model='gpt-6.1-terra', api_key='offline')
        activity = []
        service = CourseModelService(route)
        try:
            with pytest.raises(ValueError, match='JSON 对象') as caught:
                await run_course_agent(service, NoteJob('id', 'epoch', 0, {}, (), question='Q?', mode='question'),
                                       on_activity=activity.append)
            assert 'private-input' not in str(caught.value)
            assert activity == ['model'] and len(requests) == service.budget.calls == 1
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.p1
@pytest.mark.parametrize(('mode', 'next_lookup'), [('question', None), ('question', 'caption:2'),
                                                ('question', 'caption:1'), ('organize', None)])
def test_agent_retains_evidence_and_scope_within_remaining_budget(monkeypatch, dsh_runtime, next_lookup, mode):
    from test_knowledge_api import _responses_fixture

    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.dsh_chat import run_course_agent
    from linguaflow.knowledge.schemas import NoteJob
    from linguaflow.model_routes import ModelRoute

    route = ModelRoute('course', 'OpenAI', 'openai', 'https://api.openai.com/v1', 'gpt-6.1-terra', 'offline')
    old_note = {'id': 'old-color', 'text': 'It was blue.', 'section': 'Optics'}
    refs = [{'id': 'caption:1', 'quote': 'red spectrum'}]
    answer = ({'upserts': [{**old_note, 'text': 'Red.', 'origin': 'lecture', 'refs': refs}], 'delete_note_ids': []}
              if mode == 'organize' else {'answer': 'Red.', 'refs': refs})

    def respond(requests):
        if len(requests) == 1:
            return [{'type': 'reasoning', 'id': 'rs_big', 'summary': [], 'encrypted_content': 'abc' * 6000},
                    {'type': 'function_call', 'id': 'fc', 'call_id': 'c', 'name': 'read_transcript_spans',
                     'arguments': '{"ids":["caption:1"]}', 'status': 'completed'}], None
        request = requests[-1]
        assert 'rs_big' not in json.dumps(request['input'])
        if mode == 'organize':
            batch = json.loads(next(item['content'] for item in request['input'] if item['role'] == 'user'))
            assert batch['old_notes'] == [old_note] and batch['allowed_sections'] == ['Optics']
        content = json.dumps(request['input'])
        assert 'Which color?' in content and 'red spectrum' in content and 'caption:1' in content
        assert 'total_course_pages' in content and 'pages_with_validated_readings' in content
        if len(requests) == 2:
            assert 'unread source text' not in content
            if next_lookup:
                assert request['tools']
                return [{'type': 'function_call', 'id': 'fc2', 'call_id': 'c2', 'name': 'read_transcript_spans',
                         'arguments': json.dumps({'ids': [next_lookup]}), 'status': 'completed'}], None
        else:
            assert len(requests) == 3 and 'read_transcript_spans' in content
            assert ('unread source text' in content) == (next_lookup == 'caption:2')
        assert not request.get('tools')
        return [{'type': 'message', 'role': 'assistant', 'id': 'out', 'status': 'completed',
                 'content': [{'type': 'output_text', 'text': json.dumps(answer), 'annotations': []}]}], None

    requests = _responses_fixture(monkeypatch, respond)
    checks = []

    async def scenario():
        job = NoteJob('id', 'epoch', 0, {'caption:1': {'kind': 'caption', 'text': 'red spectrum'},
                                        'caption:2': {'kind': 'caption', 'text': 'unread source text'}},
                      ('Optics',), (old_note,), question='Which color?', mode=mode, visual_coverage=(0, 2))
        service = CourseModelService(route, before_request=lambda: checks.append(True))
        service.budget.max_requests = {None: 2, 'caption:2': 3, 'caption:1': 12}[next_lookup]
        try:
            assert await run_course_agent(service, job, []) == answer
            # The rejected oversized input never left the machine or consumed a reservation.
            assert len(checks) == len(requests) + 1
            assert len(requests) == service.budget.calls == (3 if next_lookup else 2)
            assert service.budget.tokens == 15 * len(requests)
        finally:
            await service.close()
    asyncio.run(scenario())


@pytest.mark.p1
def test_unresponsive_electron_chat_host_times_out_and_exits(tmp_path, monkeypatch, dsh_runtime):
    from test_knowledge_api import ScriptedModel

    import linguaflow.knowledge.dsh_chat as chat
    from linguaflow.knowledge.api import CourseModelService
    from linguaflow.knowledge.schemas import NoteJob
    stalled = tmp_path / 'stalled.cjs'
    stalled.write_text('process.stdin.resume(); setInterval(() => {}, 1000);', encoding='utf-8')
    monkeypatch.setattr(chat, 'host_script', lambda: stalled)
    monkeypatch.setattr(chat, 'TURN_TIMEOUT_SECONDS', .5)
    hosts = []
    spawn = asyncio.create_subprocess_exec

    async def capture_host(*args, **kwargs):
        host = await spawn(*args, **kwargs)
        hosts.append(host)
        return host
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', capture_host)

    async def run():
        service = CourseModelService(model=ScriptedModel())
        with pytest.raises(ValueError, match='对话超时'):
            await chat.run_course_agent(service, NoteJob('id', 'epoch', 0, {}, (), question='Q?', mode='question'), [])
        assert hosts[0].returncode is not None and service.budget.calls == 0
    asyncio.run(run())
