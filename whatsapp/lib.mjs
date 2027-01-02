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
    ptv: 'a video',
    audio: 'a voice note',
    ptt: 'a voice note',
    document: 'a file',
    sticker: 'a sticker',
    location: 'a location',
    live_location: 'a live location',
    vcard: 'a contact card',
    multi_vcard: 'some contact cards',
  };
  return `(Sent ${kinds[type] || 'something'} on WhatsApp. Open WhatsApp on the phone to see it.)`;
}

/** Messages with something to download. WhatsApp can announce one before its file is ready. */
export function isFile(type) {
  return ['image', 'video', 'ptv', 'audio', 'ptt', 'document', 'sticker'].includes(type);
}

/** Bigger files stay on the phone: they would fill the free storage. The API says the same. */
export const MAX_MEDIA_BYTES = 15 * 1024 * 1024;

const DOCUMENTS = {
  pdf: 'application/pdf',
  doc: 'application/msword',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  xls: 'application/vnd.ms-excel',
  xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  ppt: 'application/vnd.ms-powerpoint',
  pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  csv: 'text/csv',
  txt: 'text/plain',
  zip: 'application/zip',
};

/**
 * How a file from our storage goes out: where to fetch it and as what. Null for any other
 * address, so this service can't be made to open pages for someone.
 */
export function outgoingFile(rawUrl, name = '') {
  let url;
  try {
    url = new URL(String(rawUrl));
  } catch {
    return null;
  }
  if (url.origin !== 'https://res.cloudinary.com') return null;
  const kind = url.pathname.match(/^\/[^/]+\/(image|video|raw)\/upload\//)?.[1];
  if (!kind) return null;
  const ext = url.pathname.match(/\.([a-z0-9]+)$/i)?.[1].toLowerCase() || '';
  const filename = String(name || url.pathname.split('/').pop()).slice(0, 200);
  if (kind === 'raw') {
    return { url: url.href, mime: DOCUMENTS[ext] || 'application/octet-stream', filename, document: true };
  }
  if (kind === 'image') {
    // WhatsApp shows JPG and PNG everywhere; the storage turns the others (WebP, HEIC) into JPG.
    const plain = ['jpg', 'jpeg', 'png'].includes(ext);
    const href = plain ? url.href : url.href.replace('/image/upload/', '/image/upload/f_jpg/');
    return { url: href, mime: ext === 'png' ? 'image/png' : 'image/jpeg', filename, document: false };
  }
  // Other kinds of video may not play on every phone: as a file they always arrive.
  return { url: url.href, mime: '', filename, document: !['mp4', 'mp3', 'm4a', 'ogg'].includes(ext) };
}

const CUT = '\n\n(Cut here. Open WhatsApp on the phone to read the rest.)';
const MAX_TEXT = 7_900; // the API keeps 8,000

/** A location as a map link. The API knows it by its first line: the bot doesn't answer it. */
function locationText(type, { lat, lng, isLive, place } = {}) {
  const known = typeof lat === 'number' && typeof lng === 'number' && Math.abs(lat) <= 90 && Math.abs(lng) <= 180;
  if (!known) return '';
  const live = type === 'live_location' || Boolean(isLive);
  const where = String(place ?? '').trim().slice(0, 300);
  const link = `https://www.google.com/maps?q=${lat.toFixed(6)},${lng.toFixed(6)}`;
  return [live ? '📍 Live location (where it started)' : '📍 Location', where, link].filter(Boolean).join('\n');
}

/** The names and numbers on contact cards. Like a location, for a person and not for the bot. */
function contactsText(cards) {
  const people = (Array.isArray(cards) ? cards : []).map((card) => {
    const lines = String(card ?? '').replace(/\r?\n[ \t]/g, '').split(/\r?\n/); // long lines are folded
    const all = (key) =>
      lines
        .filter((line) => new RegExp(`^(?:item\\d+\\.)?${key}[;:]`, 'i').test(line))
        .map((line) => line.slice(line.indexOf(':') + 1).replace(/\\n/gi, ' ').replace(/\\(.)/g, '$1').trim().slice(0, 150))
        .filter(Boolean);
    return [...new Set([all('FN')[0] || all('N')[0]?.replace(/;+/g, ' ').trim(), ...all('TEL').slice(0, 5)])].filter(Boolean).join('\n');
  }).filter(Boolean);
  if (!people.length) return '';
  const more = people.length > 20 ? [`and ${people.length - 20} more`] : [];
  return `👤 ${people.length > 1 ? 'Contacts' : 'Contact'}\n${[...people.slice(0, 20), ...more].join('\n\n')}`;
}

/** What the team reads for one message. A photo with words under it says there is a photo. */
export function messageText({ type, hasMedia, body, location, cards }) {
  // A location's body is the code of its small map picture.
  if (type === 'location' || type === 'live_location') return locationText(type, location) || mediaPlaceholder(type);
  let text = String(body ?? '').trim();
  if (type === 'vcard' || type === 'multi_vcard') text = contactsText(cards) || mediaPlaceholder(type); // its body is code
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
