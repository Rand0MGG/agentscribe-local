// Exercise the live renderer and IPC with synthetic captions and a delayed page reply.
const assert = require('node:assert/strict');

module.exports = async function checkLivePaging(app, page, root, passed) {
  const {state, captions} = await page.evaluate(() => window.agentScribe.request('bootstrap'));
  const generation = state.generation;
  const rows = Array.from({length: 804}, (_, i) => ({
    ...captions.rows[0], id: i + 1, start: i, end: i + 1, source: `Sentence ${i + 1}.`, translation: '', final: true,
  }));
  const snapshot = (start, total, revision) => ({generation, revision, start, total, rows: rows.slice(start, start + 200)});
  const emit = (event, data) => app.evaluate(({BrowserWindow}, message) => {
    BrowserWindow.getAllWindows().find(w => !w.webContents.getURL().includes('#')).webContents.send('desktop:event', message);
  }, {event, data});
  await page.evaluate(() => {
    window.unsubscribePagingProbe = window.agentScribe.subscribe(({event, data}) => {
      if (event === 'caption') window.pagingProbeRevision = data.revision;
    });
  });
  async function delta(id, total, revision) {
    await emit('caption', {generation, revision, total, caption: rows[id - 1]});
    await page.waitForFunction(rev => window.pagingProbeRevision === rev, revision);
  }
  const paint = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const transcript = page.locator('.caption-scroll');
  const latest = page.getByRole('button', {name:'回到最新字幕并恢复自动跟随'});
  async function expectRange(first) {
    await paint();
    const ids = await transcript.locator('[data-caption]').evaluateAll(nodes => nodes.map(n => Number(n.dataset.caption)));
    assert.deepEqual(ids, Array.from({length:200}, (_, i) => first + i));
  }

  await app.evaluate((_electron, root) => {
    const {Service} = process.getBuiltinModule('module').createRequire(root + '/desktop/package.json')('./electron/service.cjs');
    const request = Service.prototype.request;
    const probe = globalThis.pagingProbe = {
      next: Promise.withResolvers(),
      restore: () => { Service.prototype.request = request; },
    };
    Service.prototype.request = function(method, params) {
      if (method !== 'captions.page') return request.call(this, method, params);
      if (Object.keys(params || {}).length) throw new Error('Expected a request for the latest page');
      const reply = Promise.withResolvers();
      probe.next.resolve(reply);
      return reply.promise;
    };
  }, root);
  try {
    const oldPage = snapshot(0, 800, 1);
    await emit('state', {...state, state:'LISTENING', preview:null});
    await emit('caption-location', {page:oldPage, identifier:1});
    await transcript.locator('[data-caption="1"].located').waitFor();
    const endKey = process.platform === 'darwin' ? 'Meta+ArrowDown' : 'End';
    const homeKey = process.platform === 'darwin' ? 'Meta+ArrowUp' : 'Home';
    await transcript.press(endKey);
    await page.waitForFunction(() => {
      const el = document.querySelector('.caption-scroll');
      return el.scrollTop > 0 && el.scrollHeight - el.scrollTop - el.clientHeight < 3;
    });
    await paint();
    await delta(801, 801, 2);
    await expectRange(1);
    assert(await latest.isVisible(), 'End on an older page must keep the return button available');

    await latest.click();
    await app.evaluate(async () => {
      const probe = globalThis.pagingProbe;
      const reply = await probe.next.promise;
      probe.next = Promise.withResolvers();
      reply.reject(new Error('测试尾页读取失败'));
    });
    await page.getByText('测试尾页读取失败', {exact:true}).waitFor();
    await expectRange(1);
    await latest.click();
    await delta(802, 802, 3);
    await expectRange(1);
    await app.evaluate(async (_electron, result) => {
      const reply = await globalThis.pagingProbe.next.promise;
      reply.resolve(result);
    }, snapshot(601, 801, 2));
    await transcript.locator('[data-caption="802"]').waitFor();
    await expectRange(603);

    await transcript.press(homeKey);
    await latest.waitFor();
    await transcript.press(endKey);
    await latest.waitFor({state:'hidden'});
    // A second End at the actual bottom does not generate another scroll event.
    await paint();
    await transcript.press('End');
    await delta(803, 803, 4);
    await transcript.locator('[data-caption="803"]').waitFor({state:'attached'});
    await expectRange(604);
    await transcript.press('Home');
    await latest.waitFor();
    await delta(804, 804, 5);
    await expectRange(604);
    passed.push('Old page End, failed and delayed tail reloads, live tail End and paused following preserve continuous captions');
  } finally {
    await page.evaluate(() => {
      window.unsubscribePagingProbe();
      delete window.unsubscribePagingProbe;
      delete window.pagingProbeRevision;
    });
    await app.evaluate(() => { globalThis.pagingProbe.restore(); delete globalThis.pagingProbe; });
    await emit('state', state);
    await emit('captions', captions);
  }
};
