const { EventEmitter } = require('node:events');
const { spawn } = require('node:child_process');
const { constants } = require('node:buffer');

const VERSION = 1;
const MAX_FRAME = 16 * 1024 * 1024;

class Service extends EventEmitter {
  constructor(python, args, options = {}) {
    super();
    this.sequence = 0;
    this.pending = new Map();
    this.segments = [];
    this.frameBytes = 0;
    this.snapshot = null;
    this.closed = false;
    this.ready = false;
    this.preferencesError = '';
    this.stderr = '';
    const { nativeHost = false, ...spawnOptions } = options;
    this.child = spawn(python, [...(nativeHost ? ['--python'] : []), '-u', '-m', 'linguaflow.desktop_service', ...args], {
      ...spawnOptions, shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, ...options.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
    });
    this.finished = new Promise(resolve => this.child.once('close', (code, signal) => resolve({ code, signal })));
    this.child.stdout.on('data', chunk => this.receive(chunk));
    this.child.stderr.on('data', chunk => { this.stderr = (this.stderr + chunk.toString('utf8')).slice(-4000); });
    this.child.stdin.on('error', error => this.fail(error));
    this.child.on('error', error => this.fail(error));
    this.child.on('close', (code, signal) => {
      this.closed = true;
      this.fail(new Error(this.preferencesError || `本地后台已退出（${code ?? signal}）。已有录音保留，请重新打开应用。`));
      this.emit('exit', { code, signal });
    });
  }

  decodeFrame(line) {
    const part = JSON.parse(line);
    if (!this.snapshot && part?.captionPart === undefined) return part;
    // The backend writes one snapshot at a time. Never expose a partial page
    // to an event subscriber or resolve a request with another recording's rows.
    const { request, generation, revision, count, captionPart, text } = part;
    const snapshot = this.snapshot ??= { request, generation, revision, count, length: 0, parts: [] };
    if (!Number.isSafeInteger(count) || count < 2 || typeof text !== 'string' || !text ||
        snapshot.request !== request || snapshot.generation !== generation || snapshot.revision !== revision ||
        snapshot.count !== count || snapshot.parts.length !== captionPart ||
        snapshot.length + text.length > constants.MAX_STRING_LENGTH) throw new Error('Invalid caption frame');
    snapshot.length += text.length;
    snapshot.parts.push(text);
    if (snapshot.parts.length < count) return null;
    this.snapshot = null;
    const value = JSON.parse(snapshot.parts.join(''));
    const page = value.event === 'captions' ? value.data : value.result?.captions ?? value.result?.page ?? value.result;
    if ((value.id ?? null) !== request || page?.generation !== generation || (page?.revision ?? null) !== revision ||
        !Array.isArray(page?.rows)) throw new Error('Invalid caption snapshot');
    return value;
  }

  receive(chunk) {
    // Pipes may split UTF-8 characters or combine several JSONL frames. Count
    // each frame's bytes once, without repeatedly decoding the whole prefix.
    for (let start = 0; start < chunk.length;) {
      const newline = chunk.indexOf(10, start);
      const end = newline < 0 ? chunk.length : newline + 1;
      this.frameBytes += end - start;
      if (this.frameBytes > MAX_FRAME) {
        this.fail(new Error('后台消息超过容量限制。请保留录音并重新打开应用。'));
        this.child.stdin.end();
        return;
      }
      this.segments.push(chunk.subarray(start, end));
      start = end;
      if (newline < 0) return;
      const line = Buffer.concat(this.segments, this.frameBytes).toString('utf8');
      this.segments = [];
      this.frameBytes = 0;
      let value;
      try { value = this.decodeFrame(line); } catch {
        this.fail(new Error('后台通信格式无效，请重新打开应用。'));
        this.child.stdin.end();
        return;
      }
      if (!value || typeof value !== 'object') continue;
      if (value.event) {
        // Once durable shutdown completes, release the protocol reader before
        // waiting for Python's actual process exit.
        if (value.event === 'closed' && this.child.stdin.writable) this.child.stdin.end();
        if (!this.ready && value.event === 'preferences-error' && typeof value.data?.message === 'string') {
          this.preferencesError = value.data.message;
          this.fail(new Error(this.preferencesError));
          continue;
        }
        if (value.event === 'ready') {
          if (value.data?.protocol !== VERSION) {
            this.fail(new Error('桌面与后台协议版本不一致。'));
            this.child.stdin.end();
            return;
          }
          if (!this.ready) {
            this.ready = true;
            for (const entry of this.pending.values()) entry.send();
          }
        }
        this.emit('event', value);
      } else {
        const entry = this.pending.get(value.id);
        if (!entry) continue;
        clearTimeout(entry.timer);
        this.pending.delete(value.id);
        if (value.error) entry.reject(new Error(value.error.message));
        else entry.resolve(value.result);
      }
    }
  }

  request(method, params = {}) {
    if (this.preferencesError) return Promise.reject(new Error(this.preferencesError));
    if (this.closed || (this.ready && !this.child.stdin.writable)) return Promise.reject(new Error('本地后台未连接。'));
    if (this.pending.size >= 64) return Promise.reject(new Error('操作过多，请等待当前请求完成。'));
    const id = ++this.sequence;
    const line = JSON.stringify({ version: VERSION, id, method, params }) + '\n';
    if (Buffer.byteLength(line) > 1024 * 1024) return Promise.reject(new Error('操作内容过大，请分批处理。'));
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error('后台响应超时，操作可能仍在完成。请查看当前状态，避免重复提交。'));
      }, 60000);
      const send = () => this.child.stdin.write(line, 'utf8', error => { if (error) this.fail(error); });
      this.pending.set(id, { resolve, reject, timer, send });
      // Before the handshake, stdout can still deliver a startup diagnosis as stdin closes.
      if (this.ready) send();
    });
  }

  fail(error) {
    this.snapshot = null;
    this.segments = [];
    this.frameBytes = 0;
    for (const entry of this.pending.values()) {
      clearTimeout(entry.timer);
      entry.reject(error);
    }
    this.pending.clear();
    this.emit('fault', error.message);
  }
}

module.exports = { Service, VERSION };
