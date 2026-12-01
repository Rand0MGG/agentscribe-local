// Exercise real child exit and cancellation without devices or application data.
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { PlatformHelpers } = require('../electron/platform-helpers.cjs');
const { previewKey, readPreview, savePreview } = require('../electron/material-preview.cjs');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

async function checkStartupPreview() {
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'agentscribe-preview-'));
  const file = path.join(folder, 'preview.bin');
  try {
    const source = { path:'private-wallpaper.jpg', appearance:'light', blur:160, tint:.05, base:'#f7f5f5' };
    const stat = { size:777, mtimeMs:27 };
    const key = previewKey(source, 1920, 1080, stat);
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/aSoAAAAASUVORK5CYII=', 'base64');
    assert.equal(await readPreview(file, key), null);
    await savePreview(file, key, png);
    assert.equal(await readPreview(file, key), 'data:image/png;base64,' + png.toString('base64'));
    assert(!(await fs.readFile(file)).includes(source.path));
    for (const changed of [previewKey(source, 1280, 800, stat), previewKey(source, 1920, 1080, { ...stat, mtimeMs:28 }),
      previewKey({ ...source, appearance:'dark' }, 1920, 1080, stat)]) {
      assert.equal(await readPreview(file, changed), null);
    }
    await fs.truncate(file, 20);
    assert.equal(await readPreview(file, key), null);
  } finally {
    await fs.rm(file, { force:true });
    await fs.rmdir(folder);
  }
}

async function main() {
  await checkStartupPreview();
  const helpers = new PlatformHelpers();
  assert.equal((await helpers.run(process.execPath, ['-e', 'process.stdout.write("ready")'])).stdout, 'ready');
  const start = () => helpers.run(process.execPath, ['-e', 'setInterval(() => {}, 1000)']);
  const cancelled = start();
  const rejected = assert.rejects(cancelled, error => error.killed);
  await once(cancelled.child, 'spawn');
  helpers.cancel();
  await rejected;
  const pending = [start(), start()];
  const failures = pending.map(job => assert.rejects(job, error => error.killed));
  await Promise.all(pending.map(job => once(job.child, 'spawn')));
  await helpers.close();
  await Promise.all(failures);
  assert.equal(helpers.jobs.size, 0);
  assert(pending.every(job => job.child.exitCode !== null || job.child.signalCode !== null));
  await assert.rejects(start(), /closing/);
  console.log('Platform helpers: real completion, cancellation, reuse and shutdown passed');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
