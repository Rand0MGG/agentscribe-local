// Exercise a real Electron window, Python worker, embedded DSH loop and SQLite.
// Use a local model fixture and interrupt one synthetic edit before the SQLite write.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const { _electron: electron } = require('playwright');
const closeWorkspace = require('./close-workspace.cjs');

const root = path.resolve(__dirname, '../..');
const python = process.env.AGENTSCRIBE_DESKTOP_PYTHON || path.join(root, '.venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const evidence = path.join(root, 'output/playwright/course-chat');
fs.mkdirSync(evidence, {recursive: true});
const fixture = fs.mkdtempSync(path.join(evidence, 'probe-'));
execFileSync(python, ['-c', String.raw`
import json, sys
from dataclasses import asdict
from pathlib import Path
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from linguaflow.core import Caption, Settings
from linguaflow.knowledge.materials import import_material
from linguaflow.knowledge.storage import KnowledgeStore
from linguaflow.library import Library
from scripts.test_no_audio import GUARD
fixture, stub = map(Path,sys.argv[1:])
hook = 'import runpy\nif "linguaflow.knowledge.worker" in sys.orig_argv:\n    runpy.run_path(' + repr(str(stub)) + ')\n'
(fixture/'sitecustomize.py').write_text(GUARD + hook, encoding='utf-8')
(fixture/'keyring.py').write_text('raise ImportError("System credentials are disabled in this probe")', encoding='utf-8')
library = Library(fixture/'library')
folder = library.folder('测试课程')
slides = fixture / '光谱讲义.pdf'
writer = PdfWriter()
page = writer.add_blank_page(width=400, height=300)
font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                         NameObject('/BaseFont'): NameObject('/Helvetica')})
page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
stream = DecodedStreamObject()
stream.set_data(b'BT /F1 12 Tf 20 230 Td (Light bends in a prism.) Tj ET')
page[NameObject('/Contents')] = stream
writer.write(slides)
import_material(library, folder['id'], slides)
for name in ('课程录音 A','课程录音 B'):
    item = library.create(folder['id'], asdict(Settings('preview')), name)
    captions = [Caption(1, 3, 8, 'A spectrum has seven bands.', 'en', '', final=True)]
    if name == '课程录音 A':
        captions.insert(0, Caption(0, 3, 8, 'A prism splits light.', 'en', '', final=True))
        # Enough rows to scroll away from the source without adding course evidence.
        captions.extend(Caption(i, i + 8, i + 9, f'Observation {i}.', 'en', final=False) for i in range(2, 32))
    library.save(item, captions, 'complete')
    if name == '课程录音 A':
        store = KnowledgeStore(library.root, library.directory(item['id']), item['id'])
        note = dict(id='personal', section='课堂讲述', text='编辑前', status='valid', revision=1, refs=[])
        with store.connection() as db:
            db.execute('INSERT INTO notes VALUES (?,?,?)', (note['id'], note['section'], json.dumps(note)))
`, fixture, path.join(__dirname, 'course-chat-fixture.py')], {cwd: root, encoding: 'utf8'});

let app;
async function launch() {
  app = await electron.launch({executablePath: require('electron'), args: [path.join(root, 'desktop'), '--no-audio'],
    env: {...process.env, AGENTSCRIBE_DESKTOP_PYTHON: python, AGENTSCRIBE_DESKTOP_LIBRARY: path.join(fixture, 'library'),
      AGENTSCRIBE_DESKTOP_PROFILE: path.join(fixture, 'profile'), AGENTSCRIBE_LOG_DIR: path.join(fixture, 'logs'),
      AGENTSCRIBE_DESKTOP_PREFERENCES: path.join(fixture, 'prefs.ini'), AGENTSCRIBE_AUDIO_GUARD_LOG: path.join(fixture, 'blocked.log'),
      PYTHONUTF8: '1', PYTHONPATH: [fixture, root].join(path.delimiter)}});
  return app.firstWindow();
}
async function run() {
  const errors = [];
  let main = await launch();
  main.on('pageerror', error => errors.push(error.message));
  await main.getByRole('button', {name: '课程录音 A', exact: true}).click();
  await main.getByRole('button', {name: '设置', exact: true}).click();
  await main.getByRole('switch', {name: '课程助手 Beta', checked: false}).waitFor();
  // Both handlers must submit their patches before either IPC reply arrives.
  await main.evaluate(() => {
    document.querySelector('[role="switch"][aria-label="减少动态效果"]').click();
    document.querySelector('[role="switch"][aria-label="课程助手 Beta"]').click();
  });
  await main.getByRole('switch', {name: '减少动态效果', checked: true}).waitFor();
  await main.getByRole('switch', {name: '课程助手 Beta', checked: true}).waitFor();
  await main.getByRole('button', {name: '返回录音', exact: false}).click();
  const openChat = async () => {
    const opened = app.waitForEvent('window');
    await main.getByRole('button', {name: '课程助手 · Beta', exact: true}).click();
    const course = await opened;
    course.setDefaultTimeout(30000);
    course.on('pageerror', error => errors.push(error.message));
    await course.getByRole('tab', {name: '对话', exact: true, selected: true}).waitFor();
    await course.getByRole('log').waitFor({state:'attached'});
    return course;
  };
  let chat = await openChat();
  const expectedOffset = await app.evaluate(({ BrowserWindow, screen }) => {
    const target = BrowserWindow.getAllWindows().find(item => item.webContents.getURL().endsWith('#knowledge'));
    const bounds = target.getContentBounds(), display = screen.getDisplayMatching(bounds);
    return { x: display.bounds.x - bounds.x, y: display.bounds.y - bounds.y };
  });
  await chat.waitForFunction(async offset => {
    const material = await window.agentScribe.request('material.get');
    const shell = document.querySelector('.course-shell');
    return shell && material?.x === offset.x && material.y === offset.y
      && getComputedStyle(shell).backgroundImage.includes(material.image);
  }, expectedOffset);
  if (process.platform === 'win32') {
    const titlebar = await chat.evaluate(() => ({
      visible: navigator.windowControlsOverlay.visible,
      height: navigator.windowControlsOverlay.getTitlebarAreaRect().height,
      contentTop: document.querySelector('.course-main').getBoundingClientRect().top,
    }));
    assert(titlebar.visible && titlebar.height > 0 && titlebar.contentTop >= titlebar.height,
      'Course navigation and controls must clear the native caption buttons');
  }
  await chat.getByRole('tab', {name: '课件', exact: true}).click();
  await chat.getByRole('status').filter({hasText: /视觉读取 0\/1 页/}).waitFor();
  assert.equal(await chat.getByRole('checkbox', {name: '允许云端读取课件图像'}).isChecked(), false);
  await chat.getByRole('tab', {name: '课堂笔记', exact: true}).click();
  await chat.getByRole('button', {name: '个人编辑', exact: true}).click();
  const editor = chat.getByRole('dialog', {name: '个人编辑'});
  const draft = editor.getByRole('textbox', {name: '笔记内容'});
  const save = editor.getByRole('button', {name: '保存', exact: true});
  const reconnect = editor.getByRole('button', {name: '重新连接'});
  const rename = (oldName, name) => main.evaluate(async ([oldName, name]) => {
    const data = await window.agentScribe.request('bootstrap');
    const row = data.library.sessions.find(item => item.name === oldName);
    await window.agentScribe.request('item.rename', {identifier: row.id, name});
  }, [oldName, name]);
  await draft.fill('改名期间的草稿');
  await rename('课程录音 B', '其他录音');
  await rename('其他录音', '课程录音 B');
  await save.click({timeout: 5000});
  await editor.waitFor({state: 'hidden', timeout: 5000});
  await chat.locator('article.note').getByText('改名期间的草稿', {exact: true}).waitFor();
  await chat.getByRole('button', {name: '个人编辑', exact: true}).click();
  await draft.fill('断线时的草稿');
  // Renaming the active recording must release its files and notify the editor.
  await rename('课程录音 A', '当前录音');
  await reconnect.waitFor({timeout: 10000});
  assert(await save.isDisabled());
  await rename('当前录音', '课程录音 A');
  await reconnect.click();
  await reconnect.waitFor({state: 'hidden'});
  assert.equal(await draft.inputValue(), '断线时的草稿');
  await save.click(); // The fixture exits once before writing this edit.
  await reconnect.waitFor({timeout: 10000});
  assert(await save.isDisabled());
  await draft.press('Escape');
  assert.equal(await draft.inputValue(), '断线时的草稿');
  await reconnect.click();
  await reconnect.waitFor({state: 'hidden'});
  assert.equal(await draft.inputValue(), '断线时的草稿');
  await save.click();
  await editor.waitFor({state: 'hidden'});
  await chat.locator('article.note').getByText('断线时的草稿', {exact: true}).waitFor();
  await chat.getByRole('tab', {name: '对话', exact: true}).click();
  await chat.getByRole('button', {name: '模型与发送权限'}).click();
  await chat.getByRole('checkbox', {name: '允许云端处理已保存文字'}).click();
  await chat.getByRole('checkbox', {name: '允许云端处理已保存文字', checked: true}).waitFor();
  await chat.getByRole('dialog', {name: '模型与发送权限'}).getByRole('button', {name: '关闭', exact: true}).click();
  const send = async (question, answer) => {
    const input = chat.getByRole('textbox', {name: '课程问题'});
    await input.fill(question);
    await chat.waitForFunction(() => !document.querySelector('.chat-composer button[type=submit]').disabled);
    await input.press('Shift+Enter');
    assert.equal(await input.inputValue(), question + '\n');
    await input.press('Backspace');
    await input.press('Enter');
    await chat.getByRole('log').getByText(answer, {exact: true}).waitFor();
    assert.equal(await input.inputValue(), '');
  };
  const composer = chat.getByRole('textbox', {name:'课程问题'});
  await chat.getByRole('button', {name:'梳理课堂重点'}).click();
  assert.match(await composer.inputValue(), /课堂原文/);
  assert.equal(await chat.getByRole('log').locator('article').count(), 0);
  await composer.fill('输入法选字');
  await composer.dispatchEvent('compositionstart');
  await composer.press('Enter');
  assert.equal(await chat.getByRole('log').locator('article').count(), 0);
  await composer.dispatchEvent('compositionend');
  await composer.fill('等待我取消本轮');
  await composer.press('Enter');
  await chat.getByRole('status').filter({hasText:'正在请求模型'}).waitFor();
  await composer.fill('下一条草稿');
  await chat.getByRole('button',{name:'停止回答'}).click();
  await chat.getByRole('button',{name:'重新发送'}).waitFor();
  assert.equal(await composer.inputValue(), '下一条草稿');
  await send('请说明这节课的波段。', '首轮提到七个波段。');
  const first = chat.getByRole('log').locator('article').first();
  assert.equal(await first.getByRole('button', {name: /课堂原文/}).isVisible(), false);
  await first.getByText('查看过程', {exact:true}).click();
  await first.getByText('阅读课堂原文', {exact:true}).waitFor();
  await first.getByText('查看过程', {exact:true}).click();
  await first.locator('.chat-sources summary').click();
  // Older course windows supplied only the recording and timestamp.
  await chat.evaluate(async () => {
    const {state} = await window.agentScribe.request('bootstrap');
    await window.agentScribe.request('knowledge.locate', {seconds: 11.5, identifier: state.item.id, generation: state.generation});
  });
  await main.locator('.caption.located[data-caption="3"]').waitFor();
  await first.getByRole('button', {name: /课堂原文/}).click();
  const transcript = main.locator('.caption-scroll');
  const located = main.locator('.caption.located[data-caption="1"]');
  await located.waitFor();
  await transcript.press('End');
  assert(await located.evaluate(card => card.getBoundingClientRect().bottom < card.closest('.caption-scroll').getBoundingClientRect().top));
  await main.getByRole('button', {name: '更多操作', exact: true}).click();
  await main.getByRole('menuitem', {name: '查找字幕', exact: true}).click();
  await main.getByRole('textbox', {name: '搜索当前录音字幕'}).fill('seven bands');
  await main.getByRole('option').filter({hasText: 'A spectrum has seven bands.'}).click();
  await main.getByRole('dialog', {name: '查找字幕'}).waitFor({state: 'hidden'});
  await main.waitForFunction(() => {
    const card = document.querySelector('.caption.located[data-caption="1"]');
    if (!card) return false;
    const target = card.getBoundingClientRect(), viewport = card.closest('.caption-scroll').getBoundingClientRect();
    return target.top >= viewport.top && target.bottom <= viewport.bottom;
  });
  await send('接着解释刚才的答案。', '上一轮的七个波段来自这句课堂原文。');
  await chat.getByRole('navigation', {name:'本次提问'}).getByRole('button', {name:'请说明这节课的波段。'}).click();
  assert(await first.evaluate(element => document.activeElement === element));
  await chat.screenshot({path: path.join(fixture, 'two-turns.png')});
  await send('给个类比。', '可以类比为一束光穿过棱镜。');
  await chat.getByRole('log').getByText('此回答未提供可核对的课程引用。', {exact: true}).waitFor();
  await send('请引用讲义中棱镜的说明。', '讲义写道，光经过棱镜时会弯折。');
  await chat.getByRole('log').locator('article').last().locator('.chat-sources summary').click();
  await chat.getByRole('log').getByRole('button', {name: /第 1 页/}).click();
  await chat.getByText('Light bends in a prism.', {exact: true}).waitFor();
  assert.equal(await chat.getByRole('checkbox', {name: '允许云端读取课件图像'}).isChecked(), false);
  await chat.getByRole('tab', {name: '课堂笔记', exact: true}).click();
  await chat.getByRole('textbox', {name: '课程问题'}).fill('在笔记页查一下课堂讲了几个波段。');
  await chat.getByRole('button', {name: '提问', exact: true}).click();
  await chat.locator('article.note').getByText('首轮提到七个波段。', {exact: true}).waitFor();
  await chat.locator('article.note').getByRole('button', {name: /课堂原文/}).waitFor();
  await chat.keyboard.press('Escape');
  await closeWorkspace(app, main); app = null;
  main = await launch();
  main.on('pageerror', error => errors.push(error.message));
  await main.getByRole('button', {name: '课程录音 A', exact: true}).click();
  chat = await openChat();
  assert.equal(await chat.getByRole('log').locator('article').count(), 4);
  await chat.getByRole('tab', {name: '课堂笔记', exact: true}).click();
  await chat.locator('article.note').getByText('断线时的草稿', {exact: true}).waitFor();
  await chat.getByRole('tab', {name: '对话', exact: true}).click();
  const rail = main.getByRole('navigation', {name:'主页面'});
  const conversation = rail.getByRole('button', {name:'对话', exact:true});
  const workbench = rail.getByRole('button', {name:'工作台', exact:true});
  const input = main.getByRole('textbox', {name:'课程问题'});
  assert.equal(await workbench.getAttribute('aria-current'), 'page');
  await conversation.click();
  const inlineLog = main.getByRole('log');
  await inlineLog.getByText('可以类比为一束光穿过棱镜。').waitFor();
  assert.equal(await inlineLog.locator('article').count(), 4);
  await input.fill('核对完原文再继续');
  const source = inlineLog.locator('article').first();
  await source.locator('.chat-sources summary').click();
  await source.getByRole('button', {name:/课堂原文/}).click();
  await main.locator('.caption.located .source').filter({hasText:'A spectrum has seven bands.'}).waitFor();
  assert.equal(await workbench.getAttribute('aria-current'), 'page');
  await main.screenshot({path:path.join(evidence, 'workspace-recording.png')});
  assert.equal(await main.evaluate(async () => (await window.agentScribe.request('bootstrap')).layout.workspace), 'chat');
  await conversation.focus(); await conversation.press('Enter');
  assert.equal(await input.inputValue(), '核对完原文再继续');
  await main.screenshot({path:path.join(evidence, 'workspace-chat.png')});
  await input.fill('等待我取消本轮'); await input.press('Enter');
  await main.getByRole('status').filter({hasText:'正在请求模型'}).waitFor();
  await workbench.click(); await conversation.click();
  await main.getByRole('button', {name:'停止回答'}).click();
  await main.getByRole('button', {name:'重新发送'}).waitFor();
  await input.fill('从主窗口接着解释刚才的答案。'); await input.press('Enter');
  await workbench.click();
  await chat.getByRole('log').locator('article').last().getByText('上一轮的七个波段来自这句课堂原文。').waitFor();
  await conversation.click();
  await inlineLog.locator('article').last().getByText('上一轮的七个波段来自这句课堂原文。').waitFor();
  await chat.getByRole('tab', {name: '课件', exact: true}).click();
  const images = '允许云端读取课件图像', notes = '允许云端处理已保存文字';
  await chat.getByRole('checkbox', {name: images, checked: false}).click();
  await chat.getByRole('checkbox', {name: images, checked: true}).waitFor();
  await main.getByRole('button', {name: '模型与发送权限'}).click();
  const library = path.join(fixture, 'library'), barrier = path.join(library, '.hold-view');
  fs.writeFileSync(barrier, '');
  try {
    await main.getByRole('checkbox', {name: notes, checked: true}).click();
    const deadline = Date.now() + 5000;
    while (!fs.existsSync(path.join(library, '.view-held'))) {
      assert(Date.now() < deadline, 'Expected a pending permission view');
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    await chat.getByRole('checkbox', {name: images, checked: true}).click();
  } finally {
    fs.unlinkSync(barrier);
  }
  await chat.getByRole('checkbox', {name: images, checked: false}).waitFor();
  await main.getByRole('checkbox', {name: notes, checked: false}).waitFor();
  const json = (...parts) => JSON.parse(fs.readFileSync(path.join(library, '测试课程', ...parts), 'utf8'));
  assert.equal(json('课程录音 A', 'knowledge', 'manifest.json').notes_cloud, false);
  assert.equal(json('.agentscribe', 'course.json').material_images_cloud, false);
  await main.getByRole('dialog', {name: '模型与发送权限'}).getByRole('button', {name: '关闭', exact: true}).click();
  await main.getByRole('button', {name: '课程录音 B', exact: true}).click();
  await chat.getByRole('tab', {name: '对话', exact: true}).click();
  await chat.getByRole('log').getByText('这节课，想问什么？').waitFor();
  assert.equal(await chat.getByRole('log').locator('article').count(), 0);
  await inlineLog.getByText('这节课，想问什么？').waitFor();
  assert.equal(await input.inputValue(), '');
  await chat.keyboard.press('Escape');
  await closeWorkspace(app, main); app = null;
  main = await launch();
  await main.locator('.workspace-rail [aria-current="page"][aria-label="对话"]').waitFor();
  await main.getByRole('button', {name:'新录音', exact:true}).click();
  await main.getByRole('heading', {name:'准备开始录音'}).waitFor();
  await closeWorkspace(app, main); app = null;
  assert.deepEqual(errors, []);
  assert(!fs.existsSync(path.join(fixture, 'blocked.log')));
  console.log('Embedded DSH: inline and standalone chat, retained drafts, source navigation, cancellation, recording isolation and startup preference passed.');
}
run().catch(async error => {
  console.error(error);
  for (const window of app?.windows() || []) {
    console.error(await window.locator('.knowledge-status').allTextContents().catch(() => []));
    // Release only the probe's own synthetic draft if a check failed inside the dialog.
    await window.getByRole('dialog', {name: '个人编辑'}).getByRole('button', {name: /^(取消|放弃修改)$/})
      .click({timeout: 500}).catch(() => {});
  }
  process.exitCode = 1;
})
  .finally(async () => { if (app) await app.close(); });
