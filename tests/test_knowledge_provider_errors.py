"""Provider diagnostics may include course content and credentials in their bodies."""
import pytest

from linguaflow.knowledge.worker import KnowledgeWorker


@pytest.mark.p2
def test_local_validation_keeps_its_actionable_message():
    from linguaflow.knowledge.glossary import term_text

    with pytest.raises(ValueError) as invalid:
        term_text('')
    events = []
    KnowledgeWorker(events.append, connections=object()).error(invalid.value)
    assert events[0]['message'] == str(invalid.value)


@pytest.mark.p0
@pytest.mark.parametrize(('status', 'param', 'expected'), [
    (400, 'reasoning_effort', 'reasoning_effort'),
    (401, None, '密钥'),
])
def test_wrapped_provider_status_has_actionable_redacted_message(status, param, expected):
    openai = pytest.importorskip('openai')
    chat = pytest.importorskip('langchain_openai.chat_models.base')
    import httpx

    private = '私有课件和密钥 fixture-secret'
    response = httpx.Response(status, request=httpx.Request('POST', 'https://example.invalid'))
    body = {'message': private, 'param': param}
    sdk_class = openai.BadRequestError if status == 400 else openai.AuthenticationError
    wrapped_class = chat.OpenAIInvalidRequestError if status == 400 else chat.OpenAIAuthenticationError
    wrapped = wrapped_class(private, response=response, body=body)
    wrapped.__cause__ = sdk_class(private, response=response, body=body)
    outer = RuntimeError(private)
    outer.__cause__ = wrapped

    events = []
    KnowledgeWorker(events.append, connections=object()).error(outer)
    message = events[-1]['message']
    assert events[-1]['type'] == 'error' and events[-1]['busy'] is False
    assert expected in message and f'HTTP {status}' in message
    assert private not in message


@pytest.mark.p0
@pytest.mark.parametrize(('status', 'code', 'expected'), [
    (403, 'private-code', '权限'),
    (404, 'model_not_found', '模型'),
    (429, 'insufficient_quota', '额度'),
    (429, 'rate_limit_exceeded', '限流'),
    (503, 'private-code', '稍后'),
    (200, 'server_error', '服务'),
    (None, 'timeout', '超时'),
    (None, 'connection', '代理'),
    (200, 'legacy-error', '诊断日志'),
])
def test_course_responses_failure_is_actionable_and_private(monkeypatch, status, code, expected):
    import json
    from dataclasses import replace

    httpx = pytest.importorskip('httpx')
    pytest.importorskip('langchain_openai')
    from linguaflow import diagnostic_log
    from linguaflow.knowledge.api import LEGACY_ROUTE, CourseModelService

    private = '私有课程与密钥 fixture-secret'
    model = 'legacy-chat-fixture' if code == 'legacy-error' else 'gpt-6.1-sol'
    endpoint = '/v1/chat/completions' if code == 'legacy-error' else '/v1/responses'
    calls = []
    def respond(request):
        calls.append(request.url.path)
        assert request.url.path == endpoint
        assert json.loads(request.content)['model'] == model
        if code == 'legacy-error':
            return httpx.Response(status, json={'error': private})
        if status is None:
            error_type = httpx.ReadTimeout if code == 'timeout' else httpx.ConnectError
            raise error_type(private, request=request)
        error = {'code': code, 'message': private}
        if status != 200:
            return httpx.Response(status, json={'error': error})
        return httpx.Response(200, json={'id': 'resp_fixture', 'object': 'response', 'created_at': 1,
            'model': 'gpt-6.1-sol', 'status': 'failed', 'output': [], 'error': error})

    class OfflineClient(httpx.Client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)
    class OfflineAsyncClient(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)
    monkeypatch.setattr(httpx, 'Client', OfflineClient)
    monkeypatch.setattr(httpx, 'AsyncClient', OfflineAsyncClient)
    logs = []
    monkeypatch.setattr(diagnostic_log, 'event', lambda name, **fields: logs.append({'event': name, **fields}))
    service = CourseModelService(replace(LEGACY_ROUTE, provider='openai', base_url='https://api.openai.com/v1',
                                         model=model, api_key='offline'))
    events = []
    try:
        with pytest.raises(Exception) as failure:
            service.model.invoke('测试问题')
        KnowledgeWorker(events.append, connections=object()).error(failure.value)
    finally:
        service.model.root_client.close()
    assert len(events) == 1 and expected in events[0]['message']
    assert calls == [endpoint]
    if status is not None and status != 200:
        assert f'HTTP {status}' in events[0]['message']
    assert len(logs) == 1 and logs[0]['event'] == 'course_error'
    assert private not in str([events, logs]) and 'private-code' not in str([events, logs])
