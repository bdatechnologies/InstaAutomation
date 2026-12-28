// Loaded before server.mjs in the tests: a pretend WhatsApp engine, so no Chrome and no phone.
// The test drives it with messages: { pid, do: 'ready' | 'crash', number }.
const { EventEmitter } = require('node:events');
const Module = require('node:module');

const clients = new Map();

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

// The 15 s wait before reconnecting, sped up.
const realSetTimeout = global.setTimeout;
global.setTimeout = (fn, ms, ...args) => realSetTimeout(fn, ms === 15_000 ? 150 : ms, ...args);

process.on('message', (m) => {
  const client = clients.get(`p${m.pid}`);
  if (m.do === 'crash') client.close();
  if (m.do === 'ready') {
    client.info = { wid: { user: m.number }, pushname: 'Test' };
    client.emit('ready');
  }
});
