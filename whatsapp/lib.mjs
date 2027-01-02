// Small helpers, kept apart from the WhatsApp engine so they can be unit-tested.

import { existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs';

export function digits(value) {
  return String(value ?? '').replace(/\D/g, '');
}

/** Chats we never relay: groups, status updates, channels and broadcast lists. */
export function isPersonalChat(jid) {
  const id = String(jid ?? '');
  if (!id) return false;
  if (id === 'status@broadcast') return false;
  return !(id.endsWith('@g.us') || id.endsWith('@newsletter') || id.endsWith('@broadcast'));
}

/** A project id from a URL: digits only, so it can safely name a folder. */
export function projectIdFrom(raw) {
  const id = String(raw ?? '');
  return /^[0-9]{1,10}$/.test(id) ? id : null;
}

/**
 * How long to show "typing…" before a reply, like a person would: about 1 second plus a
 * little per character, at most 4 seconds.
 */
export function typingDelayMs(text) {
  const n = String(text ?? '').length;
  return Math.min(4000, 1000 + n * 25);
}

/** A placeholder for a message that is only a photo, voice note, sticker, etc. */
export function mediaPlaceholder(type) {
  const kinds = {
    image: 'a photo',
    video: 'a video',
    audio: 'a voice note',
    ptt: 'a voice note',
    document: 'a file',
    sticker: 'a sticker',
    location: 'a location',
    vcard: 'a contact card',
  };
  return `(Sent ${kinds[type] || 'something'} on WhatsApp. Open WhatsApp on the phone to see it.)`;
}

const CUT = '\n\n(Cut here. Open WhatsApp on the phone to read the rest.)';
const MAX_TEXT = 7_900; // the API keeps 8,000

/** What the team reads for one message. A photo with words under it says there is a photo. */
export function messageText({ type, hasMedia, body }) {
  let text = String(body ?? '').trim();
  if (type === 'vcard') text = mediaPlaceholder(type); // its body is code
  else if (!text && (hasMedia || type !== 'chat')) text = mediaPlaceholder(type);
  else if (hasMedia && type !== 'chat') text = `${mediaPlaceholder(type)}\n\n${text}`;
  if (text.length <= MAX_TEXT) return text;
  // Never half of an emoji: the API can't read that.
  return text.slice(0, MAX_TEXT - CUT.length).replace(/[\uD800-\uDBFF]$/, '').trimEnd() + CUT;
}

const HOUR_MS = 3_600_000;

/**
 * Messages on their way to the API. One that can't be delivered waits, with the later ones of
 * the same chat behind it, and is kept in a file, so neither a restart of the API nor one of
 * this service loses it. `post(event)` gives the HTTP status, or throws when nobody answers.
 */
export class Outbox {
  constructor({ file, post, log = () => {}, max = 2_000 }) {
    Object.assign(this, { file, post, log, max });
    this.items = []; // oldest first: { event, since }
    this.chats = new Map(); // chat -> its last delivery
    this.unsaved = false;
  }

  /** Deliver what was still waiting before the restart. */
  load() {
    if (!existsSync(this.file)) return;
    try {
      this.items = JSON.parse(readFileSync(this.file, 'utf8'));
    } catch (err) {
      this.log('could not read waiting messages', String(err));
    }
    for (const item of this.items) void this.#queue(item);
  }

  /** Resolves when the API has it (true) or it is given up (false). */
  add(event) {
    const item = { event, since: Date.now() };
    this.items.push(item);
    if (this.items.length > this.max) {
      this.items.shift();
      this.log('too many waiting messages, oldest dropped');
    }
    this.#save();
    return this.#queue(item);
  }

  #queue(item) {
    const chat = `${item.event.project_id} ${item.event.chat}`;
    const sent = (this.chats.get(chat) || Promise.resolve()).then(() => this.#deliver(item));
    this.chats.set(chat, sent);
    void sent.then(() => this.chats.get(chat) === sent && this.chats.delete(chat));
    return sent;
  }

  async #deliver(item) {
    for (let wait = 2_000; this.items.includes(item); wait = Math.min(60_000, wait * 2)) {
      let status = 0;
      try {
        status = await this.post(item.event);
      } catch (err) {
        if (wait === 2_000) this.log('could not reach api, message waits', String(err));
      }
      if (status >= 200 && status < 300) return this.#done(item, true);
      if (status && wait === 2_000) this.log('api did not take a message', status);
      // Asking again can't help: the message itself is refused.
      const refused = [400, 413, 422].includes(status);
      if (refused || Date.now() - item.since > (status === 500 ? 6 : 24) * HOUR_MS) {
        this.log('message given up', status);
        return this.#done(item, false);
      }
      await new Promise((r) => setTimeout(r, wait));
    }
    return false;
  }

  #done(item, delivered) {
    this.items = this.items.filter((i) => i !== item);
    this.#save();
    return delivered;
  }

  /** Once for everything that changed in this moment. */
  #save() {
    if (this.unsaved) return;
    this.unsaved = true;
    setImmediate(() => {
      this.unsaved = false;
      try {
        writeFileSync(`${this.file}.new`, JSON.stringify(this.items));
        renameSync(`${this.file}.new`, this.file); // never half a file
      } catch (err) {
        this.log('could not save waiting messages', String(err));
      }
    });
  }
}

/**
 * The wait before trying a linked number again: 15 s, 30 s, 1, 2, 4 and then every 5 minutes.
 * Growing, so an outage isn't answered with a burst of logins, which looks bad to WhatsApp.
 */
export function retryDelayMs(attempt) {
  return Math.min(300_000, 15_000 * 2 ** Math.min(10, Math.max(0, attempt)));
}

/** Why a start failed, for people: network trouble in plain words, anything else as it is. */
export function startProblem(err) {
  const text = String(err?.message || err);
  return /net::ERR_|EAI_AGAIN|ENOTFOUND|ECONN|ETIMEDOUT|Couldn't load version|timed out/i.test(text)
    ? "WhatsApp can't be reached right now."
    : `Could not open WhatsApp Web (${text.slice(0, 120)}).`;
}

/** Constant-time compare for the shared secret. */
export function sameSecret(a, b) {
  const x = Buffer.from(String(a ?? ''));
  const y = Buffer.from(String(b ?? ''));
  if (x.length === 0 || x.length !== y.length) return false;
  let diff = 0;
  for (let i = 0; i < x.length; i += 1) diff |= x[i] ^ y[i];
  return diff === 0;
}
