"""Credential isolation, cached model discovery and route persistence."""
import json
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import pytest

from linguaflow import api_connections
from linguaflow.api_connections import (
    CREDENTIAL_ACCOUNT,
    CREDENTIAL_SERVICE,
    LEGACY_ID,
    LEGACY_ROUTE,
    APIConnections,
)


class MemoryKeyring:
    def __init__(self):
        self.secrets = {}

    def get_password(self, service, account):
        return self.secrets.get((service, account))

    def set_password(self, service, account, value):
        self.secrets[service, account] = value

    def delete_password(self, service, account):
        del self.secrets[service, account]


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.delenv('AGENTSCRIBE_DESKTOP_PROFILE', raising=False)
    return APIConnections(tmp_path / 'connections.sqlite3', keyring=MemoryKeyring())


@pytest.fixture
def endpoint():
    replies, requests = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get('Authorization')))
            status, headers, body = replies[self.path]
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', replies, requests
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.p0
def test_legacy_key_routes_without_migration_and_removed_defaults_stay_removed(registry):
    assert not registry.path.exists()
    assert registry.current() == LEGACY_ROUTE
    assert registry.view()['selected'] == {'connection_id': LEGACY_ID, 'model': LEGACY_ROUTE.model}
    with pytest.raises(ValueError, match='保存密钥'):
        registry.resolve()
    registry._keyring.set_password(CREDENTIAL_SERVICE, CREDENTIAL_ACCOUNT, 'old-private-token')
    assert registry.resolve().api_key == 'old-private-token'
    assert registry.remove(LEGACY_ID) == {'connections': [], 'selected': None}
    assert not registry._keyring.secrets
    reopened = APIConnections(registry.path, keyring=registry._keyring)
    assert reopened.current() is None
    with pytest.raises(ValueError, match='选择课程模型'):
        reopened.resolve()


@pytest.mark.p0
def test_desktop_profiles_cannot_read_replace_or_remove_each_others_legacy_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv('AGENTSCRIBE_DESKTOP_PROFILE', raising=False)
    monkeypatch.setattr(api_connections, 'user_data_root', lambda: tmp_path / 'production')
    keyring = MemoryKeyring()
    keyring.set_password(CREDENTIAL_SERVICE, CREDENTIAL_ACCOUNT, 'original-key')
    production = APIConnections(keyring=keyring)
    profiles = []
    for name in ('one', 'two'):
        monkeypatch.setenv('AGENTSCRIBE_DESKTOP_PROFILE', str(tmp_path / name))
        store = APIConnections(keyring=keyring)
        with pytest.raises(ValueError, match='保存密钥'):
            store.resolve()
        store.save(id=LEGACY_ID, name=name, provider='deepseek', api_key=name + '-key')
        profiles.append(store)
    monkeypatch.setenv('AGENTSCRIBE_DESKTOP_PROFILE', str(tmp_path / 'two' / '..' / 'one'))
    assert APIConnections(keyring=keyring).resolve().api_key == 'one-key'
    profiles[0].remove(LEGACY_ID)
    assert profiles[1].resolve().api_key == 'two-key'
    assert production.resolve().api_key == 'original-key'
    assert len(keyring.secrets) == 2


@pytest.mark.p0
def test_two_providers_discover_and_route_the_same_id_with_distinct_keys(registry, monkeypatch):
    received = []

    def catalog(url, token):
        received.append((url, token))
        return ['same-model']

    monkeypatch.setattr(api_connections, '_discover_models', catalog)
    registry.save(id=LEGACY_ID, name='My API', provider='deepseek', api_key='private-deepseek-token')
    added = registry.save(name='My API', provider='openai', api_key='private-openai-token')
    identifier = added['saved_id']
    assert not received
    registry.refresh(LEGACY_ID)
    registry.refresh(identifier)
    assert received == [('https://api.deepseek.com', 'private-deepseek-token'),
                        ('https://api.openai.com/v1', 'private-openai-token')]
    registry.select(LEGACY_ID, 'same-model')
    first = registry.resolve()
    assert (first.provider, first.api_key) == ('deepseek', 'private-deepseek-token')
    registry.select(identifier, 'same-model')
    second = registry.resolve()
    assert (second.provider, second.api_key) == ('openai', 'private-openai-token')
    assert registry.select(identifier, 'same-model') == registry.view()
    assert registry.current().selection_revision == second.selection_revision
    registry.select(LEGACY_ID, 'same-model')
    assert registry.current().selection_revision != first.selection_revision
    assert 'private-' not in repr([first, second, registry.view()])
    assert b'private-' not in registry.path.read_bytes()
    assert APIConnections(registry.path, keyring=registry._keyring).current() == registry.current()


@pytest.mark.p0
def test_endpoint_or_key_change_invalidates_cached_access_and_stale_refresh(registry, monkeypatch):
    identifier = registry.save(name='one', provider='openai', api_key='key-a')['saved_id']
    monkeypatch.setattr(api_connections, '_discover_models', lambda url, token: ['same-model'])
    registry.refresh(identifier)
    registry.select(identifier, 'same-model')
    before = registry.current()
    registry.save(id=identifier, name='renamed', provider='openai')
    assert registry.current().selection_revision == before.selection_revision
    assert registry.resolve().api_key == 'key-a'
    with pytest.raises(ValueError, match='输入此地址'):
        registry.save(id=identifier, name='renamed', provider='openai', base_url='https://other.example/v1')
    assert registry.current().base_url == before.base_url

    def switch_during_refresh(url, token):
        assert (url, token) == ('https://api.openai.com/v1', 'key-a')
        registry.save(id=identifier, name='renamed', provider='openai', base_url='https://other.example/v1',
                      api_key='key-b')
        return ['old-only']

    monkeypatch.setattr(api_connections, '_discover_models', switch_during_refresh)
    with pytest.raises(ValueError, match='刷新期间'):
        registry.refresh(identifier)
    assert registry.view()['connections'][-1]['models'] == []
    assert registry.current() is None
    assert list(registry._keyring.secrets.values()) == ['key-b']
    with pytest.raises(ValueError, match='没有此模型'):
        registry.select(identifier, 'old-only')


@pytest.mark.p2
def test_metadata_reads_last_committed_route_while_another_client_waits_for_keychain(registry, monkeypatch):
    before = registry.view()
    reader = APIConnections(registry.path)
    prompted, unlocked = Event(), Event()
    real_write = registry._keyring.set_password

    def await_unlock(service, account, value):
        prompted.set()
        assert unlocked.wait(10)
        real_write(service, account, value)

    monkeypatch.setattr(registry._keyring, 'set_password', await_unlock)
    with ThreadPoolExecutor(max_workers=2) as executor:
        saving = executor.submit(registry.save, id=LEGACY_ID, name='renamed', provider='deepseek', api_key='test-key')
        try:
            assert prompted.wait(5)
            assert executor.submit(reader.view).result(timeout=2) == before
            assert executor.submit(reader.current).result(timeout=2) == LEGACY_ROUTE
        finally:
            unlocked.set()
        saving.result(timeout=5)
    assert reader.current().name == 'renamed'
    assert reader.current().selection_revision != LEGACY_ROUTE.selection_revision


@pytest.mark.p0
def test_keyring_failure_restores_existing_endpoint_and_removes_partial_new_credential(registry, monkeypatch):
    registry.save(id=LEGACY_ID, name='DeepSeek', provider='deepseek', api_key='key-a')
    before = registry.current()
    keyring = registry._keyring
    real_delete = keyring.delete_password

    def fail_old_account(service, account):
        if account == CREDENTIAL_ACCOUNT:
            raise RuntimeError('locked key-a')
        real_delete(service, account)

    monkeypatch.setattr(keyring, 'delete_password', fail_old_account)
    with pytest.raises(RuntimeError, match='系统凭据访问失败') as error:
        registry.save(id=LEGACY_ID, name='moved', provider='openai', api_key='key-b')
    assert 'key-a' not in str(error.value)
    assert registry.current() == before
    assert keyring.secrets == {(CREDENTIAL_SERVICE, CREDENTIAL_ACCOUNT): 'key-a'}


@pytest.mark.p0
def test_actual_model_http_keeps_keys_on_selected_endpoint_and_redacts_errors(registry, endpoint):
    url, replies, received = endpoint
    replies['/v1/models'] = (200, {}, b'{"data":[{"id":"z"},{"id":"a"},{"id":"z"}]}')
    key = 'sample-private-key'
    identifier = registry.save(name='Local', provider='openai', base_url=url + '/v1/', api_key=key)['saved_id']
    assert registry.refresh(identifier)['connections'][-1]['models'] == ['a', 'z']
    registry.select(identifier, 'a')
    before = registry.view()
    replies['/v1/models'] = (302, {'Location': url + '/other/models'}, b'')
    with pytest.raises(RuntimeError, match='302'):
        registry.refresh(identifier)
    replies['/v1/models'] = (401, {}, key.encode())
    with pytest.raises(RuntimeError, match='401') as error:
        registry.refresh(identifier)
    assert key not in str(error.value)
    replies['/v1/models'] = (200, {}, json.dumps({'data': [{'id': 'Bearer ' + key}]}).encode())
    with pytest.raises(ValueError) as error:
        registry.refresh(identifier)
    assert key not in str(error.value)
    assert registry.view() == before
    assert received == [('/v1/models', 'Bearer ' + key)] * 4


@pytest.mark.p2
def test_invalid_or_oversize_catalog_preserves_last_successful_selection(registry, endpoint, monkeypatch):
    url, replies, _ = endpoint
    identifier = registry.save(name='Local', provider='openai', base_url=url, api_key='token')['saved_id']
    replies['/models'] = (200, {}, json.dumps({'data': [{'id': 'current'}]}).encode())
    registry.refresh(identifier)
    registry.select(identifier, 'current')
    monkeypatch.setattr(api_connections, 'MAX_CATALOG_BYTES', 50)
    for body in (b'x' * 51, b'not json', b'{"models":[]}', b'{"data":[{}]}'):
        replies['/models'] = (200, {}, body)
        with pytest.raises(ValueError):
            registry.refresh(identifier)
        assert registry.current().model == 'current'
    replies['/models'] = (200, {}, b'{"data":[]}')
    assert registry.refresh(identifier)['selected'] is None


@pytest.mark.p0
@pytest.mark.parametrize('url', [
    'http://api.example/v1', 'https://key@api.example/v1', 'https://api.example/v1?key=fake-secret',
    'https://api.example/v1#fake-secret', 'file:///tmp/api', 'https://api.example/v1/chat/completions',
])
def test_rejects_invalid_or_sensitive_urls_without_persisting_them(registry, url):
    with pytest.raises(ValueError) as error:
        registry.save(name='Private', provider='openai', base_url=url, api_key='sample-token')
    assert 'fake-secret' not in str(error.value)
    assert len(registry.view()['connections']) == 1
    assert not registry._keyring.secrets
