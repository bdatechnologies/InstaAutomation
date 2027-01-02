import { test } from 'node:test';
import assert from 'node:assert/strict';
import { digits, isPersonalChat, mediaPlaceholder, messageText, projectIdFrom, retryDelayMs, sameSecret, startProblem, typingDelayMs } from '../lib.mjs';

test('only personal chats are relayed', () => {
  assert.equal(isPersonalChat('919876543210@c.us'), true);
  assert.equal(isPersonalChat('12345678@lid'), true);
  assert.equal(isPersonalChat('1203630@g.us'), false);
  assert.equal(isPersonalChat('status@broadcast'), false);
  assert.equal(isPersonalChat('1203@newsletter'), false);
  assert.equal(isPersonalChat(''), false);
});

test('project ids are digits only (they name folders)', () => {
  assert.equal(projectIdFrom('3'), '3');
  assert.equal(projectIdFrom('../etc'), null);
  assert.equal(projectIdFrom('3a'), null);
});

test('typing pause looks human and is capped', () => {
  assert.equal(typingDelayMs('hi'), 1050);
  assert.equal(typingDelayMs('x'.repeat(1000)), 4000);
});

test('a linked number is tried again, slower each time, and never stops', () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 500].map((n) => retryDelayMs(n) / 1000), [15, 30, 60, 120, 240, 300, 300]);
});

test('network trouble is explained in plain words', () => {
  for (const e of ["Couldn't load version 2.3 from the archive", 'net::ERR_INTERNET_DISCONNECTED at https://web', 'timed out'])
    assert.equal(startProblem(new Error(e)), "WhatsApp can't be reached right now.");
  assert.match(startProblem(new Error('Failed to launch the browser')), /Failed to launch/);
});

test('secrets compare exactly', () => {
  assert.equal(sameSecret('abc', 'abc'), true);
  assert.equal(sameSecret('abc', 'abd'), false);
  assert.equal(sameSecret('', ''), false);
  assert.equal(sameSecret(undefined, 'abc'), false);
});

test('helpers', () => {
  assert.equal(digits('+91 98765-43210'), '919876543210');
  assert.match(mediaPlaceholder('image'), /a photo/);
});

test('a location is a map link, never the code of its map picture', () => {
  const body = `/9j/${'A'.repeat(4000)}`;
  const at = { lat: 23.25, lng: 87.0712345 };
  assert.equal(messageText({ type: 'location', body, location: { ...at, place: 'Shop\nMain road' } }),
    '📍 Location\nShop\nMain road\nhttps://www.google.com/maps?q=23.250000,87.071235');
  for (const live of [{ type: 'live_location', location: at }, { type: 'location', location: { ...at, isLive: true } }]) {
    assert.match(messageText({ ...live, body }), /^📍 Live location \(where it started\)\nhttps:\/\/www\.google\.com\/maps\?q=23/);
  }
  for (const location of [undefined, {}, { lat: null, lng: null }, { lat: 999, lng: 1 }]) {
    assert.match(messageText({ type: 'live_location', body, location }), /^\(Sent a live location on WhatsApp\./);
  }
});

test('contact cards show their names and numbers, never their code', () => {
  const card = 'BEGIN:VCARD\r\nVERSION:3.0\r\nN:;Ravi Example (Teacher) /Science;;;\r\nFN:Ravi Example (Teacher) /Sci\r\n ence\\, B\r\n'
    + 'item1.TEL;waid=910000000002:+91 00000 00002\r\nitem1.X-ABLabel:Mobile\r\nTEL;type=HOME:033 1234\r\nPHOTO;BASE64:/9j/AAAA\r\nEND:VCARD';
  assert.equal(messageText({ type: 'vcard', body: card, cards: [card] }),
    '👤 Contact\nRavi Example (Teacher) /Science, B\n+91 00000 00002\n033 1234');
  assert.equal(messageText({ type: 'multi_vcard', body: '', cards: ['FN:Asha\nTEL:+911', 'N:Roy;Ravi;;;\nTEL:+912'] }),
    '👤 Contacts\nAsha\n+911\n\nRoy Ravi\n+912');
  assert.match(messageText({ type: 'vcard', body: 'BEGIN:VCARD', cards: ['BEGIN:VCARD'] }), /^\(Sent a contact card on WhatsApp\./);
  assert.ok(messageText({ type: 'multi_vcard', cards: Array(200).fill(card) }).length < 7900);
});
