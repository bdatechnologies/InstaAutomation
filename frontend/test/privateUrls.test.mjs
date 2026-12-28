// Run: node --test frontend/test/*.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { bare } from '../src/privateUrls.ts';

const site = 'https://helpassist.example';

test('no email or phone number is left in an address', () => {
  for (const chat of ['email:asha.rao+1@example.com', 'wa:919800000001', 'tg:55512345', 'ig_user_9001', '17841400000000000']) {
    for (const id of [chat, encodeURIComponent(chat)]) {
      for (const [before, after] of [['/api/inbox/threads/', ''], ['/api/inbox/threads/', '/pins/12'], ['/api/exports/transcript/', '.txt?tz=330']]) {
        const seen = bare(`${site}${before}${id}${after}`);
        assert.ok(seen.startsWith(`${site}${before}{chat}`), seen);
        assert.doesNotMatch(seen, /asha|example\.com|9198|555123|9001|17841/);
      }
    }
  }
});

test('nor in an error message', () => {
  assert.equal(
    bare(`Fetch error GET ${site}/api/inbox/threads/email:asha@example.com/reply 500`),
    `Fetch error GET ${site}/api/inbox/threads/{chat}/reply 500`,
  );
  assert.equal(bare('No such chat wa:919800000001'), 'No such chat wa:{chat}');
  assert.equal(bare('Could not mail asha@example.com'), 'Could not mail {email}');
});

test('what monitoring needs stays', () => {
  for (const same of [
    `${site}/api/inbox/threads`,
    `${site}/api/inbox/threads/bulk`,
    `${site}/api/tickets/42/insights`,
    `${site}/assets/App-CRkIDyqT.js`,
    `render@${site}/assets/App-CRkIDyqT.js:12:345`, // Safari and Firefox stack lines
    `at open (${site}/assets/App-CRkIDyqT.js:12:345)`,
  ]) assert.equal(bare(same), same);
  assert.equal(bare(`${site}/set-password?token=secret`), `${site}/set-password`);
  assert.equal(bare(`${site}/api/inbox/threads?ids=wa%3A9198`), `${site}/api/inbox/threads`);
});
