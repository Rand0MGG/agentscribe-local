// Real settings and course windows, Python IPC and HTTP discovery; fixture keys only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { _electron: electron } = require('playwright');
const closeWorkspace = require('./close-workspace.cjs');

const root = path.resolve(__dirname, '../..');
const python = process.env.AGENTSCRIBE_DESKTOP_PYTHON || path.join(root, '.venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const output = path.join(root, 'output/playwright/api-connections');
fs.mkdirSync(output, { recursive: true });
const dir = fs.mkdtempSync(path.join(output, 'probe-'));
const blocked = path.join(dir, 'blocked.log');
const errors = [], requests = [], conversations = [];
let origin, server, app, failOnce = true;
async function launch() {
  app = await electron.launch({ executablePath: require('electron'), args: [path.join(root, 'desktop'), '--no-audio'],
    env: { ...process.env, AGENTSCRIBE_DESKTOP_PYTHON: python, AGENTSCRIBE_DESKTOP_PROFILE: path.join(dir, 'profile'),
      AGENTSCRIBE_DESKTOP_LIBRARY: path.join(dir, 'library'), AGENTSCRIBE_DESKTOP_PREFERENCES: path.join(dir, 'prefs.ini'),
      AGENTSCRIBE_LOG_DIR: path.join(dir, 'logs'), AGENTSCRIBE_AUDIO_GUARD_LOG: blocked, AGENTSCRIBE_API_PROBE: origin,
      PYTHONPATH: [dir, root].join(path.delimiter), PYTHONUTF8: '1', PYTHON_KEYRING_BACKEND: 'keyring.backends.fail.Keyring',
      NO_PROXY: '*', no_proxy: '*' } });
  const page = await app.firstWindow();
  page.on('pageerror', err => errors.push(err.message));
  return page;
}
async function openSettings(page) {
  await page.getByRole('button', { name: '设置', exact: true }).click();
  await page.getByRole('button', { name: 'API 连接', exact: true }).click();
  await page.getByRole('button', { name: '添加连接' }).waitFor();
}
function connectionRow(page, name) {
  return page.locator('.api-list .settings-row').filter({ has: page.getByText(name, { exact: true }) });
}
function checkFixtureKeys(expected) {
  execFileSync(python, ['-c', String.raw`
import json, sqlite3, sys
from pathlib import Path
db = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True)
rows = db.execute('select account,value from keys').fetchall()
assert all(account.startswith('API-') for account, value in rows), 'Only synthetic connection IDs may be touched'
assert sorted(value for account, value in rows) == json.loads(sys.argv[2]), 'Unexpected synthetic credential inventory'
`, path.join(dir, 'synthetic-keys.db'), JSON.stringify(expected)]);
}
async function run() {
  server = http.createServer(async (req, res) => {
    const account = req.url.match(/^\/(openai|deepseek)\/(models|chat\/completions)$/)?.[1];
    if (req.method === 'POST' && account && req.url.endsWith('/chat/completions')) {
      let body = '';
      for await (const chunk of req) body += chunk;
      const data = JSON.parse(body);
      const valid = req.headers.authorization === 'Bearer fixture-' + account && data.model === 'shared-model'
        && data.tools?.some(tool => tool.function?.name === 'read_transcript_spans')
        && data.messages?.some(message => message.role === 'user' && JSON.stringify(message.content).includes('课堂问题-' + account));
      conversations.push({ account, valid });
      if (!valid) return res.writeHead(400).end();
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ id: 'fixture-response', object: 'chat.completion', created: 1, model: data.model,
        choices: [{ index: 0, finish_reason: 'stop', message: { role: 'assistant', content: JSON.stringify({ answer: account + ' 的模拟课堂回答。', refs: [] }) } }],
        usage: { prompt_tokens: 60, completion_tokens: 12, total_tokens: 72 } }));
    }
    requests.push({ url: req.url, authorized: !!account && req.headers.authorization === 'Bearer fixture-' + account });
    if (!requests.at(-1).authorized) return res.writeHead(403).end();
    if (account === 'openai' && failOnce) { failOnce = false; return res.writeHead(503).end(); }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ data: [{ id: 'shared-model' }, { id: account + '-model' }] }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  origin = 'http://127.0.0.1:' + server.address().port;
  execFileSync(python, ['-c', String.raw`
import sys
from pathlib import Path
from dataclasses import asdict
from linguaflow.core import Settings
from linguaflow.library import Library
from scripts.test_no_audio import GUARD
fixture = Path(sys.argv[1])
hook = """
if {'linguaflow.desktop_service','linguaflow.knowledge.worker'}.intersection(sys.orig_argv):
    import sqlite3
    from contextlib import closing
    from importlib.util import find_spec
    from pathlib import Path
    from linguaflow import api_connections
    class FixtureKeyring:
        def query(self, query, values):
            with closing(sqlite3.connect(Path(__file__).parent/'synthetic-keys.db')) as db, db:
                db.execute('create table if not exists keys(service, account, value, primary key(service,account))')
                return db.execute(query, values).fetchone()
        def get_password(self, service, account):
            row = self.query('select value from keys where service=? and account=?', (service, account))
            return row[0] if row else None
        def set_password(self, service, account, key):
            self.query('insert or replace into keys values(?,?,?)', (service, account, key))
        def delete_password(self, service, account):
            self.query('delete from keys where service=? and account=?', (service, account))
    api_connections.credential_backend = FixtureKeyring
    assert Path(find_spec('keyring').origin).resolve() == Path(__file__).with_name('keyring.py').resolve()
    if 'linguaflow.desktop_service' in sys.orig_argv:
        Path(__file__).with_name('credential-isolation.ready').touch()
    discover = api_connections._discover_models
    def local_models(url, key):
        origin = os.environ['AGENTSCRIBE_API_PROBE']
        if url == api_connections.DEFAULT_URLS['deepseek']:
            url = origin + '/deepseek'
        assert url in [origin + '/openai', origin + '/deepseek']
        return discover(url, key)
    api_connections._discover_models = local_models
    if 'linguaflow.knowledge.worker' in sys.orig_argv:
        import httpx
        send = httpx.AsyncClient.send
        async def local_chat(self, request, **kwargs):
            origin = os.environ['AGENTSCRIBE_API_PROBE']
            if request.url.host == 'api.deepseek.com' and request.url.path in ('/chat/completions', '/v1/chat/completions'):
                request.url = httpx.URL(origin + '/deepseek/chat/completions')
            assert str(request.url) in [origin + '/openai/chat/completions', origin + '/deepseek/chat/completions']
            return await send(self, request, **kwargs)
        httpx.AsyncClient.send = local_chat
"""
(fixture/'sitecustomize.py').write_text(GUARD + hook, encoding='utf-8')
# Fail closed if the production lookup changes or startup of the fixture hook fails.
(fixture/'keyring.py').write_text('raise RuntimeError("Native credentials blocked in API probe")', encoding='utf-8')
library = Library(fixture/'library')
folder = library.folder('测试课程')
item = library.create(folder['id'], asdict(Settings('preview')), 'API 测试录音')
library.save(item, [], 'complete')
`, dir], { cwd: root, encoding: 'utf8' });

  let page = await launch();
  await openSettings(page);
  assert(fs.existsSync(path.join(dir, 'credential-isolation.ready')), 'Probe keyring must be isolated before any UI credential input.');
  await page.getByRole('button', { name: '添加连接' }).click();
  let editor = page.getByRole('dialog', { name: '添加 API 连接' });
  await editor.getByLabel('连接名称').fill('我的 OpenAI');
  await editor.getByLabel('API 基础地址').fill(origin + '/openai');
  await editor.getByLabel('API 密钥').fill('fixture-openai');
  await editor.getByLabel('API 密钥').press('Enter');
  let openai = connectionRow(page, '我的 OpenAI');
  await openai.getByText(/HTTP 503/).waitFor();
  await openai.getByRole('button', { name: '刷新模型' }).click();
  await openai.getByText('已获取 2 个模型').waitFor();

  await page.getByRole('button', { name: '添加连接' }).click();
  editor = page.getByRole('dialog', { name: '添加 API 连接' });
  await editor.getByLabel('连接名称').fill('课堂 DeepSeek');
  await editor.getByLabel('接口类型').selectOption('deepseek');
  await editor.getByLabel('API 密钥').fill('fixture-deepseek');
  await editor.getByRole('button', { name: '保存并获取模型' }).click();
  const deepseek = connectionRow(page, '课堂 DeepSeek');
  await deepseek.getByText('已获取 2 个模型').waitFor();
  checkFixtureKeys(['fixture-deepseek', 'fixture-openai']);

  const picker = page.getByLabel('课程助手模型');
  await picker.selectOption({ label: 'shared-model · 课堂 DeepSeek' });
  await picker.selectOption({ label: 'shared-model · 我的 OpenAI' });
  await openai.getByRole('button', { name: '编辑' }).click();
  editor = page.getByRole('dialog', { name: '编辑 API 连接' });
  assert.equal(await editor.getByLabel('API 密钥').inputValue(), '');
  await editor.getByLabel('连接名称').fill('课堂账号');
  await editor.getByRole('button', { name: '保存', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('.api-model-picker select')?.selectedOptions[0]?.text === 'shared-model · 课堂账号');
  await page.screenshot({ path: path.join(dir, 'connections.png') });
  const snapshot = await page.evaluate(() => window.agentScribe.request('api.list'));
  assert(!JSON.stringify(snapshot).includes('fixture-'));
  assert.equal(snapshot.connections.find(row => row.id === snapshot.selected.connection_id).name, '课堂账号');
  assert.equal(snapshot.selected.model, 'shared-model');

  await page.getByRole('button', { name: /返回录音/ }).click();
  await page.getByRole('button', { name: 'API 测试录音', exact: true }).click();
  await page.evaluate(() => window.agentScribe.request('settings.set', { values: { beta_features: true } }));
  const opened = app.waitForEvent('window');
  await page.getByRole('button', { name: '课程助手 · Beta', exact: true }).click();
  const course = await opened;
  course.setDefaultTimeout(30000);
  course.on('pageerror', err => errors.push(err.message));
  await course.getByRole('tab', { name: '课件', exact: true }).click();
  await course.getByText(/允许将本课程的页面图像和文字发送给课堂账号/).waitFor();
  await course.getByRole('button', { name: '管理 API 连接' }).click();
  const manager = course.getByRole('dialog', { name: '管理 API 连接' });
  await manager.getByRole('button', { name: '添加连接' }).click();
  await course.getByRole('dialog', { name: '添加 API 连接' }).getByRole('button', { name: '取消', exact: true }).click();
  await manager.getByRole('button', { name: '关闭', exact: true }).click();
  async function ask(account) {
    await course.getByRole('tab', { name: '对话' }).click();
    await course.getByRole('button', { name: '模型与发送权限' }).click();
    const consent = course.getByRole('checkbox', { name: '允许云端处理已保存文字' });
    assert.equal(await consent.isChecked(), false);
    await consent.click();
    await course.getByRole('checkbox', { name: '允许云端处理已保存文字', checked: true }).waitFor();
    await course.getByRole('dialog', { name: '模型与发送权限' }).getByRole('button', { name: '关闭', exact: true }).click();
    await course.getByLabel('课程问题').fill('课堂问题-' + account);
    await course.getByRole('button', { name: '发送', exact: true }).click();
    await course.getByRole('log').getByText(account + ' 的模拟课堂回答。', { exact: true }).waitFor();
    await course.getByRole('tab', { name: '课件', exact: true }).click();
  }
  await ask('openai');
  await course.getByRole('button', { name: '模型与发送权限', exact: true }).click();
  const modelDialog = course.getByRole('dialog', { name: '模型与发送权限' });
  await modelDialog.getByLabel('课程助手模型').selectOption({ label: 'shared-model · 课堂 DeepSeek' });
  await modelDialog.getByRole('button', { name: '关闭', exact: true }).click();
  await course.getByText(/允许将本课程的页面图像和文字发送给课堂 DeepSeek/).waitFor();
  await ask('deepseek');
  await course.getByRole('tab', { name: '对话' }).click();
  await course.getByRole('button', { name: '模型与发送权限' }).click();
  await course.getByRole('checkbox', { name: '允许云端处理已保存文字', checked: true }).click();
  await course.getByRole('checkbox', { name: '允许云端处理已保存文字', checked: false }).waitFor();
  await openSettings(page);
  await page.waitForFunction(() => document.querySelector('.api-model-picker select')?.selectedOptions[0]?.text === 'shared-model · 课堂 DeepSeek');
  await picker.selectOption({ label: 'shared-model · 课堂账号' });
  await course.getByText(/允许将本段定稿、相关课件和笔记文字发送给课堂账号/).waitFor();
  await course.getByRole('checkbox', { name: '允许云端处理已保存文字', checked: true }).waitFor();
  await course.getByRole('dialog', { name: '模型与发送权限' }).getByRole('button', { name: '关闭', exact: true }).click();
  await course.screenshot({ path: path.join(dir, 'course-model.png') });
  await course.keyboard.press('Escape');
  await closeWorkspace(app, page); app = null;

  page = await launch();
  await openSettings(page);
  await page.waitForFunction(() => document.querySelector('.api-model-picker select')?.selectedOptions[0]?.text === 'shared-model · 课堂账号');
  openai = connectionRow(page, '课堂账号');
  await openai.getByRole('button', { name: '移除' }).click();
  let confirmation = page.getByRole('dialog', { name: '移除 API 连接' });
  await confirmation.getByRole('button', { name: '取消', exact: true }).click();
  await openai.getByRole('button', { name: '移除' }).click();
  confirmation = page.getByRole('dialog', { name: '移除 API 连接' });
  await confirmation.getByRole('button', { name: '移除连接', exact: true }).click();
  await openai.waitFor({ state: 'detached' });
  const afterRemoval = await page.evaluate(() => window.agentScribe.request('api.list'));
  assert.equal(afterRemoval.selected, null);
  checkFixtureKeys(['fixture-deepseek']);
  const lastTestConnection = connectionRow(page, '课堂 DeepSeek');
  await lastTestConnection.getByRole('button', { name: '移除' }).click();
  await page.getByRole('dialog', { name: '移除 API 连接' }).getByRole('button', { name: '移除连接' }).click();
  await lastTestConnection.waitFor({ state: 'detached' });
  checkFixtureKeys([]);
  assert.deepEqual(requests, [
    { url: '/openai/models', authorized: true }, { url: '/openai/models', authorized: true },
    { url: '/deepseek/models', authorized: true },
  ]);
  assert.deepEqual(conversations, [{ account: 'openai', valid: true }, { account: 'deepseek', valid: true }]);
  assert.deepEqual(errors, []);
  assert(!fs.existsSync(blocked));
  assert(fs.existsSync(path.join(dir, 'synthetic-keys.db')));
  await closeWorkspace(app, page); app = null;
  console.log('API management: discovery retry, scoped keys, same-name models, OpenAI and DeepSeek chat, restart and removal passed.');
}
run().catch(async error => {
  console.error(error, conversations);
  for (const window of app?.windows() || []) {
    console.error(await window.locator('.knowledge-status').allTextContents().catch(() => []));
  }
  process.exitCode = 1;
})
  .finally(async () => { if (app) await app.close(); if (server) server.close(); });
