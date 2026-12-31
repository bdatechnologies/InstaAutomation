import { useEffect, useState, type ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';
import { BELL_RING_EVENT } from './NotificationBell';

/*
 * Sidebar icons, a family with the notification bell: hollow normally and solid for the page
 * you are on. Like the tabs of an iPhone app, a clicked icon stays still and just turns solid.
 * (Each used to shrink, spin or pop on a click: at this size it looked like a glitch.)
 * Only the Live Inbox bubble moves: a small hop when a message arrives, together with the bell.
 * The CSS lives here (not index.css) and is added once by <RailIconStyles />.
 */

export type RailIconKind =
  | 'dashboard'
  | 'flows'
  | 'inbox'
  | 'tickets'
  | 'reports'
  | 'contacts'
  | 'knowledge'
  | 'help-center'
  | 'projects'
  | 'team'
  | 'settings'
  | 'bell'
  | 'pop';

const KNOWN = new Set<string>([
  'dashboard',
  'flows',
  'inbox',
  'tickets',
  'reports',
  'contacts',
  'knowledge',
  'help-center',
  'projects',
  'team',
  'settings',
  'bell',
]);

export function railKind(id: string): RailIconKind {
  return (KNOWN.has(id) ? id : 'pop') as RailIconKind;
}

/*
 * Lucide's shapes (the chat bubble, the question mark and the folder are iPhone-like ones in
 * the same line), drawn here so they can fill in: `ri-f` turns solid on the open page, and
 * `ri-c` (a line) or `ri-h` (a hole) is then cut out of it in the row's own colour.
 */
const GLYPHS: Partial<Record<RailIconKind, ReactNode>> = {
  dashboard: (
    <>
      <rect className="ri-f" x="3" y="3" width="7" height="9" rx="1.5" />
      <rect className="ri-f" x="14" y="3" width="7" height="5" rx="1.5" />
      <rect className="ri-f" x="14" y="12" width="7" height="9" rx="1.5" />
      <rect className="ri-f" x="3" y="16" width="7" height="5" rx="1.5" />
    </>
  ),
  flows: (
    <>
      <path d="M7 11v4a2 2 0 0 0 2 2h4" />
      <rect className="ri-f" x="3" y="3" width="8" height="8" rx="2" />
      <rect className="ri-f" x="13" y="13" width="8" height="8" rx="2" />
    </>
  ),
  inbox: <path className="ri-f" d="M9.6 19.06A10 8.3 0 1 0 5.2 17.09C5.7 18.4 5 20 3.8 21.2 5.9 21 8 20.2 9.6 19.06Z" />,
  tickets: (
    <>
      <path className="ri-f" d="M2 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2Z" />
      <path className="ri-c" d="M13 6v1.5M13 11.2v1.6M13 16.5V18" />
    </>
  ),
  reports: (
    <>
      <path d="M3 3v16a2 2 0 0 0 2 2h16" />
      <path className="ri-bar" d="M8 17v-3" />
      <path className="ri-bar" d="M13 17V5" />
      <path className="ri-bar" d="M18 17V9" />
    </>
  ),
  contacts: (
    <>
      <path className="ri-f" d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
      <circle className="ri-f" cx="9" cy="7" r="4" />
      <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
      <path d="M16 3.13a4 4 0 0 1 0 7.75" />
    </>
  ),
  knowledge: (
    <>
      <path className="ri-f" d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z" />
      <path className="ri-c" d="M12 7v14" />
    </>
  ),
  'help-center': (
    <>
      <circle className="ri-f" cx="12" cy="12" r="10" />
      <path className="ri-c" d="M9.1 9a3 3 0 0 1 5.8 1c0 2-2.9 2.4-2.9 4M12 17.2v.01" />
    </>
  ),
  projects: (
    <>
      <path className="ri-f" d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z" />
      <path className="ri-c" d="M2 10.2h20" />
    </>
  ),
  team: (
    <>
      <path className="ri-f" stroke="none" d="M10 15H6a4 4 0 0 0-4 4v2h10.5a7 7 0 0 1-2.5-6Z" />
      <path d="M10 15H6a4 4 0 0 0-4 4v2" />
      <circle className="ri-f" cx="9" cy="7" r="4" />
      <g>
        <circle cx="18" cy="15" r="3" />
        <path d="m21.7 16.4-.9-.3M15.2 13.9l-.9-.3M16.6 18.7l.3-.9M19.1 12.2l.3-.9M19.6 18.7l-.4-1M16.8 12.3l-.4-1M14.3 16.6l1-.4M20.7 13.8l1-.4" />
      </g>
    </>
  ),
  settings: (
    <>
      <path className="ri-f" d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z" />
      <circle className="ri-h" cx="12" cy="12" r="3" />
    </>
  ),
};

export function RailIcon({
  icon: Icon,
  kind,
  active,
  className = 'w-4 h-4',
}: {
  /** Drawn for a `kind` without a shape of its own above. */
  icon: LucideIcon;
  kind: RailIconKind;
  /** This page is open: the icon is solid. */
  active: boolean;
  className?: string;
}) {
  const [hops, setHops] = useState(0);
  useEffect(() => {
    if (kind !== 'inbox') return;
    const hop = () => setHops((n) => n + 1);
    window.addEventListener(BELL_RING_EVENT, hop);
    return () => window.removeEventListener(BELL_RING_EVENT, hop);
  }, [kind]);
  const glyph = GLYPHS[kind];
  return (
    <span key={hops} aria-hidden className={`ri${hops ? ' ri-hop' : ''}${active ? ' ri-on' : ''} shrink-0`}>
      {glyph ? (
        <svg viewBox="0 0 24 24" className={`${className} overflow-visible`} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          {glyph}
        </svg>
      ) : (
        <Icon className={className} />
      )}
    </span>
  );
}

const CSS = `
.ri { display: inline-flex }
/* Icons sit at fractional pixel positions. An animating icon is drawn on its own layer at the
   exact spot; without this, it snapped to whole pixels when the animation ended, so the icon
   seemed to jump up a hair. Keeping it on its own layer all the time stops that jump. */
.ri svg { will-change: transform; backface-visibility: hidden }

/* Hollow, then solid on the open page. --ri-cut is the colour of that page's row. */
.ri { --ri-cut: #272729 }
:root[data-theme="light"] .ri { --ri-cut: #f5f6f7 }
.ri-f, .ri-h { fill: currentColor; fill-opacity: 0; transition: fill-opacity .16s ease }
.ri-c, .ri-bar { transition: stroke .16s ease, stroke-width .16s ease }
.ri-h { fill: var(--ri-cut) }
.ri-on .ri-f, .ri-on .ri-h { fill-opacity: 1 }
.ri-on .ri-c, .ri-on .ri-h { stroke: var(--ri-cut) }
.ri-on .ri-bar { stroke-width: 3.2px }

/* A message arrived: the chat bubble hops once, from its own size. */
.ri-hop svg { animation: ri-hop .45s ease-in-out; transform-origin: 15% 85% }
@keyframes ri-hop { 35% { transform: scale(1.14) rotate(-5deg) } }

/* The rows stay still when pressed. The highlight glides to the clicked one (RailPill). */
.rail-row { transition: color .16s ease, background-color .16s ease }
.rail-row:hover { transition-duration: .16s, 0s }
.rail-pill {
  position: absolute; left: 0; right: 0; top: 0; border-radius: 12px; pointer-events: none;
  background: rgb(255 255 255 / .08); will-change: transform;
  transition: transform .26s cubic-bezier(.3, .7, .2, 1)
}
:root[data-theme="light"] .rail-pill { background: rgb(15 23 42 / .045) }

@media (prefers-reduced-motion: reduce) {
  .ri svg { animation: none !important }
  .ri svg *, .rail-row, .rail-pill { transition: none !important }
}
`;

/** Put once in the sidebar: the CSS for every RailIcon. */
export function RailIconStyles() {
  return <style>{CSS}</style>;
}
