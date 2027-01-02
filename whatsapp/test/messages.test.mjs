import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { after, afterEach, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let events = []; // the messages the API accepted
let answer = () => 200; // what the API says to a message
let api, service, port, dir;

async function until(check, what) {
  for (let i = 0; i < 150; i += 1) {
    if (await check()) return;
    await wait(30);
  }
  assert.fail(`never happened: ${what}`);
}
async function startService() {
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
  const base = `http://127.0.0.1:${port}`;
  await until(() => fetch(`${base}/health`).then((r) => r.ok, () => false), 'service up');
  const headers = { 'x-whatsapp-secret': 'test' };
  const state = async () => (await fetch(`${base}/sessions/1`, { headers }).then((r) => r.json())).status;
  await fetch(`${base}/sessions/1/start`, { method: 'POST', headers });
  await until(async () => (await state()) === 'qr', 'QR shown');
  service.send({ pid: 1, do: 'ready', number: '911111111111' });
  await until(async () => (await state()) === 'linked', 'linked');
}
const receive = (msg, number) =>
  service.send({ pid: 1, do: 'message', number, msg: { from: '919811112222@c.us', ...msg } });
const texts = () => events.map((e) => e.text);

before(async () => {
  dir = await mkdtemp(path.join(os.tmpdir(), 'wa-test-'));
  api = createServer((req, res) => {
    let raw = '';
    req.on('data', (d) => (raw += d));
    req.on('end', () => {
      const event = JSON.parse(raw);
      const code = event.type === 'message' ? answer(event) : 200;
      if (event.type === 'message' && code === 200) events.push(event);
      res.writeHead(code).end('{}');
    });
  }).listen(0, '127.0.0.1');
  await once(api, 'listening');
  const free = createServer().listen(0, '127.0.0.1');
  await once(free, 'listening');
  port = free.address().port;
  await new Promise((r) => free.close(r));
  await startService();
});
afterEach(() => {
  events = [];
  answer = () => 200;
});
after(async () => {
  service?.kill('SIGKILL');
  api?.close();
  await rm(dir, { recursive: true, force: true });
});

test('messages wait, in order, while the API is away for minutes', async () => {
  answer = () => 503;
  receive({ id: 'a1', body: 'one' });
  receive({ id: 'a2', body: 'two' });
  await wait(1500); // 150 s in real time: longer than a restart of the API
  answer = () => 200;
  await until(() => events.length === 2, 'both arrived');
  assert.deepEqual(texts(), ['one', 'two']);
});

test('a waiting message survives a restart of this service', async () => {
  answer = () => 503;
  receive({ id: 'b1', body: 'still here' });
  await wait(300);
  service.kill('SIGKILL');
  await once(service, 'exit');
  answer = () => 200;
  await startService();
  await until(() => events.length === 1, 'arrived after the restart');
  assert.deepEqual(texts(), ['still here']);
});

test('a message the API can never accept does not hold up the next one', async () => {
  answer = (e) => (e.id === 'c1' ? 422 : 200);
  receive({ id: 'c1', body: 'bad' });
  receive({ id: 'c2', body: 'good' });
  await until(() => events.length === 1, 'the next one arrived');
  assert.deepEqual(texts(), ['good']);
});

test('a photo with words under it says there is a photo', async () => {
  receive({ id: 'd1', type: 'image', hasMedia: true, body: 'this one is broken' });
  await until(() => events.length === 1, 'arrived');
  assert.match(texts()[0], /^\(Sent a photo on WhatsApp\..*to see it\.\)\n\nthis one is broken$/);
});

test('a contact card is named, not shown as code', async () => {
  receive({ id: 'e1', type: 'vcard', body: 'BEGIN:VCARD\nFN:Ravi\nEND:VCARD' });
  await until(() => events.length === 1, 'arrived');
  assert.match(texts()[0], /^\(Sent a contact card on WhatsApp\..*to see it\.\)$/);
});

test('a very long message says where it was cut', async () => {
  receive({ id: 'f1', body: `${'x'.repeat(5000)} order 4521` });
  receive({ id: 'f2', body: 'y'.repeat(20_000) });
  await until(() => events.length === 2, 'arrived');
  assert.match(texts()[0], /order 4521$/);
  assert.match(texts()[1], /y\n\n\(Cut here\. Open WhatsApp on the phone to read the rest\.\)$/);
  assert.ok(texts()[1].length <= 8000);
});

test('the inside id of a hidden-number chat is never given as a phone number', async () => {
  const from = '55512345@lid';
  receive({ id: 'g1', from, body: 'hi' }); // WhatsApp can't say the number just now
  await until(() => events.length === 1, 'arrived');
  receive({ id: 'g2', from, body: 'hello?' }, '919811112222');
  await until(() => events.length === 2, 'arrived');
  assert.deepEqual(events.map((e) => e.number), ['', '919811112222']);
});
