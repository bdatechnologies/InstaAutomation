import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const events = []; // what the service told the API
const started = []; // every time an engine was opened
let api;
let service;
let base;
let dir;

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const call = async (method, url, body) => {
  const res = await fetch(base + url, {
    method,
    headers: { 'x-whatsapp-secret': 'test', 'content-type': 'application/json' },
    body: body && JSON.stringify(body),
  });
  return res.json();
};
const status = async (pid) => call('GET', `/sessions/${pid}`);
const starts = (pid) => started.filter((id) => id === `p${pid}`).length;
async function until(check, what) {
  for (let i = 0; i < 100; i += 1) {
    if (await check()) return;
    await wait(30);
  }
  assert.fail(`never happened: ${what}`);
}
const connect = async (pid, body = {}) => {
  await call('POST', `/sessions/${pid}/start`, body);
  await until(async () => (await status(pid)).status === 'qr', 'QR shown');
};
const RETRY = 600; // well past the (sped up) reconnect wait

before(async () => {
  dir = await mkdtemp(path.join(os.tmpdir(), 'wa-test-'));
  api = createServer((req, res) => {
    let raw = '';
    req.on('data', (d) => (raw += d));
    req.on('end', () => {
      events.push(JSON.parse(raw));
      res.end('{}');
    });
  }).listen(0, '127.0.0.1');
  await once(api, 'listening');
  const free = createServer().listen(0, '127.0.0.1');
  await once(free, 'listening');
  const { port } = free.address();
  await new Promise((r) => free.close(r));
  base = `http://127.0.0.1:${port}`;
  service = fork(path.join(here, '..', 'server.mjs'), {
    execArgv: ['--require', path.join(here, 'fake-engine.cjs')],
    env: {
      ...process.env,
      WHATSAPP_SERVICE_SECRET: 'test',
      WHATSAPP_PORT: String(port),
      API_URL: `http://127.0.0.1:${api.address().port}`,
      DATA_DIR: dir,
      CHROME_PATH: process.execPath, // only has to exist
    },
    silent: true,
  });
  service.on('message', (m) => started.push(m.started));
  await until(() => fetch(`${base}/health`).then((r) => r.ok, () => false), 'service up');
});

after(async () => {
  service?.kill('SIGKILL');
  api?.close();
  await rm(dir, { recursive: true, force: true });
});

test('disconnecting while a QR code waits stays off', async () => {
  await connect(1);
  assert.equal((await call('POST', '/sessions/1/logout')).status, 'off');
  await wait(RETRY);
  const now = await status(1);
  assert.equal(now.status, 'off');
  assert.equal(now.error, null);
  assert.equal(starts(1), 1);
  const errors = events.filter((e) => e.project_id === 1 && e.error);
  assert.deepEqual(errors, [], 'the API never hears "Connection lost"');
});

test('disconnecting a linked phone stays off, and it can be connected again', async () => {
  await connect(2);
  service.send({ pid: 2, do: 'ready', number: '911111111111' });
  await until(async () => (await status(2)).status === 'linked', 'linked');
  await call('POST', '/sessions/2/logout');
  await wait(RETRY);
  assert.equal((await status(2)).status, 'off');
  assert.equal(starts(2), 1);
  await connect(2);
  assert.equal(starts(2), 2);
});

test('a real Chrome crash still reconnects by itself', async () => {
  await connect(3);
  service.send({ pid: 3, do: 'ready', number: '911111111111' });
  await until(async () => (await status(3)).status === 'linked', 'linked');
  service.send({ pid: 3, do: 'crash' });
  await until(async () => (await status(3)).error?.startsWith('Connection lost'), 'crash noticed');
  await until(() => starts(3) === 2, 'started again');
});

test('disconnecting while it waits to reconnect stays off', async () => {
  await connect(4);
  service.send({ pid: 4, do: 'crash' });
  await until(async () => (await status(4)).status === 'connecting', 'crash noticed');
  await call('POST', '/sessions/4/logout');
  await wait(RETRY);
  assert.equal((await status(4)).status, 'off');
  assert.equal(starts(4), 1);
});

test('a scan by the wrong phone keeps its message and does not start again', async () => {
  await connect(5, { phone: '922222222222' });
  service.send({ pid: 5, do: 'ready', number: '911111111111' });
  await until(async () => (await status(5)).status === 'error', 'wrong phone refused');
  await wait(RETRY);
  const now = await status(5);
  assert.equal(now.status, 'error');
  assert.match(now.error, /scanned by \+911111111111, not \+922222222222/);
  assert.equal(starts(5), 1);
});
