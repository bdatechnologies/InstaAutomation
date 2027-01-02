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
  async getProfilePicUrl() {
    return null;
  }
}
class LocalAuth {
  constructor({ clientId }) {
    this.clientId = clientId;
  }
}

const load = Module._load;
Module._load = function (name, ...rest) {
  if (name === 'whatsapp-web.js') return { Client, LocalAuth };
  if (name === 'qrcode') return { toDataURL: async () => 'data:image/png;base64,' };
  return load.call(this, name, ...rest);
};

// The waits before trying again (2 s and longer), sped up.
const realSetTimeout = global.setTimeout;
global.setTimeout = (fn, ms, ...args) => realSetTimeout(fn, ms >= 2_000 ? ms / 100 : ms, ...args);

process.on('message', (m) => {
  const client = clients.get(`p${m.pid}`);
  if (m.do === 'crash') client.close();
  if (m.do === 'ready') {
    client.info = { wid: { user: m.number }, pushname: 'Test' };
    client.emit('ready');
  }
  if (m.do === 'message') {
    if (m.number) phones.set(m.msg.from, `${m.number}@c.us`);
    const user = m.msg.from.split('@')[0];
    client.emit('message', {
      type: 'chat', timestamp: 1_800_000_000, _data: {}, ...m.msg,
      id: { _serialized: m.msg.id },
      getContact: async () => ({ number: user, pushname: 'Asha' }),
    });
  }
});
