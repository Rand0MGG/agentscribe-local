"""User-managed API endpoints, operating-system credentials and model selection."""
import ipaddress
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from .knowledge.schemas import DEFAULT_TEXT_MODEL
from .model_routes import DEFAULT_URLS, LEGACY_ID, LEGACY_ROUTE, ModelRoute
from .runtime_paths import user_data_root

MAX_CATALOG_BYTES = 2 * 1024**2
CREDENTIAL_SERVICE = 'AgentScribe'
CREDENTIAL_ACCOUNT = 'DeepSeek'


def credential_backend():
    try:
        import keyring
    except ImportError:
        raise RuntimeError('请先安装课程资料的可选组件，再保存或使用 API 密钥。') from None
    backend = keyring.get_keyring()
    if not type(backend).__module__.startswith(('keyring.backends.Windows', 'keyring.backends.macOS')):
        raise RuntimeError('系统凭据存储不可用，请检查 Windows 凭据管理器或 macOS 钥匙串。')
    return backend


def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == 'localhost'


def is_loopback_endpoint(url):
    return _loopback(urlsplit(url).hostname)


def _endpoint(provider, value):
    if provider not in DEFAULT_URLS:
        raise ValueError('请选择 OpenAI 兼容 API 或 DeepSeek。')
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError('请输入有效的 API 基础地址。')
    value = value.strip() or DEFAULT_URLS[provider]
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 or char in '\\?#' for char in value):
        raise ValueError('API 基础地址不能包含空白、查询参数或片段。')
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError('请检查 API 基础地址的主机和端口。') from None
    if (not host or parts.username is not None or '%' in parts.netloc
            or not (parts.scheme == 'https' or parts.scheme == 'http' and _loopback(host))):
        raise ValueError('API 基础地址须使用 HTTPS；本机回环地址可使用 HTTP。请移除地址中的凭据。')
    authority = f'[{host}]' if ':' in host else host
    if port is not None and port != (443 if parts.scheme == 'https' else 80):
        authority += f':{port}'
    path = parts.path.rstrip('/')
    if path.endswith(('/models', '/chat/completions', '/responses')):
        raise ValueError('请填写 API 基础地址，移除具体请求路径。')
    url = urlunsplit((parts.scheme, authority, path, '', ''))
    if provider == 'deepseek':
        if url not in (DEFAULT_URLS['deepseek'], DEFAULT_URLS['deepseek'] + '/v1'):
            raise ValueError('DeepSeek 连接使用官方地址；自定义地址请选择 OpenAI 兼容 API。')
        return DEFAULT_URLS['deepseek']
    return DEFAULT_URLS['openai'] if url == 'https://api.openai.com' else url


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _discover_models(base_url, key):
    # urllib normally forwards Authorization across redirects. Only contact the saved endpoint.
    handlers = [_NoRedirect()]
    if is_loopback_endpoint(base_url):
        handlers.append(ProxyHandler({}))
    request = Request(base_url + '/models', headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json'})
    try:
        deadline = time.monotonic() + 15
        with build_opener(*handlers).open(request, timeout=15) as response:
            raw = bytearray()
            while len(raw) <= MAX_CATALOG_BYTES:
                if time.monotonic() > deadline:
                    raise TimeoutError
                chunk = response.read1(min(65536, MAX_CATALOG_BYTES + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
    except HTTPError as exc:
        exc.close()
        raise RuntimeError(f'模型列表请求失败（HTTP {exc.code}），请检查地址、密钥和访问权限。') from None
    except (OSError, HTTPException):
        raise RuntimeError('无法读取模型列表，请检查网络和 API 基础地址后重试。') from None
    if len(raw) > MAX_CATALOG_BYTES:
        raise ValueError('模型列表响应过大，请检查 API 基础地址。')
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError('API 未返回有效的 JSON 模型列表，请检查基础地址。') from None
    rows = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) > 4096:
        raise ValueError('API 未返回有效的 data 模型列表。')
    models = set()
    for row in rows:
        model = row.get('id') if isinstance(row, dict) else None
        if (not isinstance(model, str) or not 0 < len(model) <= 256 or not model.isprintable()
                or model != model.strip() or model == key or len(key) >= 12 and key in model):
            raise ValueError('模型列表包含无效的模型 ID，请检查 API 响应。')
        models.add(model)
    return sorted(models)


def _account(identifier, provider, url):
    if identifier == LEGACY_ID and provider == 'deepseek' and url == DEFAULT_URLS['deepseek']:
        return CREDENTIAL_ACCOUNT
    # Even if the process exits during a change, an endpoint cannot read another endpoint's key.
    endpoint_hash = sha256(f'{provider}\n{url}'.encode()).hexdigest()[:32]
    return f'API-{identifier}-{endpoint_hash}'


class APIConnections:
    def __init__(self, path=None, *, keyring=None):
        profile = os.environ.get('AGENTSCRIBE_DESKTOP_PROFILE')
        root = Path(profile) if profile else user_data_root()
        self.path = Path(path) if path is not None else root / 'api-connections.sqlite3'
        self._service = CREDENTIAL_SERVICE
        if profile:
            canonical = os.path.normcase(os.fspath(root.resolve()))
            self._service += '-Profile-' + sha256(os.fsencode(canonical)).hexdigest()[:32]
        self._keyring = keyring

    @contextmanager
    def _db(self, *, write=True):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            if not db.execute('PRAGMA user_version').fetchone()[0]:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('PRAGMA user_version').fetchone()[0]:
                    self._initialize(db)
                db.commit()
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db

    @staticmethod
    def _initialize(db):
        db.execute('CREATE TABLE connections (id TEXT PRIMARY KEY, name TEXT, provider TEXT, '
                   'base_url TEXT, models TEXT, revision INTEGER)')
        db.execute('CREATE TABLE selection (slot INTEGER PRIMARY KEY CHECK(slot = 1), '
                   'id TEXT, model TEXT, revision TEXT)')
        db.execute('INSERT INTO connections VALUES (?, ?, ?, ?, ?, 0)', (
            LEGACY_ID, LEGACY_ROUTE.name, LEGACY_ROUTE.provider, LEGACY_ROUTE.base_url, json.dumps([LEGACY_ROUTE.model])))
        db.execute('INSERT INTO selection VALUES (1, ?, ?, ?)',
                   (LEGACY_ID, LEGACY_ROUTE.model, LEGACY_ROUTE.selection_revision))
        db.execute('PRAGMA user_version = 1')

    @contextmanager
    def _credentials(self):
        backend = self._keyring if self._keyring is not None else credential_backend()
        try:
            yield backend
        except Exception:
            # A native credential error may contain arguments supplied to the backend.
            raise RuntimeError('系统凭据访问失败，请解锁 Windows 凭据管理器或 macOS 钥匙串后重试。') from None

    @staticmethod
    def _connection(db, identifier):
        row = db.execute('SELECT * FROM connections WHERE id = ?', (identifier,)).fetchone()
        if row is None:
            raise ValueError('该 API 连接已不存在，请重新选择。')
        return row

    @staticmethod
    def _view(db):
        connections = []
        for row in db.execute('SELECT id, name, provider, base_url, models FROM connections ORDER BY rowid'):
            connections.append({**row, 'models': json.loads(row['models'])})
        selected = db.execute('SELECT id AS connection_id, model FROM selection').fetchone()
        return {'connections': connections, 'selected': dict(selected) if selected else None}

    def view(self):
        with self._db(write=False) as db:
            return self._view(db)

    def _key(self, row):
        account = _account(row['id'], row['provider'], row['base_url'])
        with self._credentials() as backend:
            key = backend.get_password(self._service, account)
        if not key:
            raise ValueError('请在 API 管理中为所选连接保存密钥。')
        return key

    def _selected(self, with_key):
        with self._db(write=with_key) as db:
            row = db.execute('SELECT c.*, s.model, s.revision AS selection_revision '
                             'FROM selection s JOIN connections c ON c.id = s.id').fetchone()
            if row:
                return ModelRoute(row['id'], row['name'], row['provider'], row['base_url'], row['model'],
                                  self._key(row) if with_key else '', row['selection_revision'])
            if with_key:
                raise ValueError('请在 API 管理中选择课程模型。')
            return None

    def current(self):
        return self._selected(with_key=False)

    def resolve(self):
        return self._selected(with_key=True)

    @contextmanager
    def _key_edits(self, db):
        """Restore prior credentials if a keyring operation or database commit fails."""
        changes = []

        def edit(account, new):
            with self._credentials() as backend:
                old = backend.get_password(self._service, account)
                if new == old:
                    return
                if new is None:
                    backend.delete_password(self._service, account)
                else:
                    backend.set_password(self._service, account, new)
                changes.append((account, old))

        try:
            yield edit
            db.commit()
        except Exception:
            for account, old in reversed(changes):
                with self._credentials() as backend:
                    if old is None:
                        backend.delete_password(self._service, account)
                    else:
                        backend.set_password(self._service, account, old)
            raise

    def save(self, *, name, provider, base_url='', api_key='', id=None):
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 80 or not name.strip().isprintable():
            raise ValueError('请输入 1 到 80 个字符的连接名称。')
        if not isinstance(api_key, str) or len(api_key) > 512 or any(not 33 <= ord(c) <= 126 for c in api_key):
            raise ValueError('请输入有效的 API 密钥。')
        url = _endpoint(provider, base_url)
        with self._db() as db, self._key_edits(db) as edit:
            identifier = id if id is not None else uuid4().hex
            old = self._connection(db, identifier) if id is not None else None
            changed = not old or (old['provider'], old['base_url']) != (provider, url)
            if changed and not api_key:
                raise ValueError('新增连接或更换地址时，请输入此地址的 API 密钥。')
            if old:
                db.execute('UPDATE connections SET name=?, provider=?, base_url=?, revision=revision+1 WHERE id=?',
                           (name.strip(), provider, url, identifier))
                if changed or api_key:
                    # Model access may differ with a new token even on the same endpoint.
                    models = [DEFAULT_TEXT_MODEL] if identifier == LEGACY_ID and provider == 'deepseek' else []
                    db.execute('UPDATE connections SET models=? WHERE id=?', (json.dumps(models), identifier))
                    retained = DEFAULT_TEXT_MODEL if models and not changed else None
                    db.execute('DELETE FROM selection WHERE id=? AND model IS NOT ?', (identifier, retained))
                    db.execute('UPDATE selection SET revision=? WHERE id=?', (uuid4().hex, identifier))
            else:
                db.execute("INSERT INTO connections VALUES (?, ?, ?, ?, '[]', 0)",
                           (identifier, name.strip(), provider, url))
            if api_key:
                edit(_account(identifier, provider, url), api_key)
            if old and changed:
                edit(_account(identifier, old['provider'], old['base_url']), None)
            return {**self._view(db), 'saved_id': identifier}

    def remove(self, id):
        with self._db() as db, self._key_edits(db) as edit:
            row = self._connection(db, id)
            db.execute('DELETE FROM connections WHERE id=?', (id,))
            db.execute('DELETE FROM selection WHERE id=?', (id,))
            edit(_account(id, row['provider'], row['base_url']), None)
            return self._view(db)

    def refresh(self, id):
        with self._db() as db:
            row = self._connection(db, id)
            key = self._key(row)
        models = _discover_models(row['base_url'], key)
        with self._db() as db:
            updated = db.execute('UPDATE connections SET models=?, revision=revision+1 WHERE id=? AND revision=?',
                                 (json.dumps(models), id, row['revision']))
            if not updated.rowcount:
                raise ValueError('刷新期间连接已更新，请重新刷新。')
            selected = db.execute('SELECT model FROM selection WHERE id=?', (id,)).fetchone()
            if selected and selected['model'] not in models:
                db.execute('DELETE FROM selection WHERE id=?', (id,))
            return self._view(db)

    def select(self, connection_id, model):
        with self._db() as db:
            row = self._connection(db, connection_id)
            if model not in json.loads(row['models']):
                raise ValueError('该连接的列表中没有此模型，请刷新后重新选择。')
            existing = db.execute('SELECT 1 FROM selection WHERE id=? AND model=?', (connection_id, model))
            if not existing.fetchone():
                db.execute('INSERT OR REPLACE INTO selection VALUES (1, ?, ?, ?)', (connection_id, model, uuid4().hex))
            return self._view(db)
