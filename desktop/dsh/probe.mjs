// Usage: npm test [-- /absolute/path/to/electron /absolute/path/to/dsh-host.cjs]
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {createRequire} from 'node:module';
import {mkdtemp, copyFile, rm} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {deriveTurnTokenUsage} from '@deepseek-ai/dsh-token-meter/client';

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
  const span = {id: 'caption:4', start: 32, total_chars: 4, preview: '加入噪声'};
  const source = {total: 1, next_offset: 10, spans: [span]};
  const answer = JSON.stringify({answer: '32 秒。', refs: [{id: span.id, quote: span.preview}]});
  const frames = [run, {type: 'result', id: 1, value: {role: 'assistant', content: '', tool_calls: [call]}},
    {type: 'result', id: 2, value: source}, {type: 'result', id: 3, value: {role: 'assistant', content: answer}}];
  function launch(input) {
    const result = spawnSync(electron, [host], {...options, maxBuffer: 12 * 1024 * 1024,
      input: input.map(row => JSON.stringify(row)).join('\n') + '\n'});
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
  const traced = launch([{...run, trajectory: true, model: '公开课程模型'}, ...frames.slice(1)]);
  assert.equal(traced.result.status, 0);
  assert.deepEqual(traced.rows.filter(row => row.type !== 'trajectory'), rows);
  const events = traced.rows.filter(row => row.type === 'trajectory').map(row => row.event);
  assert.deepEqual(events.filter(event => event.type === 'turn/start').map(event => event.data.turn), [3]);
  assert.deepEqual(events.map(event => event.seq), Array.from({length: events.length}, (_, i) => events[0].seq + i));
  assert(events.every(event => Number.isSafeInteger(event.time)));
  assert.equal(events.find(event => event.type === 'request/header').data.header.config.model, '公开课程模型');
  assert.equal(events.find(event => event.type === 'request/context').data.provider, 'course');
  assert.equal(events.filter(event => event.type === 'user/message').length, 1);
  assert.equal(events.find(event => event.type === 'tool/call').data.callId, call.id);
  const receipt = events.find(event => event.type === 'tool/result');
  assert.equal(receipt.data.message.toolCallId, call.id);
  assert.equal(receipt.data.message.content[0].text, JSON.stringify(source));
  assert.deepEqual(receipt.data.meta, {courseReceipt: 1, source_ids: [span.id]});
  assert(events.filter(event => event.type === 'assistant/message').every(event => !('usage' in event.data)));
  assert.equal(events.at(-1).type, 'turn/end');
  assert.equal(events.at(-1).data.reason.kind, 'completed');
  function turnUsage(sessionEvents) {
    const from = sessionEvents.findIndex(event => event.type === 'turn/start');
    const through = sessionEvents.findIndex(event => event.type === 'turn/end');
    assert(from >= 0 && through > from);
    return deriveTurnTokenUsage(sessionEvents.slice(from, through + 1));
  }
  assert.equal(turnUsage(events), undefined);
  const modelReply = (frame, usage) => ({...frame, value: {...frame.value, usage}});
  const first = modelReply(frames[1], {inputTokens: 8, cacheReadTokens: 2, outputTokens: 3, totalTokens: 13});
  const last = modelReply(frames[3], {inputTokens: 12, cacheReadTokens: 1, outputTokens: 4, totalTokens: 17});
  for (const reply of [last, frames[3]]) {
    const measured = launch([{...run, trajectory: true, model: '公开课程模型'}, first, frames[2], reply]);
    assert.equal(measured.result.status, 0);
    const usage = turnUsage(measured.rows.filter(row => row.type === 'trajectory').map(row => row.event));
    if (reply === last) {
      assert.deepEqual(usage, {uncachedInputTokens: 20, cacheReadTokens: 3, outputTokens: 7, totalTokens: 30,
        routes: [{provider: 'course', model: '公开课程模型'}]});
    } else {
      assert.equal(usage, undefined); // A missing second sample must not be priced as zero.
    }
  }
  for (const args of ['{}', '{"query":', '{"query":42}']) {
    const invalid = {...call, id: 'wrong', function: {...call.function, arguments: args}};
    const fixed = launch([{...run, trajectory: true},
      first, frames[2],
      {type: 'result', id: 3, value: {role: 'assistant', tool_calls: [invalid]}},
      {type: 'result', id: 4, value: {role: 'assistant', tool_calls: [{...call, id: 'fixed'}]}},
      {type: 'result', id: 5, value: source}, {type: 'result', id: 6, value: frames[3].value}]);
    assert.equal(fixed.result.status, 0);
    assert.deepEqual(fixed.rows.filter(row => row.type === 'tool').map(row => row.id), [2, 5]);
    const rejected = fixed.rows.find(row => row.event?.type === 'tool/result' && row.event.data.message.isError);
    assert.equal(rejected.event.data.error.code, 'INVALID_ARGS');
    assert.equal(rejected.event.data.meta, undefined);
    const diagnostic = fixed.rows.find(row => row.type === 'model' && row.id === 4).messages.at(-1);
    assert.equal(diagnostic.tool_call_id, 'wrong');
    assert.equal(diagnostic.is_error, true);
    assert.match(diagnostic.content, /invalid arguments/i);
    assert.equal(fixed.rows.at(-1).text, answer);
  }
  const material = 'block:slides:3';
  const excerpt = {text: '课堂原文', offset: 0, total_chars: 4};
  const receipts = [
    ['search_course_materials', [{id: material, title: null, page: 3}], [material]],
    ['read_transcript_spans', {[span.id]: {...excerpt, kind: 'caption', start: 32.25, end: null}, next_id_index: 2}, [span.id]],
    ['read_material_blocks', {[material]: {...excerpt, kind: 'block', page: 3, title: '课件', evidence_type: 'native'}}, [material]],
    ['read_section_notes', {notes: {n1: {...excerpt, origin: 'lecture', user_locked: true,
      source_ids: [material, span.id, material]}}}, [material, span.id]],
    ['read_section_notes', {sections: ['概念', '应用'], next_start: 2}, []],
    ['read_section_notes', {notes: {}, hint: '没有笔记'}, []],
    ['read_transcript_spans', {error: 'offset must be positive'}, []],
    ['read_material_page', {id: material, page: 3, image: 'queued'}, [material]],
    ['read_material_page', {id: material, status: 'deferred', hint: 'later'}, []],
  ];
  const toolNames = [...new Set(receipts.map(([name]) => name))];
  const sampleTools = toolNames.map(name => ({name, description: name, parameters: {type: 'object'}}));
  const calls = receipts.map(([name], i) => ({id: String(i), type: 'function', function: {name, arguments: '{}'}}));
  const inspected = launch([{...run, tools: sampleTools, trajectory: true},
    {type: 'result', id: 1, value: {role: 'assistant', tool_calls: calls}},
    ...receipts.map(([, value], i) => ({type: 'result', id: i + 2, value})),
    {type: 'result', id: receipts.length + 2, value: frames[3].value}]);
  assert.equal(inspected.result.status, 0);
  const published = inspected.rows.filter(row => row.event?.type === 'tool/result').map(row => row.event.data);
  assert.equal(published.length, receipts.length);
  for (const [i, data] of published.entries()) {
    assert.deepEqual(JSON.parse(data.message.content[0].text), receipts[i][1]);
    assert.deepEqual(data.meta, {courseReceipt: 1, source_ids: receipts[i][2]});
  }
  const privatePath = '/private/synthetic/never-send-to-provider.png';
  for (const [name, invalid] of [
    [tool.name, JSON.stringify(source)], [tool.name, {spans: []}],
    ['read_transcript_spans', {[span.id]: {...excerpt, kind: 'caption', start: '32秒'}}],
    ['read_material_blocks', {[material]: {...excerpt, image_path: privatePath}}],
    ['search_course_materials', [{id: material, page: 3, image_path: privatePath}]],
  ]) {
    const wrong = launch([{...run, tools: [{...tool, name}], trajectory: true},
      {type: 'result', id: 1, value: {role: 'assistant', tool_calls: [{...call, function: {...call.function, name}}]}},
      {...frames[2], value: invalid}, frames[3]]);
    assert.equal(wrong.result.status, 0);
    const rejection = wrong.rows.find(row => row.event?.type === 'tool/result').event.data;
    assert.equal(rejection.error.code, 'INVALID_TOOL_OUTPUT');
    assert.equal(rejection.message.isError, true);
    assert.equal(rejection.meta, undefined);
    assert(!JSON.stringify(wrong.rows).includes(privatePath));
  }
  const big = '多'.repeat(360000);
  const large = launch([{...run, trajectory: true},
    {type: 'result', id: 1, value: {role: 'assistant', content: big}}]);
  assert.equal(large.result.status, 0);
  const parts = large.rows.filter(row => row.type === 'trajectory-part');
  assert(parts.length > 1 && parts.at(-1).last);
  const full = JSON.parse(Buffer.concat(parts.map(row => Buffer.from(row.base64, 'base64'))));
  assert.equal(full.type, 'assistant/message');
  assert.equal(full.data.message.content[0].text, big);
  assert.equal(large.rows.at(-1).text, big);
  const cut = launch(frames.slice(0, 2));
  assert.notEqual(cut.result.status, 0);
  assert.equal(cut.rows.at(-1).type, 'error');
  const cutWithTrace = launch([{...run, trajectory: true}, frames[1]]);
  assert.notEqual(cutWithTrace.result.status, 0);
  assert.equal(cutWithTrace.rows.at(-1).type, 'error');
  assert(cutWithTrace.rows.some(row => row.type === 'trajectory' && row.event.type === 'tool/call'));
  assert(!cutWithTrace.rows.some(row => row.type === 'done'));
  console.log('DSH course tool round trip and interrupted transport passed with Electron ' + version.stdout.trim());
} finally {
  await rm(isolated, {recursive: true, force: true});
}
