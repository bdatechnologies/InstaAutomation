import { flushSync } from 'react-dom';
import { api, getProjectId, holdAnswersDuring, stillness } from './api';
import { savedChatList, TOP_PATH, type TopOfList } from './chatListCache';

/**
 * The iPhone "zoom" between a row (a contact, a ticket, an automation) and what it opens (its chat,
 * or the editor): the row grows into the chat, a contact's photo and name fly to the header, and going back plays it in reverse.
 *
 * A row is marked with data-zoom-id ("c:<chat>", "t:<ticket>" or "f:<automation>"), what flies with data-vt="face"
 * and "name", and the part of the page that scrolls with data-zoom-scroll.
 *
 * Uses the browser's View Transitions (what moves where is in index.css, "zoom"). Phones, where it
 * is barely seen, browsers without it, and people who ask for less motion, simply switch pages.
 */

/** The most the click may wait for the chat's messages, so they're there as it opens. */
const WAIT_MS = 90;
const ROW = 'zoom-row';

let preload: { key: string; until: number; data: Promise<unknown> } | null = null;
let list: { project: number | null; until: number; data: Promise<TopOfList | null> } | null = null;
const keyOf = (id: string) => `${getProjectId()}:${id}`;

/** Reading a long answer takes a moment too, so it is held once more: the zoom may have begun. */
const load = (path: string): Promise<unknown> =>
  api(path, {}, true)
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
    .then((data) => stillness(true).then(() => data));

/** The top of the Inbox's chat list. */
export const loadTopOfList = (): Promise<TopOfList | null> =>
  api(TOP_PATH, {}, true)
    .then(async (r) => (r.ok ? { rows: await r.json(), totals: r.headers.get('X-Chat-Totals') } : null))
    .catch(() => null)
    .then((data) => stillness(true).then(() => data));

/** Ask for that ahead of the Inbox itself, which takes it if it's opened by then. */
export function preloadList(forMs = 3000) {
  const project = getProjectId();
  if (project !== null && savedChatList(project)) return; // the Inbox shows the list it had, then refreshes it once
  list = { project, until: Date.now() + forMs, data: loadTopOfList() };
}

/** Signing out: nothing loaded ahead is left for the next person. */
export function forgetPreloads() {
  preload = null;
  list = null;
  flow = null;
}

/** Start loading a chat as the row is pressed. Not yet "seen": the Inbox does that on opening. */
export function preloadChat(id: string, withList = true, forMs = 3000) {
  preload = { key: keyOf(id), until: Date.now() + forMs, data: load(`/api/inbox/threads/${id}?limit=100&seen=false`) };
  if (withList) preloadList();
}

/** The top of the chat list, asked for along with the chat. */
export function takePreloadedList(): Promise<TopOfList | null> | null {
  const l = list;
  list = null;
  return l && l.project === getProjectId() && Date.now() < l.until ? l.data : null;
}

/** The chat being preloaded, once, if it is this one and only just asked for. */
export function takePreloadedChat(id: string): Promise<unknown> | null {
  const p = preload;
  preload = null;
  return p && p.key === keyOf(id) && Date.now() < p.until ? p.data : null;
}

let flow: { id: number; at: number; data: Promise<unknown> } | null = null;

/** Start loading an automation as its row is pressed. */
export function preloadFlow(id: number) {
  flow = { id, at: Date.now(), data: load(`/api/flows/${id}`) };
}

/** The automation being preloaded, once, if it is this one and only just asked for. */
export function takePreloadedFlow(id: number): Promise<unknown> | null {
  const f = flow;
  flow = null;
  return f && f.id === id && Date.now() - f.at < 3000 ? f.data : null;
}

const rowOf = (rowId: string) => document.querySelector<HTMLElement>(`[data-zoom-id="${CSS.escape(rowId)}"]`);
const scroller = () => document.querySelector<HTMLElement>('[data-zoom-scroll]');

/** Only what the row has flies. A ticket's row has neither, so the chat's stay in the card. */
function markParts(row: HTMLElement | null) {
  const parts = ['face', 'name'].filter((part) => row?.querySelector(`[data-vt="${part}"]`));
  document.documentElement.dataset.zoomParts = parts.join(' ');
}

let comingBack = false;
/** True while a page is being drawn again to land on: it should look as it was left. */
export const isComingBack = () => comingBack;

let latest: ViewTransition | null = null;
/** Once nothing is zooming any more (at once, if nothing is). */
export const zoomLanded = (): Promise<unknown> =>
  document.documentElement.dataset.zoom && latest ? latest.finished.catch(() => undefined) : Promise.resolve();

/** The list behind a chat that is opening: only what will be seen is drawn, and on phones nothing. */
export const rowsToOpenWith = (): number | null => {
  if (!opening) return null;
  return isPhone() ? 0 : 1;
};
let opening = false;
const isPhone = () => window.innerWidth < 768;

/** How far down the list that is being landed on was scrolled; null when not coming back. */
export const landingAt = () => (landing ? left.top : null);
let landing = false;

/** How far the list was scrolled when a row was opened, and how far below its top that row was. */
let left = { row: '', top: 0, at: 0 };

/** Lists note the real heights of their rows here, just before one of them opens. */
export const beforeOpening = new Set<() => void>();

function run(direction: 'open' | 'back', update: () => void | Promise<void>, instant: () => void) {
  const root = document.documentElement;
  if (!document.startViewTransition || isPhone() || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    delete root.dataset.zoomParts;
    delete root.dataset.zoomTo;
    document.querySelectorAll(`.${ROW}`).forEach((el) => el.classList.remove(ROW));
    instant();
    return;
  }
  root.dataset.zoom = direction;
  const transition = document.startViewTransition(update);
  latest = transition;
  // From the click until it lands, only the chat itself is let in, while the page is being built.
  holdAnswersDuring(transition.finished, transition.updateCallbackDone);
  transition.ready.catch(() => undefined); // skipped (a newer one started, or the tab is hidden)
  void transition.finished
    .catch(() => undefined)
    .then(() => {
      if (latest !== transition) return;
      delete root.dataset.zoom;
      delete root.dataset.zoomParts;
      delete root.dataset.zoomTo;
      delete root.dataset.zoomLost;
      document.querySelectorAll(`.${ROW}`).forEach((el) => el.classList.remove(ROW));
    });
}

export function zoomIntoChat(chatId: string, rowId: string, show: () => void) {
  if (preload?.key !== keyOf(chatId)) preloadChat(chatId); // opened with the keyboard
  zoomIntoRow(rowId, show);
}

export function zoomIntoFlow(id: number, show: () => void) {
  if (flow?.id !== id) preloadFlow(id);
  zoomIntoRow(`f:${id}`, show);
}

function zoomIntoRow(rowId: string, page: () => void) {
  const show = () => {
    opening = !rowId.startsWith('f:');
    flushSync(page);
    opening = false;
  };
  document.querySelectorAll(`.${ROW}`).forEach((el) => el.classList.remove(ROW));
  const row = rowOf(rowId);
  beforeOpening.forEach((note) => note());
  const list = scroller();
  left = { row: rowId, top: list?.scrollTop ?? 0, at: row && list ? row.getBoundingClientRect().top - list.getBoundingClientRect().top : 0 };
  row?.classList.add(ROW);
  markParts(row);
  document.documentElement.dataset.zoomTo = rowId.startsWith('f:') ? 'editor' : 'chat';
  run(
    'open',
    async () => {
      show();
      const until = performance.now() + WAIT_MS;
      while (performance.now() < until && !document.querySelector('[data-vt="chat"][data-loaded="true"]')) {
        await new Promise((r) => window.setTimeout(r, 10));
      }
    },
    show,
  );
}

export function zoomBackToRow(chatId: string | null, rowId: string, show: () => void) {
  // Another chat was picked in the Inbox meanwhile: land on that person, if the page lists people.
  const current = document.querySelector<HTMLElement>('[data-vt="chat"]')?.dataset.chat ?? chatId;
  const target = current === chatId ? rowId : rowId.startsWith('c:') ? `c:${current}` : '';
  document.documentElement.dataset.zoomParts = target.startsWith('c:') ? 'face name' : target.startsWith('f:') ? 'name' : '';
  document.documentElement.dataset.zoomTo = rowId.startsWith('f:') ? 'editor' : 'chat';
  if (left.row !== rowId) left = { row: '', top: 0, at: 0 };
  const land = () => {
    comingBack = true;
    landing = left.row === target; // someone else can be anywhere in the list
    flushSync(show);
    comingBack = landing = false;
    const row = target ? rowOf(target) : null;
    const list = scroller();
    // Drawn for good: left to the browser, they were a guessed height for one frame as the zoom
    // ended, and the whole list jumped by a pixel.
    list?.querySelectorAll('.list-block:has(> *)').forEach((block) => block.setAttribute('data-landed', ''));
    if (row && list) {
      if (left.row === rowId) list.scrollTop = left.top;
      // The rows above are only guessed heights: put this one back exactly where it was.
      const off = left.row === target ? row.getBoundingClientRect().top - list.getBoundingClientRect().top - left.at : 0;
      if (off && Math.abs(off) < 40) list.scrollTop += off;
      const [r, l] = [row.getBoundingClientRect(), list.getBoundingClientRect()];
      if (r.top < l.top || r.bottom > l.bottom) row.scrollIntoView({ block: 'center' });
    }
    return row;
  };
  run(
    'back',
    () => {
      const row = land();
      row?.classList.add(ROW);
      // Its row isn't in the list any more, like a ticket closed meanwhile: the chat just fades.
      document.documentElement.toggleAttribute('data-zoom-lost', !row);
    },
    () => {
      land();
    },
  );
}
