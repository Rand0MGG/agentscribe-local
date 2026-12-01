"""Offline SDK compatibility: real harness, scripted provider, no credentials/network/audio."""
import json
from dataclasses import replace

import pytest

pytest.importorskip('langchain_deepseek')
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from linguaflow.knowledge.api import CourseModelService, RequestBudget
from linguaflow.knowledge.dsh_chat import run_course_agent
from linguaflow.knowledge.schemas import NoteJob


class ScriptedModel(BaseChatModel):
    responses: list = Field(default_factory=list)
    seen_tools: list = Field(default_factory=list)

    @property
    def _llm_type(self):
        return 'deepseek'

    def _get_ls_params(self, **kwargs):
        return {**super()._get_ls_params(**kwargs), 'ls_provider': 'deepseek'}

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        message = self.responses.pop(0)
        message.usage_metadata = {'input_tokens': 50, 'output_tokens': 30, 'total_tokens': 80}
        return ChatResult(generations=[ChatGeneration(message=message)])

    def bind_tools(self, tools, **kwargs):
        names = [convert_to_openai_tool(tool)['function']['name'] for tool in tools]
        self.seen_tools.extend(names)
        return self.bind(tools=[convert_to_openai_tool(tool) for tool in tools], **kwargs)

    def get_num_tokens(self, text):
        return len(text.encode('utf-8'))


@pytest.mark.p0
def test_budget_before_dispatch_and_missing_usage():
    budget = RequestBudget()
    with pytest.raises(ValueError):
        budget.reserve('big', ['x' * 17000])
    assert budget.calls == 0
    budget.reserve('small', ['hello'])
    reservation = budget.tokens
    budget.finish('small', None)
    assert budget.uncertain and budget.tokens == reservation
    for index in range(11):
        budget.reserve(index, ['hi'])
        budget.finish(index, {'total_tokens': 10})
    with pytest.raises(ValueError):
        budget.reserve('13th', ['hi'])


@pytest.mark.p0
def test_real_harness_scoped_tool_roundtrip(dsh_runtime):
    model = ScriptedModel(responses=[
        AIMessage(content='', tool_calls=[{'name': 'read_transcript_spans', 'args': {'ids': ['caption:1']}, 'id': 'read'}]),
        AIMessage(content=json.dumps({'answer': '使用梯度下降。', 'refs': [{'id': 'caption:1', 'quote': 'gradient descent'}]}))])
    service = CourseModelService(model=model)
    job = NoteJob('job', 'epoch', 0, {'caption:1': {'text': 'Use gradient descent.', 'kind': 'caption',
                  'source_version': 1}}, ('课堂讲述',), question='What method?', mode='question')
    import asyncio
    result = asyncio.run(run_course_agent(service, job))
    assert result['refs'][0]['id'] == 'caption:1'
    assert set(model.seen_tools) == {'read_transcript_spans', 'read_material_blocks', 'read_section_notes',
                                     'search_course_materials', 'search_transcript_spans'}
    assert service.budget.calls == 2 and service.budget.tokens == 160


@pytest.mark.p2
def test_structured_response_and_bad_reference_rejected():
    from linguaflow.knowledge.schemas import DocumentBlock
    model = ScriptedModel(responses=[AIMessage(content=json.dumps({'terms': [{'canonical': 'invented',
        'aliases': [], 'refs': [{'id': 'doc:1', 'quote': 'real term'}]}]}))])
    import asyncio
    with pytest.raises(ValueError, match='术语未出现'):
        asyncio.run(CourseModelService(model=model).extract_terms([DocumentBlock('doc:1', 'doc', 1, '', 'real term', '1')]))


@pytest.mark.p0
def test_hallucinated_file_tool_cannot_execute(dsh_runtime):
    import asyncio
    model = ScriptedModel(responses=[AIMessage(content='', tool_calls=[
        {'name': 'read_file', 'args': {'file_path': '/outside-user-file'}, 'id': 'forbidden'}])])
    job = NoteJob('job', 'epoch', 0, {}, ('课堂讲述',), question='read file', mode='question')
    with pytest.raises(ValueError, match='未授权的工具'):
        asyncio.run(run_course_agent(CourseModelService(model=model), job))


@pytest.mark.p2
@pytest.mark.parametrize(('provider', 'url', 'model_id', 'vision'), [
    ('deepseek', 'https://api.deepseek.com', 'deepseek-flash', True),
    ('openai', 'https://api.openai.com/v1', 'gpt-4o', True),
    ('openai', 'https://gateway.example/v2', 'gpt-4o', False),
    ('openai', 'https://gateway.example/v2', 'gpt-6.1-terra', False),
])
def test_course_sdk_payload_usage_and_client_cleanup(monkeypatch, provider, url, model_id, vision):
    import asyncio

    import httpx

    import linguaflow.knowledge.api as api
    from linguaflow.knowledge.schemas import DocumentBlock
    async_client = httpx.AsyncClient
    captured = []
    def respond(request):
        captured.append(json.loads(request.content))
        assert str(request.url) == url + '/chat/completions'
        assert request.headers['authorization'] == f'Bearer key-{provider}'
        content = {'terms': [{'canonical': 'gradient descent', 'aliases': [],
                             'refs': [{'id': 'doc:1', 'quote': 'gradient descent'}]}]}
        return httpx.Response(200, json={'id': 'offline', 'object': 'chat.completion', 'created': 0,
            'model': model_id, 'choices': [{'index': 0, 'finish_reason': 'stop',
            'message': {'role': 'assistant', 'content': json.dumps(content)}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 30}})
    route = replace(api.LEGACY_ROUTE, provider=provider, base_url=url, model=model_id, api_key=f'key-{provider}')
    class OfflineClient(async_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', OfflineClient)
    async def scenario():
        service = CourseModelService(route)
        try:
            assert service.supports_images is vision
            if not vision:
                with pytest.raises(ValueError, match='视觉输入能力'):
                    service.user_content('page', [{}])
            result = await service.extract_terms([DocumentBlock('doc:1', 'doc', 1, '', 'gradient descent', '1')])
            assert result[0]['canonical'] == 'gradient descent'
            assert service.budget.calls == 1 and service.budget.tokens == 30
            assert not service.budget.view()['uncertain']
        finally:
            await service.close()
        assert service.http.is_closed and service.model.root_client.is_closed()
    asyncio.run(scenario())
    assert captured[0]['model'] == model_id
    if provider == 'deepseek':
        assert captured[0]['thinking']['type'] == 'disabled'
    else:
        assert 'thinking' not in captured[0] and captured[0]['max_completion_tokens'] == api.OUTPUT_TOKENS
    assert captured[0]['response_format'] == {'type': 'json_object'}


def _responses_fixture(monkeypatch, responder):
    import httpx
    requests = []
    def post(request):
        assert str(request.url) == 'https://api.openai.com/v1/responses'
        body = json.loads(request.content)
        assert body['store'] is False and body['include'] == ['reasoning.encrypted_content']
        assert 'previous_response_id' not in body
        assert body['max_output_tokens'] == 2048
        requests.append(body)
        output, details = responder(requests)
        return httpx.Response(200, json={'id': f'resp_{len(requests)}', 'object': 'response', 'created_at': 1,
            'model': body['model'], 'status': 'incomplete' if details else 'completed',
            'incomplete_details': details, 'output': output,
            'usage': {'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15}})
    class OfflineClient(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(post), **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', OfflineClient)
    return requests


@pytest.mark.p1
@pytest.mark.parametrize('reason', [None, 'max_output_tokens', 'content_filter'])
def test_responses_structured_uses_schema_and_checks_completion(monkeypatch, reason):
    import asyncio

    from linguaflow.knowledge.api import LEGACY_ROUTE, output_types
    route = replace(LEGACY_ROUTE, provider='openai', base_url='https://api.openai.com/v1',
                    model='gpt-6.1-terra-2026-11-01', api_key='offline')

    def respond(requests):
        fmt = requests[-1]['text']['format']
        assert fmt['name'] == 'CourseAnswer' and fmt['type'] == 'json_schema' and fmt['strict'] is True
        assert set(fmt['schema']['required']) == {'refs', 'answer'}
        def message(phase, text):
            return {'id': 'msg_' + phase, 'role': 'assistant', 'status': 'completed', 'type': 'message',
                    'phase': phase, 'content': [{'type': 'output_text', 'annotations': [], 'text': text}]}
        return [message('commentary', 'I will consult the evidence.'),
                message('final_answer', '{"answer":"ok","refs":[]}')], {'reason': reason} if reason else None
    _responses_fixture(monkeypatch, respond)
    async def run():
        service = CourseModelService(route)
        try:
            call = service.structured(output_types()[2], 'Read.', 'Example.')
            if reason:
                with pytest.raises(ValueError, match='长度上限' if reason == 'max_output_tokens' else '未完成'):
                    await call
            else:
                assert await call == {'answer': 'ok', 'refs': []}
            assert service.budget.calls == 1 and service.budget.tokens == 15
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.p1
@pytest.mark.parametrize('incomplete', [False, True])
def test_responses_harness_preserves_stateless_tool_round_trip(monkeypatch, incomplete, dsh_runtime):
    import asyncio

    from linguaflow.knowledge.api import LEGACY_ROUTE
    route = replace(LEGACY_ROUTE, provider='openai', base_url='https://api.openai.com/v1',
                    model='gpt-6.1-terra', api_key='offline')
    answer = {'answer': 'A prism.', 'refs': [{'id': 'caption:1', 'quote': 'prism'}]}
    def respond(requests):
        def tool(name, args, call_id):
            return {'type': 'function_call', 'id': 'fc_' + call_id, 'call_id': call_id,
                    'name': name, 'arguments': json.dumps(args), 'status': 'completed'}
        if len(requests) == 1:
            assert 'read_transcript_spans' in [item['name'] for item in requests[-1]['tools']]
            return [{'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'encrypted_content': 'fixture-cipher'},
                    tool('read_transcript_spans', {'ids': ['caption:1']}, 'read')], (
                        {'reason': 'max_output_tokens'} if incomplete else None)
        items = requests[-1]['input']
        assert any(item.get('encrypted_content') == 'fixture-cipher' for item in items)
        assert any(item.get('type') == 'function_call_output' and item.get('call_id') == 'read'
                   and 'prism' in item['output'] for item in items)
        return [{'type': 'message', 'id': 'msg', 'role': 'assistant', 'status': 'completed',
                 'content': [{'type': 'output_text', 'text': json.dumps(answer), 'annotations': []}]}], None
    requests = _responses_fixture(monkeypatch, respond)
    job = NoteJob('job', 'epoch', 0, {'caption:1': {'text': 'prism', 'kind': 'caption',
                  'source_version': 1}}, ('课堂讲述',), question='What object?', mode='question')
    async def run():
        service = CourseModelService(route)
        try:
            if incomplete:
                with pytest.raises(ValueError, match='长度上限'):
                    await run_course_agent(service, job)
            else:
                assert await run_course_agent(service, job) == answer
            assert len(requests) == (1 if incomplete else 2)
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.p0
def test_harness_rechecks_consent_before_each_model_turn(dsh_runtime):
    import asyncio
    model = ScriptedModel(responses=[
        AIMessage(content='', tool_calls=[{'name': 'read_transcript_spans', 'args': {'ids': ['caption:1']}, 'id': 'read'}]),
        AIMessage(content=json.dumps({'answer': 'should not dispatch', 'refs': []}))])
    checks = []
    def consent():
        checks.append(True)
        if len(checks) == 2:
            raise ValueError('笔记上传许可已关闭，未发起模型请求。')
    service = CourseModelService(model=model, before_request=consent)
    job = NoteJob('job', 'epoch', 0, {'caption:1': {'text': 'private lecture', 'kind': 'caption',
                  'source_version': 1}}, ('课堂讲述',), question='What was said?', mode='question')
    with pytest.raises(ValueError, match='上传许可已关闭'):
        asyncio.run(run_course_agent(service, job))
    assert len(checks) == 2 and service.budget.calls == 1
    assert len(model.responses) == 1


@pytest.mark.p2
def test_incremental_long_note_batch_fits_actual_model_input_budget(tmp_path):
    import asyncio

    from test_knowledge import long_notes, retained_patch

    from linguaflow.core import Caption
    from linguaflow.knowledge.storage import KnowledgeStore
    from linguaflow.library import Library
    library = Library(tmp_path / 'library')
    item = library.create(library.index['folders'][0]['id'], {}, '录音')
    store = KnowledgeStore(library.root, library.directory(item['id']), item['id'])
    first = long_notes(store)
    new = Caption(2, 2, 3, 'gradient descent was corrected', 'en')
    store.observe(new)
    store.saved([first, new])
    job = store.make_job()
    model = ScriptedModel(responses=[AIMessage(content=json.dumps(retained_patch(job)))])
    service = CourseModelService(model=model)
    result = asyncio.run(service.update_notes(job))
    assert service.budget.calls == 1
    assert store.publish(job, result)
    assert job.remaining_note_ids and len(job.notes) == 2
