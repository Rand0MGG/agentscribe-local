// Exercise a real Electron window, Python worker, embedded DSH loop and SQLite.
// Only the remote model and its credential lookup are replaced during this probe.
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
`, fixture, path.join(__dirname, 'course-chat-fixture.py')], {cwd: root, encoding: 'utf8'});

let app;
async function inspectCorrectedRead(dialog) {
  const calls = dialog.locator('tr[data-kind="tool"]').filter({hasText:'read_transcript_spans'});
  await calls.nth(1).waitFor();
  assert.equal(await calls.count(), 2);
  await calls.first().click();
  await dialog.getByRole('tab', {name:'结果', exact:true}).click();
  const rendered = dialog.getByRole('region', {name:'渲染结果', exact:true});
  await rendered.getByText(/invalid arguments.*ids/i).first().waitFor();
  const raw = dialog.getByRole('region', {name:'原始结果', exact:true});
  assert.equal(await raw.getByRole('tree').count(), 0);
  assert.equal(await dialog.getByRole('navigation', {name:'本次调用的来源'}).count(), 0);
  await calls.nth(1).click();
  await dialog.getByRole('tab', {name:'参数', exact:true}).click();
  await dialog.getByRole('tabpanel').getByText(/caption:1/).first().waitFor();
  await dialog.getByRole('tab', {name:'结果', exact:true}).click();
  const tree = raw.getByRole('tree');
  await tree.getByRole('button', {expanded:false}).first().click();
  await tree.getByText(/A spectrum has seven bands/).first().waitFor();
  await dialog.getByRole('navigation', {name:'本次调用的来源'}).getByTitle('caption:1', {exact:true}).waitFor();
}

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
  const trajectory = chat.getByRole('dialog', {name:'执行轨迹'});
  await chat.getByRole('button', {name:'查看过程', exact:true}).click();
  await trajectory.getByRole('region', {name:'轨迹时间线'}).waitFor();
  await trajectory.getByRole('button', {name:'关闭执行轨迹'}).click();
  await composer.fill('下一条草稿');
  await chat.getByRole('button',{name:'停止回答'}).click();
  await chat.getByRole('button',{name:'重新发送'}).waitFor();
  assert.equal(await composer.inputValue(), '下一条草稿');
  await chat.getByRole('button', {name:'查看过程', exact:true}).click();
  await trajectory.getByText('本轮已中断，以下是中断前收到的事件。', {exact:true}).waitFor();
  await trajectory.getByRole('region', {name:'轨迹时间线'}).waitFor();
  await trajectory.getByRole('button', {name:'关闭执行轨迹'}).click();
  await send('请说明这节课的波段。', '首轮提到七个波段。');
  const first = chat.getByRole('log').locator('article').first();
  assert.equal(await first.getByRole('button', {name: /课堂原文/}).isVisible(), false);
  await first.getByRole('button', {name:'查看过程', exact:true}).click();
  await trajectory.getByRole('region', {name:'轨迹时间线'}).waitFor();
  await inspectCorrectedRead(trajectory);
  for (const kind of ['user', 'message']) {
    const badges = trajectory.locator(`tr[data-kind="${kind}"] svg use`);
    assert(await badges.evaluateAll(icons => icons.length > 0 && icons.every(icon => {
      const symbol = document.getElementById(icon.getAttribute('href').slice(1));
      return symbol && (!icon.closest('svg').getBoundingClientRect().width || icon.getBBox().width > 0);
    })), `Native ${kind} badge must resolve its icon in the course window`);
  }
  await chat.screenshot({path:path.join(evidence, 'course-native-trajectory.png')});
  // The tool returned two same-time captions. Only caption:1 was cited in the answer.
  await trajectory.getByRole('navigation', {name:'本次调用的来源'}).getByTitle('caption:0', {exact:true}).click();
  await main.locator('.caption.located[data-caption="0"]').waitFor();
  await trajectory.waitFor({state:'hidden'});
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
  await chat.getByRole('log').locator('article').last().getByRole('button', {name:'查看过程', exact:true}).click();
  await trajectory.locator('tr[data-kind="tool"]').filter({hasText:'read_material_blocks'}).click();
  await trajectory.getByRole('tab', {name:'结果', exact:true}).click();
  await trajectory.getByRole('navigation', {name:'本次调用的来源'}).getByRole('button', {name:/第 1 页/}).click();
  await chat.getByText('Light bends in a prism.', {exact:true}).waitFor();
  await chat.getByRole('tab', {name:'对话', exact:true}).click();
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
  await source.getByRole('button', {name:'查看过程', exact:true}).click();
  const reopenedTrace = main.getByRole('dialog', {name:'执行轨迹'});
  await inspectCorrectedRead(reopenedTrace);
  await main.keyboard.press('Escape');
  await reopenedTrace.waitFor({state:'hidden'});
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
  await main.getByRole('button', {name: '课程录音 B', exact: true}).click();
  await chat.getByRole('tab', {name: '对话', exact: true}).click();
  await chat.getByRole('log').getByText('这节课，想问什么？').waitFor();
  assert.equal(await chat.getByRole('log').locator('article').count(), 0);
  await inlineLog.getByText('这节课，想问什么？').waitFor();
  assert.equal(await input.inputValue(), '');
  await chat.keyboard.press('Escape');
  await closeWorkspace(app, main); app = null;
  // Change a saved source in the isolated fixture before the next process opens it.
  execFileSync(python, ['-c', String.raw`
from pathlib import Path
from dataclasses import replace
import sys
from linguaflow.library import Library
library = Library(Path(sys.argv[1]))
item = next(row for row in library.index['sessions'] if row['name'] == '课程录音 A')
_, captions = library.load(item)
library.save(item, [replace(row, source='Revised fixture speech.') if row.id == 1 else row for row in captions])
`, path.join(fixture, 'library')], {cwd:root, encoding:'utf8'});
  main = await launch();
  await main.locator('.workspace-rail [aria-current="page"][aria-label="对话"]').waitFor();
  await main.getByRole('button', {name:'课程录音 A', exact:true}).click();
  const revised = main.getByRole('log').locator('article').first();
  await revised.getByText('这轮回答之后，课程来源或笔记已有更新。').waitFor();
  await revised.getByRole('button', {name:'查看过程', exact:true}).click();
  const historical = main.getByRole('dialog', {name:'执行轨迹'});
  await historical.locator('tr[data-kind="tool"]').filter({hasText:'read_transcript_spans'}).nth(1).click();
  await historical.getByRole('tab', {name:'结果', exact:true}).click();
  const oldTree = historical.getByRole('region', {name:'原始结果', exact:true}).getByRole('tree');
  await oldTree.getByRole('button', {expanded:false}).first().click();
  await oldTree.getByText(/A spectrum has seven bands/).first().waitFor();
  assert.equal(await historical.getByRole('navigation', {name:'本次调用的来源'}).count(), 0);
  await historical.getByRole('button', {name:'关闭执行轨迹'}).click();
  await main.getByRole('button', {name:'新录音', exact:true}).click();
  await main.getByRole('heading', {name:'准备开始录音'}).waitFor();
  await closeWorkspace(app, main); app = null;
  assert.deepEqual(errors, []);
  assert(!fs.existsSync(path.join(fixture, 'blocked.log')));
  console.log('Embedded DSH: argument correction, structured receipts, source links, historical receipts after edits, reopened trajectory, cancellation and recording isolation passed.');
}
run().catch(async error => {
  console.error(error);
  for (const window of app?.windows() || []) {
    console.error(await window.locator('.knowledge-status').allTextContents().catch(() => []));
    const inspected = window.getByRole('dialog', {name:'执行轨迹'});
    if (await inspected.isVisible().catch(() => false)) {
      console.error((await inspected.innerText()).slice(0, 2000));
      await window.screenshot({path:path.join(evidence,'trajectory-failure.png')}).catch(() => {});
    }
  }
  process.exitCode = 1;
})
  .finally(async () => { if (app) await app.close(); });
