// Usage: npm test [-- /absolute/path/to/electron /absolute/path/to/dsh-host.cjs]
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {createRequire} from 'node:module';
import {mkdtemp, copyFile, rm} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const electron = path.resolve(process.argv[2] ?? require('electron'));
const built = path.resolve(process.argv[3] ?? path.join(here, '../dist/dsh-host.cjs'));
const isolated = await mkdtemp(path.join(os.tmpdir(), 'agentscribe-dsh-'));
try {
  // The helper must run with neither the source checkout, npm dependencies nor system commands on PATH.
  const host = path.join(isolated, 'dsh-host.cjs');
  await copyFile(built, host);
  const env = {ELECTRON_RUN_AS_NODE: '1', PATH: ''};
  for (const name of ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'HOME', 'TMPDIR']) {
    if (process.env[name]) env[name] = process.env[name];
  }
  const options = {env, cwd: isolated, encoding: 'utf8', windowsHide: true, timeout: 15000};
  const version = spawnSync(electron, ['-p', 'process.versions.electron || ""'], options);
  assert.ifError(version.error);
  assert.match(version.stdout.trim(), /^\d+\./, 'Probe must run the actual Electron binary.');
  const tool = {name: 'search_transcript_spans', description: '搜索课堂字幕',
    parameters: {type: 'object', properties: {query: {type: 'string'}}, required: ['query']}};
  const messages = [{role: 'user', content: '这节课讨论哪一章？'}, {role: 'assistant', content: '第三章。'},
    {role: 'user', content: '什么是噪声？'}, {role: 'assistant', content: '见第 8 页。'},
    {role: 'user', content: '老师在哪里提到过？'}];
  const run = {type: 'run', system: '请引用课堂资料。', tools: [tool], messages};
  const call = {id: 'abc', type: 'function', function: {name: tool.name, arguments: '{"query":"噪声"}'}};
  const source = {id: 'lecture-4', start: 32, quote: '加入噪声'};
  const answer = JSON.stringify({answer: '32 秒。', refs: [{id: source.id, quote: source.quote}]});
  const frames = [run, {type: 'result', id: 1, value: {role: 'assistant', content: '', tool_calls: [call]}},
    {type: 'result', id: 2, value: source}, {type: 'result', id: 3, value: {role: 'assistant', content: answer}}];
  function launch(input) {
    const result = spawnSync(electron, [host], {...options, input: input.map(row => JSON.stringify(row)).join('\n') + '\n'});
    assert.ifError(result.error);
    return {result, rows: result.stdout.trim().split('\n').map(line => JSON.parse(line))};
  }
  const {result, rows} = launch(frames);
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.deepEqual(rows.map(row => row.type), ['model', 'tool', 'model', 'done']);
  assert.deepEqual(rows[0].messages, [{role: 'system', content: run.system}, ...messages]);
  assert.deepEqual(rows[0].tools, [{type: 'function', function: tool}]);
  assert.deepEqual(rows[1], {type: 'tool', id: 2, name: tool.name, arguments: {query: '噪声'}});
  assert.deepEqual(rows[2].messages, [...rows[0].messages, frames[1].value,
    {role: 'tool', tool_call_id: call.id, content: JSON.stringify(source)}]);
  assert.equal(rows[3].text, answer);
  const cut = launch(frames.slice(0, 2));
  assert.notEqual(cut.result.status, 0);
  assert.equal(cut.rows.at(-1).type, 'error');
  console.log('DSH course tool round trip and interrupted transport passed with Electron ' + version.stdout.trim());
} finally {
  await rm(isolated, {recursive: true, force: true});
}
