const fs = require('node:fs/promises');
const { createHash } = require('node:crypto');

// A single coarse, tinted PNG suffices for the next launch. Never persist the source image or path.
function previewKey(source, width, height, stat) {
  return createHash('sha256').update(JSON.stringify([source.path, stat.size, stat.mtimeMs, width, height,
    source.appearance, source.base, source.blur, source.tint])).digest();
}

async function readPreview(file, key) {
  try {
    const handle = await fs.open(file, 'r');
    try {
      const { size } = await handle.stat();
      if (size <= key.length + 24 || size > 64 * 1024) return null;
      const data = await handle.readFile();
      if (!data.subarray(0, key.length).equals(key)) return null;
      const png = data.subarray(key.length);
      if (png.readUInt32BE(0) !== 0x89504e47 || png.readUInt32BE(4) !== 0x0d0a1a0a ||
          png.readUInt32BE(16) > 128 || png.readUInt32BE(20) > 128) return null;
      return 'data:image/png;base64,' + png.toString('base64');
    } finally { await handle.close(); }
  } catch { return null; } // Missing or damaged cache: sample the wallpaper again.
}

async function savePreview(file, key, png) {
  const pending = file + '.' + process.pid + '.tmp';
  try {
    await fs.writeFile(pending, Buffer.concat([key, png]), { mode: 0o600 });
    await fs.rename(pending, file);
  } finally {
    await fs.rm(pending, { force:true });
  }
}
module.exports = { previewKey, readPreview, savePreview };
