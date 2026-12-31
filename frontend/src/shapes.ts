/* What each page looks like before its content is here: grey shapes in the places, and of the sizes,
   of the real thing, so little moves when it comes. Plain text, because the build also writes them
   into the page itself (shell.ts), where they show before any other file has arrived. Their look
   is in shapes.css. When a page's layout changes, change its shapes here too. */

const bone = (w: string, h = 10, more = '') => `<i style="width:${w};height:${h}px;${more}"></i>`;
const pill = (w: number, more = '') => bone(`${w}px`, 32, `border-radius:99px;${more}`);
const WIDTHS = [40, 50, 33, 60, 40, 50];
const times = (n: number, one: (i: number) => string) => Array.from({ length: n }, (_, i) => one(i)).join('');

/** A row of a list: a picture (round, square or none), two lines, and a small pill at the end. */
const row = (i: number, lead: 'round' | 'square' | '' = '', end = true) =>
  `<div class="k-r">${lead && bone('36px', 36, `border-radius:${lead === 'round' ? 99 : 12}px`)}<div>${bone(`${WIDTHS[i % 6]}%`, 12)}${bone(`${WIDTHS[(i + 3) % 6]}%`)}</div>${end ? bone('64px', 20, 'border-radius:99px') : ''}</div>`;
const rows = (n: number, lead: 'round' | 'square' | '' = '', end = true) => times(n, (i) => row(i, lead, end));
/** A card. On a phone it can have another height. */
const card = (h: number, inside = '', phone = h) =>
  phone === h
    ? `<div class="k-c" style="height:${h}px">${inside}</div>`
    : `<div class="k-c k-d" style="height:${h}px">${inside}</div><div class="k-c k-p" style="height:${phone}px;margin-top:0">${inside}</div>`;
const grid = (n: number, phone: number, inside: string, more = '') =>
  `<div class="k-g ${n === 2 ? 'k-two' : ''}" style="--n:${n};--p:${phone};${more}">${inside}</div>`;
const head = (title: number, ...pills: number[]) =>
  `<div class="k-h">${bone(`${title}px`, 24, 'border-radius:8px')}${pills.map((w) => pill(w)).join('')}</div>`;
const heading = (w: number) => bone(`${w}px`, 14, 'margin-bottom:20px');
const number = bone('80px') + bone('56px', 24, 'margin-top:12px;border-radius:8px');
const menu = (n: number) =>
  times(n, (i) => `<div style="display:flex;gap:10px;align-items:center;margin-bottom:18px">${bone('24px', 24)}${bone(`${[88, 112, 72, 100][i % 4]}px`)}</div>`);
/** The switch between sections, above the title on a phone. */
const tabs = `<div class="k-p">${pill(213, 'height:38px;margin-bottom:16px')}</div>`;
const space = (h: number) => `<div style="height:${h}px"></div>`;
/** The settings pages' tabs, only there on a phone. */
const settingsTabs = `<div class="k-p"><div style="display:flex;gap:6px;height:65px">${[72, 83, 91, 74].map((w) => pill(w)).join('')}</div></div>`;
/** A phone's menu of settings: groups of rows, each with its name above. */
const groups = `<div class="k-p">${[3, 3, 2].map((n) => `<div style="height:47px;padding-top:22px">${bone('60px')}</div>${card(n * 55, menu(n).replaceAll('margin-bottom:18px', 'margin-bottom:29px'))}`).join('')}</div>`;
const field = bone('72px') + bone('100%', 38, 'margin:10px 0 20px;border-radius:12px');
const person = `<div style="display:flex;gap:12px;align-items:center">${bone('44px', 44, 'border-radius:99px')}<div>${bone('110px', 12)}${bone('60px', 10, 'margin-top:8px')}</div></div>`;

interface Look {
  head: string;
  body: string;
}

const LOOKS: Record<string, Look> = {
  dashboard: {
    head: head(97),
    body:
      space(4) +
      grid(4, 2, times(4, () => card(98, number, 74))) +
      `<div style="height:29px;padding-top:4px">${bone('96px')}</div>` +
      grid(3, 1, times(3, () => card(78, `<div style="display:flex;gap:12px;align-items:center">${bone('40px', 40, 'border-radius:12px')}<div>${bone('80px')}${bone('32px', 14, 'margin-top:8px')}</div></div>`, 70)), 'margin-top:0') +
      grid(2, 1, card(382, heading(144) + rows(5, 'round')) + card(382, heading(110) + rows(5)), 'gap:16px;margin-top:20px'),
  },
  reports: {
    head: head(80),
    body:
      `<div class="k-p">${pill(114, 'margin:-2px 0 22px')}</div>` +
      space(4) +
      grid(4, 2, times(4, () => card(119, number, 111))) +
      grid(2, 1, times(2, () => card(245, heading(144) + bone('100%', 150, 'border-radius:12px'))), 'gap:16px;margin-top:20px') +
      grid(2, 1, times(2, () => card(346, heading(144) + rows(4))), 'gap:16px;margin-top:20px'),
  },
  chatbot: {
    head: tabs + head(210, 95),
    body: [284, 206]
      .map(
        (h, i) =>
          `<div style="${i ? 'padding-top:52px' : 'padding-top:37px'}">${`<div style="display:flex;gap:12px">${bone('30px', 30, 'border-radius:10px')}<div style="flex:1">${bone('200px', 16, 'margin:7px 0 0')}</div></div>`}</div>` +
          (i ? space(21) : `<div style="display:flex;gap:8px;margin:21px 0 19px;overflow:hidden">${times(5, (n) => pill([168, 180, 188, 140, 150][n], 'height:28px'))}</div>`) +
          card(h, rows(3, '', true)),
      )
      .join(''),
  },
  flows: {
    head: tabs + head(127, 150),
    body: `<div style="display:flex;gap:8px;margin:-6px 0 18px;overflow:hidden">${times(5, (i) => pill([44, 104, 106, 94, 82][i]))}</div>${card(390, rows(6, 'square'))}`,
  },
  knowledge: {
    head: head(240),
    body: grid(
      2,
      1,
      `<div>${card(78, `<div style="display:flex;justify-content:space-between;align-items:center;height:44px">${bone('90px', 16)}${pill(150)}</div>`, 125)}${space(15)}${card(593, heading(160) + bone('100%', 38, 'border-radius:12px;margin-bottom:28px') + rows(8))}</div>` +
        `<div class="k-d">${card(78, `<div style="display:flex;justify-content:space-between;align-items:center;height:44px">${bone('90px', 16)}${pill(300)}</div>`)}${space(15)}${card(594, heading(100) + space(24) + rows(8))}</div>`,
      'gap:16px',
    ),
  },
  'help-center': {
    head: head(102, 125),
    body: `${pill(167, 'height:38px;margin-bottom:15px')}<div class="k-x"><div class="k-a">${card(164, rows(2))}</div><div>${card(480, rows(7))}</div></div>`,
  },
  projects: {
    head: head(82, 125),
    body: space(4) + grid(3, 1, times(4, () => card(188, person + `<div style="display:flex;gap:56px;margin-top:52px">${times(3, () => `<div>${bone('48px', 18)}${bone('40px', 8, 'margin-top:8px')}</div>`)}</div>`)), 'gap:13px'),
  },
  team: {
    head: head(55, 150),
    body: `${grid(4, 1, times(3, () => card(194, person + `<div style="display:flex;gap:8px;margin-top:20px">${bone('50%', 60, 'border-radius:16px;flex:1')}${bone('50%', 60, 'border-radius:16px;flex:1')}</div>`)), 'gap:12px;grid-template-columns:repeat(auto-fill,minmax(min(270px,100%),1fr))')}${space(15)}${card(480, heading(70) + rows(8, '', true))}`,
  },
  general: {
    head: settingsTabs + head(150),
    body: `${groups}<div class="k-x k-d"><div class="k-a">${card(520, menu(10))}</div><div>${card(900, `<div style="display:flex;gap:12px;align-items:center;margin-bottom:40px">${bone('30px', 30, 'border-radius:10px')}${bone('100px', 16)}</div>` + rows(9, 'square'))}</div></div>`,
  },
  channels: {
    head: settingsTabs + head(118),
    body:
      space(31) +
      card(391, bone('96px') + bone('130px', 18, 'margin:16px 0') + bone('100%', 210, 'border-radius:14px') + `<div style="display:flex;gap:8px;margin-top:24px;overflow:hidden">${times(5, (i) => pill([142, 122, 124, 121, 97][i]))}</div>`, 529) +
      `<div style="height:40px;padding-top:6px">${bone('90px')}</div>` +
      grid(2, 1, card(323, person + space(20) + rows(3)) + card(160, person), 'gap:16px;margin-top:0'),
  },
  updates: {
    head: settingsTabs + head(100, 118),
    body: `${space(8)}<div class="k-g k-side" style="--n:1;--p:1;gap:16px"><div>${card(81, bone('130px', 12) + bone('220px', 10, 'margin-top:12px'))}${space(16)}${card(700, rows(10, 'square'))}</div><div class="k-d k-pre">${card(620, heading(120) + field + field + rows(5))}</div></div>`,
  },
  banners: {
    head: settingsTabs + head(100, 118),
    body: card(230, rows(3, 'square')),
  },
  editor: {
    head: settingsTabs + `<div class="k-d">${head(82, 210)}</div><div class="k-p">${space(1)}<div style="margin-top:-12px">${head(82, 90)}</div>${pill(210, 'margin:-12px 0 14px')}</div>`,
    body: `${groups}<div class="k-x k-d"><div class="k-a">${card(560, menu(12))}</div><div>${card(518, heading(120) + times(4, () => field))}</div></div>`,
  },
};

const box = (inside: string, kind = 'm', more = '') => `<div class="b ${kind}" style="${more}"><div class="w">${inside}</div></div>`;
const RAIL = `<div class="b s"><div class="w">${times(12, () => '<i></i>')}</div></div><div class="b t"></div>`;
const FOOT = '<div class="b f"></div>';
const folders = (n: number) => `<div class="b k-d" style="width:208px;padding:16px"><div class="w">${bone('70px', 14, 'margin-bottom:24px')}${menu(n)}</div></div>`;

/** Which page has which look. The server reads this list too (app/core/shell.py). */
export const PLACES: Record<string, string> = {
  dashboard: 'dashboard',
  reports: 'reports',
  automations: 'chatbot',
  'automations/instagram': 'flows',
  'automations/banners': 'banners',
  flows: 'chatbot',
  'flows/*': 'flow',
  inbox: 'inbox',
  tickets: 'tickets',
  contacts: 'contacts',
  knowledge: 'knowledge',
  'help-center': 'help-center',
  projects: 'projects',
  team: 'team',
  settings: 'general',
  'settings/chat-editor': 'editor',
  'settings/channels': 'channels',
  'settings/updates': 'updates',
  'settings/banners': 'banners',
  '*': 'dashboard',
};

export function lookOf(path: string): string {
  const [first, second] = path.replace(/^\/+|\/+$/g, '').split('/');
  return PLACES[`${first}/${second}`] ?? PLACES[second ? `${first}/*` : first] ?? PLACES[first] ?? PLACES['*'];
}

/* Pages with their own cards instead of one large one. */
const WHOLE: Record<string, string> = {
  inbox:
    RAIL +
    folders(12) +
    `<div class="b k-d" style="width:280px;padding:16px 12px"><div class="w">${bone('90px', 14, 'margin-bottom:26px')}${bone('100%', 30, 'border-radius:8px;margin-bottom:14px')}${rows(9, 'round', false)}</div></div>` +
    `<div class="b m k-d"></div>` +
    `<div class="b m k-p" style="padding:12px"><div class="w">${head(90, 60)}${space(37)}${bone('100%', 34, 'border-radius:10px;margin-bottom:14px')}${rows(8, 'round', false)}</div></div>` +
    FOOT,
  tickets:
    RAIL +
    folders(11) +
    box(
      `<div class="k-d">${`<div style="display:flex;justify-content:space-between;margin-bottom:16px">${pill(141)}${pill(220)}</div>`}</div><div class="k-p">${head(90, 141)}${space(40)}</div>` +
        `<div class="k-l">${card(680, rows(11, ''), 520)}</div>` +
        `<div class="k-v">${space(38)}${grid(3, 1, times(3, () => card(181, number)), 'gap:13px')}${grid(2, 1, card(139, heading(120)) + card(139, heading(120)), 'gap:12px;margin-top:13px')}</div>`,
      'm',
      'padding:12px 16px',
    ) +
    FOOT,
  contacts:
    RAIL +
    box(
      `<div class="k-d">${`<div class="k-h">${bone('90px', 24, 'border-radius:8px')}${pill(288)}${pill(105)}${pill(113)}</div>`}</div><div class="k-p">${head(90)}${bone('100%', 36, 'border-radius:99px;margin-bottom:12px')}${bone('100%', 36, 'border-radius:99px;margin-bottom:13px')}</div>` +
        `<div class="k-x"><div class="k-a k-d">${card(170, menu(3))}</div><div>${card(682, rows(11, 'round'), 501)}</div></div>`,
    ) +
    FOOT,
  flow:
    `<div style="display:flex;flex-direction:column;gap:6px;flex:1;min-width:0"><div class="b" style="height:55px;padding:11px 14px"><div class="w" style="display:flex;justify-content:space-between">${pill(130)}${pill(180)}</div></div>` +
    `<div class="b" style="flex:1;position:relative"><div class="w">${[[106, 253, 241, 134], [473, 253, 242, 123], [863, 379, 298, 93]].map(([x, y, w, h], i) => `<div class="k-c ${i ? 'k-d' : ''}" style="position:absolute;margin:0;left:${x / 12.68}%;top:${y}px;width:${w}px;height:${h}px;border-radius:12px">${heading(80)}${bone('70%')}</div>`).join('')}</div></div></div>`,
};

/** The title and buttons, and what is below them. */
export const lookParts = (name: string): Look => LOOKS[name] ?? LOOKS.dashboard;

/** The page's own cards, beside the menu. */
export const pageLook = (name: string): string => {
  const { head: top, body } = lookParts(name);
  if (name !== 'editor') return box(top + body);
  return box(top + body, 'm', 'padding:14px 16px') + `<div class="b k-wide" style="width:43.5%;padding:17px"><div class="w">${bone('84px', 18, 'margin:2px 0 18px')}${bone('100%', 660, 'border-radius:16px')}</div></div>`;
};

/** The whole window, menu and all. */
export const wholeLook = (name: string): string => WHOLE[name] ?? RAIL + pageLook(name) + FOOT;
