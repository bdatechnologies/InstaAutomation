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
let files = []; // the photos and files it was given
let wanted = () => true; // does the API keep this chat?
let downloads = [];
let selfPhotos = [];
let sent = []; // what went out on WhatsApp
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
  service.on('message', (m) => m.downloaded && downloads.push(m.downloaded));
  service.on('message', (m) => m.sent && sent.push(m.sent));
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
    const parts = [];
    req.on('data', (d) => parts.push(d));
    req.on('end', () => {
      const raw = Buffer.concat(parts);
      const url = new URL(req.url, 'http://api');
      if (url.pathname.endsWith('/media')) {
        const q = Object.fromEntries(url.searchParams);
        if (req.method === 'POST') files.push({ ...q, body: raw.toString() });
        return res.end(JSON.stringify(req.method === 'POST' ? { saved: true } : { wanted: wanted(q.id) }));
      }
      const event = JSON.parse(raw);
      if (event.type === 'self_photo') selfPhotos.push(event);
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
  files = [];
  downloads = [];
  sent = [];
  wanted = () => true;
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
  wanted = () => false; // only the words matter here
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

const jpeg = (text) => ({ mimetype: 'image/jpeg', data: Buffer.from(text).toString('base64') });

test('photos follow their message, from the customer and from the phone itself', async () => {
  receive({ id: 'h1', type: 'image', hasMedia: true, body: '', file: jpeg('theirs') });
  receive({ id: 'h2', type: 'image', hasMedia: true, body: '', file: jpeg('mine'), fromMe: true, to: '919811112222@c.us' });
  await until(() => files.length === 2, 'both photos');
  assert.deepEqual(files.map((f) => [f.id, f.mime, f.body, f.project_id]).sort(), [
    ['h1', 'image/jpeg', 'theirs', '1'],
    ['h2', 'image/jpeg', 'mine', '1'],
  ]);
});

test('a photo still on its way is asked for again', async () => {
  receive({ id: 'i1', type: 'image', hasMedia: true, slow: 2, file: jpeg('late') });
  await until(() => files.length === 1, 'the photo');
  assert.equal(downloads.length, 3);
});

test('private chats, view-once photos and huge files are never downloaded', async () => {
  wanted = (id) => id !== 'j1';
  receive({ id: 'j1', type: 'image', hasMedia: true, file: jpeg('family') });
  receive({ id: 'j2', type: 'image', hasMedia: true, file: jpeg('once'), _data: { isViewOnce: true } });
  receive({ id: 'j3', type: 'video', hasMedia: true, file: jpeg('big'), _data: { size: 90_000_000 } });
  receive({ id: 'j4', type: 'image', hasMedia: true, file: jpeg('fine') });
  await until(() => files.length === 1, 'the normal one');
  assert.deepEqual(downloads, ['j4']);
});

test('the API can ask for a photo that never came', async () => {
  await fetch(`http://127.0.0.1:${port}/sessions/1/media`, {
    method: 'POST',
    headers: { 'x-whatsapp-secret': 'test', 'content-type': 'application/json' },
    body: JSON.stringify({ ids: ['old1'] }),
  });
  await until(() => files.length === 1, 'the old photo');
  assert.deepEqual([files[0].id, files[0].body], ['old1', 'old']);
});

test('a photo announced before its file is ready still comes', async () => {
  receive({ id: 'k1', type: 'image', hasMedia: false });
  await until(() => files.length === 1, 'the photo');
  assert.equal(files[0].id, 'k1');
});

const sendFile = (body) =>
  fetch(`http://127.0.0.1:${port}/sessions/1/sendfile`, {
    method: 'POST',
    headers: { 'x-whatsapp-secret': 'test', 'content-type': 'application/json' },
    body: JSON.stringify({ chat: '919811112222@c.us', ...body }),
  }).then((r) => r.json());
const STORE = 'https://res.cloudinary.com/x';

test('a photo from the Inbox goes out as a photo, and is not reported back', async () => {
  const [a, b] = await Promise.all([
    sendFile({ url: `${STORE}/image/upload/v1/a.jpg`, text: 'look' }),
    sendFile({ url: `${STORE}/raw/upload/v1/b.pdf`, name: 'Bill.pdf', text: '' }),
  ]);
  assert.ok(a.ok && b.ok && a.id && b.id);
  assert.deepEqual(sent.map((m) => [m.mimetype, m.text, m.filename, m.document]).sort(), [
    ['application/pdf', '', 'Bill.pdf', true],
    ['image/jpeg', 'look', 'a.jpg', false],
  ]);
  // One taken on the phone right then is still news.
  receive({ id: 'l1', type: 'image', hasMedia: true, file: jpeg('x'), fromMe: true, to: '919811112222@c.us' });
  await until(() => events.length === 1, 'the phone photo');
  await wait(200);
  assert.deepEqual(events.map((e) => e.id), ['l1']);
});

test('a missing file or a strange address is not sent', async () => {
  assert.match((await sendFile({ url: `${STORE}/image/upload/v1/gone.jpg` })).reason, /could not be opened/);
  for (const url of ['http://api:8000/x', 'https://res.cloudinary.com.evil.test/x/image/upload/a.jpg', 'nope']) {
    assert.equal((await sendFile({ url })).ok, false);
  }
  assert.deepEqual(sent, []);
});

test('the photo of the linked number itself is passed on, once', async () => {
  await until(() => selfPhotos.length > 0, 'own photo');
  const before = selfPhotos.length;
  receive({ id: 'm1', body: 'hi', fromMe: true, to: '919811112222@c.us' });
  await until(() => events.length === 1, 'arrived');
  await wait(150);
  assert.equal(selfPhotos[0].url, 'https://pps.whatsapp.net/me.jpg');
  assert.equal(selfPhotos[0].name, 'Me Myself');
  assert.equal(selfPhotos.length, before);
});

test('a photo WhatsApp can not give for minutes still comes, and holds up no other', async () => {
  receive({ id: 'n1', type: 'image', hasMedia: true, slow: 7, file: jpeg('much later') });
  receive({ id: 'n2', type: 'image', hasMedia: true, file: jpeg('now') });
  await until(() => files.length === 2, 'both photos');
  assert.deepEqual(files.map((f) => f.id), ['n2', 'n1']);
});
