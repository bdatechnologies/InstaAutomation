// Loaded before server.mjs in the tests: a pretend WhatsApp engine, so no Chrome and no phone.
// The test drives it with messages: { pid, do: 'ready' | 'crash' | 'message', number, msg }.
const { EventEmitter } = require('node:events');
const Module = require('node:module');

const clients = new Map();
const phones = new Map(); // hidden-number chat -> its real number, once WhatsApp says

class Client extends EventEmitter {
  constructor(options) {
    super();
    this.id = options.authStrategy.clientId;
  }
  async initialize() {
    clients.set(this.id, this);
    this.pupBrowser = new EventEmitter();
    this.open = true;
    process.send({ started: this.id });
    this.emit('qr', 'pretend-qr');
  }
  close() {
    if (!this.open) return;
    this.open = false;
    this.pupBrowser.emit('disconnected');
  }
  async logout() {
    this.close();
    // The real one also waits here, after Chrome is gone.
    await new Promise((r) => setTimeout(r, 20));
  }
  async destroy() {
    this.close();
  }
  async getContactLidAndPhone([lid]) {
    if (!phones.has(lid)) throw new Error('page is reloading');
    return [{ lid, pn: phones.get(lid) }];
  }
  async getChatById(chat) {
    return {
      sendStateTyping: async () => {},
      // Like the real one: our own send is announced first, its id comes back a moment later.
      sendMessage: async (content, options = {}) => {
        const media = content instanceof MessageMedia;
        const id = `sent-${++sends}`;
        const text = media ? options.caption || '' : content;
        process.send({ sent: { id, text, ...(media && { ...content, document: options.sendMediaAsDocument }) } });
        this.emit('message_create', message({
          id, fromMe: true, from: 'me@c.us', to: chat, body: text, type: media ? 'image' : 'chat',
        }));
        await new Promise((r) => setTimeout(r, 50));
        return { id: { _serialized: id } };
      },
    };
  }
  async getContactById() {
    return { pushname: 'Me Myself' };
  }
  async getMessageById(id) {
    if (kept.has(id)) return kept.get(id);
    return message({ id, from: 'a@c.us', type: 'image', hasMedia: true, file: { mimetype: 'image/jpeg', data: 'b2xk' } });
  }
  async getProfilePicUrl(jid) {
    if (jid === this.info?.wid?._serialized) return 'https://pps.whatsapp.net/me.jpg';
    return null;
  }
}
let sends = 0;
const kept = new Map(); // what the phone still has
class MessageMedia {
  constructor(mimetype, data, filename) {
    Object.assign(this, { mimetype, data, filename });
  }
}
// The file storage, without the internet.
const realFetch = global.fetch;
global.fetch = async (url, ...rest) =>
  String(url).startsWith('https://res.cloudinary.com/')
    ? String(url).includes('gone')
      ? new Response('', { status: 404 })
      : new Response(`bytes of ${url}`, { headers: { 'content-type': 'video/mp4' } })
    : realFetch(url, ...rest);
class LocalAuth {
  constructor({ clientId }) {
    this.clientId = clientId;
  }
}

const load = Module._load;
Module._load = function (name, ...rest) {
  if (name === 'whatsapp-web.js') return { Client, LocalAuth, MessageMedia };
  if (name === 'qrcode') return { toDataURL: async () => 'data:image/png;base64,' };
  return load.call(this, name, ...rest);
};

// The waits before trying again (2 s and longer), sped up.
const realSetTimeout = global.setTimeout;
global.setTimeout = (fn, ms, ...args) => realSetTimeout(fn, ms >= 2_000 ? ms / 100 : ms, ...args);

/** `file`: what the download gives, `slow`: how many times it gives nothing first. */
function message({ file, slow = 0, ...msg }) {
  return {
    type: 'chat', timestamp: 1_800_000_000, _data: {}, ...msg,
    id: { _serialized: msg.id },
    getContact: async () => ({ number: msg.from.split('@')[0], pushname: 'Asha' }),
    downloadMedia: async () => {
      process.send({ downloaded: msg.id });
      return slow-- > 0 ? undefined : file;
    },
  };
}

process.on('message', (m) => {
  const client = clients.get(`p${m.pid}`);
  if (m.do === 'crash') client.close();
  if (m.do === 'ready') {
    client.info = { wid: { user: m.number, _serialized: `${m.number}@c.us` }, pushname: 'Test' };
    client.emit('ready');
  }
  if (m.do === 'message') {
    if (m.number) phones.set(m.msg.from, `${m.number}@c.us`);
    const msg = message(m.msg);
    if (m.msg.slow) kept.set(m.msg.id, msg);
    client.emit(m.msg.fromMe ? 'message_create' : 'message', msg);
  }
});
