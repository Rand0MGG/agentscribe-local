"""Contract drift and malformed requests must fail before business side effects."""
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from linguaflow.api_connections import APIConnections
from linguaflow.desktop_protocol import CONTRACT, validate_params
from linguaflow.desktop_service import DesktopService


@pytest.mark.p1
def test_contract_matches_backend_signatures():
    for name, spec in CONTRACT.items():
        if 'handler' not in spec:
            continue
        owner = {'api_connections': APIConnections, None: DesktopService}[spec.get('owner')]
        args = {key: value for key, value in inspect.signature(getattr(owner, spec['handler'])).parameters.items() if key != 'self'}
        fields = spec.get('backendParams', spec['params'])
        assert args.keys() == fields.keys(), name
        for key, parameter in args.items():
            assert fields[key].get('optional', False) == (parameter.default is not inspect.Parameter.empty), (name, key)


@pytest.mark.p0
@pytest.mark.parametrize('method,params', [
    ('recording.start', {'path': '/outside'}), ('recording.open', {}),
    ('audio.select', {'identifier': 'x', 'loopback': 1}),
    ('playback.seek', {'milliseconds': float('nan')}),
    ('settings.set', {'values': []}), ('captions.page', {'start': True}),
    ('recording.export', {'path': None}),
    ('api.list', {'secrets': True}), ('api.save', {'name': 'test', 'provider': 'openai', 'api_key': {}}),
    ('api.select', {'model': 'shared-name'}), ('api.refresh', {'id': 'x', 'base_url': 'https://other'}),
])
def test_backend_contract_rejects_invalid_requests(method, params):
    with pytest.raises(ValueError):
        validate_params(method, params)


@pytest.mark.p1
def test_contract_preserves_optional_fields_and_explicit_nulls():
    validate_params('captions.page', {})
    validate_params('captions.page', {'locate': None, 'start': 0})
    validate_params('item.rename', {'identifier': None, 'name': '未开始的录音'})
    validate_params('frontend.ready', {'owner_pid': 123})
    validate_params('recording.export', {'path': '/tmp/result.txt', 'recovery': True})


@pytest.mark.p0
def test_renderer_contract_blocks_internal_routes_and_extra_paths():
    root = Path(__file__).resolve().parents[1]
    program = r'''
const assert = require('node:assert/strict');
const { validateRequest } = require('./desktop/electron/protocol.cjs');
for (const name of ['app.close', 'frontend.prepare', 'frontend.cancel', 'playback.event', 'path.recording', '__proto__'])
  assert.throws(() => validateRequest(name, {}));
for (const [name, params] of [['library.migrate',{path:'/outside'}],['frontend.ready',{owner_pid:1}],['recording.export',{path:'/outside'}],['audio.select',{identifier:'x',loopback:1}],['playback.seek',{milliseconds:Infinity}]])
  assert.throws(() => validateRequest(name, params));
validateRequest('library.migrate', {});
validateRequest('recording.export', {format:'srt'});
validateRequest('audio.select', {identifier:'fixture',loopback:false});
'''
    subprocess.run(['node', '-e', program], cwd=root, check=True, capture_output=True)
    subprocess.run(['node', 'desktop/scripts/protocol-types.cjs', '--check'], cwd=root, check=True, capture_output=True)
    assert json.loads((root/'linguaflow/desktop_contract.json').read_text()) == CONTRACT


@pytest.mark.p1
@pytest.mark.parametrize('line_ending', [b'\n', b'\r\n'], ids=['LF', 'CRLF'])
@pytest.mark.parametrize('change', ['unchanged', 'stale', 'missing'])
def test_generated_contract_check_handles_checkout_line_endings(tmp_path, line_ending, change):
    root = Path(__file__).resolve().parents[1]
    for name in ('desktop/scripts/protocol-types.cjs', 'desktop/electron/protocol.cjs',
                 'linguaflow/desktop_contract.json', 'desktop/src/protocol.generated.ts'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        content = (root / name).read_bytes().replace(b'\r\n', b'\n')
        target.write_bytes(content.replace(b'\n', line_ending))
    generated = tmp_path / 'desktop/src/protocol.generated.ts'
    if change == 'missing':
        generated.unlink()
    elif change == 'stale':
        content = generated.read_bytes()
        assert b"'bootstrap': Bootstrap" in content
        generated.write_bytes(content.replace(b"'bootstrap': Bootstrap", b"'bootstrap': string"))
    original = generated.read_bytes() if generated.exists() else None
    result = subprocess.run(['node', 'desktop/scripts/protocol-types.cjs', '--check'],
                            cwd=tmp_path, capture_output=True, text=True, encoding='utf-8')
    if change == 'unchanged':
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0 and '桌面接口类型已过期' in result.stderr
    # The build gate is read-only, even on CRLF and rejected content.
    assert (generated.read_bytes() if generated.exists() else None) == original


@pytest.mark.p1
@pytest.mark.parametrize('bad', [b'{"incomplete":', b'[]'])
def test_bridge_recovers_original_library_and_preserves_broken_preferences(tmp_path, bad):
    from linguaflow.library import Library
    lib = Library(tmp_path / '自选录音库')
    item = lib.create('inbox', {}, '原课堂')
    original = (lib.directory(item['id']) / 'session.json').read_bytes()
    prefs = tmp_path / 'preferences.json'
    prefs.write_bytes(bad)
    program = r"""
const assert = require('node:assert/strict');
const { once } = require('node:events');
const fs = require('node:fs');
const { Service } = require('./desktop/electron/service.cjs');
const [python, prefs, library] = process.argv.slice(1);
(async () => {
  const args = ['--no-audio', '--preferences', prefs];
  const broken = new Service(python, args);
  const faults = [];
  broken.on('fault', message => faults.push(message));
  const exited = once(broken, 'exit');
  const recoveryMessage = error => error.message.includes(prefs) && error.message.includes('原录音库');
  const early = assert.rejects(broken.request('bootstrap'), recoveryMessage);
  const duringExit = new Promise((resolve, reject) => broken.once('fault', () => {
    assert.rejects(broken.request('bootstrap'), recoveryMessage).then(resolve, reject);
  }));
  await Promise.all([early, duringExit, exited]);
  await assert.rejects(broken.request('bootstrap'), recoveryMessage);
  assert.ok(faults.some(message => message.includes(prefs) && message.includes('原录音库')));
  const bytes = fs.readFileSync(prefs);
  const empty = require('node:path').join(require('node:path').dirname(prefs), 'empty');
  fs.mkdirSync(empty);
  const wrong = new Service(python, [...args, '--library', empty, '--persist-library', '--recover-preferences']);
  await once(wrong, 'exit');
  assert.match(wrong.preferencesError, /请选择原录音库/);
  assert.deepEqual(fs.readFileSync(prefs), bytes);
  assert.deepEqual(fs.readdirSync(empty), []);
  const restore = new Service(python, [...args, '--library', library, '--persist-library', '--recover-preferences']);
  try {
    const result = await restore.request('bootstrap');
    assert.equal(result.root, library);
    assert.ok(result.library.sessions.some(recording => recording.name === '原课堂'));
  } finally {
    restore.child.stdin.end();
    await restore.finished;
  }
  assert.equal(JSON.parse(fs.readFileSync(prefs)).library_directory, library);
  const fresh = new Service(python, args);
  try {
    assert.equal((await fresh.request('bootstrap')).root, library);
  } finally {
    fresh.child.stdin.end();
    await fresh.finished;
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    root = Path(__file__).resolve().parents[1]
    subprocess.run(['node', '-e', program, sys.executable, str(prefs), str(lib.root)],
                   cwd=root, check=True, timeout=40)
    backups = list(tmp_path.glob('preferences.json.*.bak'))
    assert len(backups) == 1 and backups[0].read_bytes() == bad
    assert (lib.directory(item['id']) / 'session.json').read_bytes() == original


@pytest.mark.p1
def test_caption_frames_are_byte_bounded_and_reject_mixed_snapshots(monkeypatch):
    from linguaflow import desktop_protocol

    monkeypatch.setattr(desktop_protocol, 'MAX_FRAME_BYTES', 4096)
    value = {'id': 4, 'result': {'generation': 3, 'revision': 7, 'rows': [{'source': '🖼' * 4096}]}}
    lines = list(desktop_protocol.response_lines(value))
    assert len(lines) > 1 and all(len(line.encode('utf-8')) + 2 <= 4096 for line in lines)
    program = r"""
const assert = require('node:assert/strict');
const { Service } = require('./desktop/electron/service.cjs');
const frames = require('node:fs').readFileSync(0, 'utf8').split('\n');
for (const changed of [{ request: 5 }, { generation: 4 }, { revision: 8 }, { captionPart: 0 }]) {
  const decoder = Object.create(Service.prototype);
  assert.equal(decoder.decodeFrame(frames[0]), null);
  assert.throws(() => decoder.decodeFrame(JSON.stringify({ ...JSON.parse(frames[1]), ...changed })));
}
const decoder = Object.create(Service.prototype);
for (const frame of frames.slice(0, -1)) assert.equal(decoder.decodeFrame(frame), null);
assert.equal(decoder.decodeFrame(frames.at(-1)).result.rows[0].source, '🖼'.repeat(4096));
"""
    subprocess.run(['node', '-e', program], cwd=Path(__file__).resolve().parents[1],
                   input='\n'.join(lines).encode('utf-8'), check=True)


@pytest.mark.p1
def test_bridge_opens_complete_long_transcript_and_switches_generations(tmp_path):
    from linguaflow.core import Caption
    from linguaflow.library import Library

    library = Library(tmp_path / '录音')
    item = library.create('inbox', {}, '长课')
    other = library.create('inbox', {}, '另一节课')
    # Below 16 MiB in characters, above it in UTF-8 bytes. Use long rows to
    # exercise the real wire limit without thousands of file reads or exports.
    source = '图像 "A"\n🖼' * 1024
    rows = [Caption(i, i, i+1, f'{i} {source}', 'zh', 'Image', final=False) for i in range(1200)]
    library.save(item, rows, 'complete')
    original = (library.directory(item['id']) / 'session.json').read_bytes()
    program = r"""
const assert = require('node:assert/strict');
const { Service } = require('./desktop/electron/service.cjs');
const [python, root, prefs, identifier, other] = process.argv.slice(1);
const service = new Service(python, ['--no-audio', '--library', root, '--preferences', prefs]);
const events = [];
service.on('event', value => {
  if (value.event === 'captions') events.push(value.data);
});
(async () => {
  try {
    const state = await service.request('recording.open', { identifier });
    function check(page) {
      assert.equal(page.generation, state.generation);
      assert.equal(page.revision, state.revision);
      assert.equal(page.start, 0);
      assert.equal(page.total, 1200);
      assert.equal(page.rows.length, page.total);
      const source = '图像 "A"\n🖼'.repeat(1024);
      page.rows.forEach((row, i) => {
        assert.equal(row.id, i);
        assert.equal(row.source, i + ' ' + source);
        assert.equal(row.translation, 'Image');
      });
    }
    assert.equal(events.length, 1);
    check(events.shift());
    check((await service.request('bootstrap')).captions);
    check(await service.request('captions.page', { start: 200 }));
    const request = { identifier, generation: state.generation, caption_id: 1199 };
    const location = await service.request('captions.locate', request);
    assert.equal(location.identifier, request.caption_id);
    check(location.page);
    const next = await service.request('recording.open', { identifier: other });
    assert.notEqual(next.generation, state.generation);
    assert.equal(events.length, 1);
    assert.equal(events[0].generation, next.generation);
    assert.deepEqual(events[0].rows, []);
    await assert.rejects(service.request('captions.locate', request), /录音内容已变化/);
    await service.request('app.close');
  } finally {
    service.child.stdin.end();
    await service.finished;
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(['node', '-e', program, sys.executable, str(library.root), str(tmp_path / 'prefs.json'),
                    item['id'], other['id']], cwd=Path(__file__).resolve().parents[1], check=True,
                   timeout=60, env={**os.environ, 'AGENTSCRIBE_LOG_DIR': str(tmp_path / 'logs')})
    assert (library.directory(item['id']) / 'session.json').read_bytes() == original
