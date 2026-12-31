/**
 * The soft grey shapes shown while a page loads, laid out like what is about to appear, so
 * nothing jumps when it does. Only a slow connection shows them: see .bones in index.css.
 */

import { useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { lookOf, lookParts, pageLook, wholeLook } from '../shapes';

const HIDDEN_MS = 800; // as in shapes.css
const SHOWN_MS = HIDDEN_MS + 260; // and faded in

/* Loading often goes in steps, each with its own shapes. They act as one: the wait before they show,
   and their slow breathing, go on where the ones before were, without a gap or a jump. */
let began = 0;
let still = 0; // moving shapes would slow the app's start down
let up = 0;
let downAt = -Infinity;
// The ones that came with the page itself (shell.ts), from before this file was here. After a refresh
// they are the first thing there is, without a wait.
const shell = document.getElementById('shell');
const running = [...(shell?.querySelectorAll('.w') ?? [])].flatMap((w) => w.getAnimations())[0];
if (running) {
  began = performance.now() - Number(running.currentTime ?? 0) - SHOWN_MS;
  still = 1500;
}

/** How long shapes have been up already, for the ones that come now. */
function upFor(): number {
  const now = performance.now();
  const gap = up > 0 || shell?.isConnected ? 0 : now - downAt;
  // A page that was quick showed none: the next page waits from the start again.
  const seen = downAt - began > HIDDEN_MS;
  if (gap > (seen ? 300 : 100)) {
    began = now;
    still = 0;
  }
  return now - began;
}

function useStep(): CSSProperties {
  const [ms] = useState(upFor);
  useEffect(() => {
    up += 1;
    return () => {
      up -= 1;
      downAt = performance.now();
    };
  }, []);
  return { '--in': `${Math.round(HIDDEN_MS - ms)}ms`, '--breathe': `${Math.round(SHOWN_MS + still - ms)}ms` } as CSSProperties;
}

export function Bones({ className = '', label, children }: { className?: string; label?: string; children: ReactNode }) {
  return (
    <div role={label && 'status'} aria-label={label} className={`bones ${className}`} style={useStep()}>
      {children}
    </div>
  );
}

const card = 'bg-white/[0.04] border border-white/[0.03] rounded-[22px]';
const WIDTHS = ['w-2/5', 'w-1/2', 'w-1/3', 'w-3/5', 'w-2/5', 'w-1/2'];

export function Bone({ className = '' }: { className?: string }) {
  return <span className={`bone ${className}`} />;
}

/** Rows of a list. Without `boxed` they fill the card they are in. */
export function BoneRows({
  count = 6,
  lead = 'circle',
  boxed = true,
  label = 'Loading',
}: {
  count?: number;
  lead?: 'circle' | 'square' | 'none';
  boxed?: boolean;
  label?: string;
}) {
  return (
    <Bones label={label} className={`${boxed ? card : ''} overflow-hidden`}>
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="flex items-center gap-3 px-4 py-3 border-t border-white/[0.05] first:border-t-0">
          {lead !== 'none' && <Bone className={`w-9 h-9 shrink-0 ${lead === 'circle' ? 'rounded-full' : 'rounded-xl'}`} />}
          <span className="flex-1 min-w-0 space-y-2">
            <Bone className={`h-3 ${WIDTHS[i % WIDTHS.length]}`} />
            <Bone className={`h-2.5 ${WIDTHS[(i + 3) % WIDTHS.length]}`} />
          </span>
          <Bone className="h-5 w-16 rounded-full max-md:hidden" />
        </div>
      ))}
    </Bones>
  );
}

/** A title, then small number cards and two larger ones: Dashboard, or any page of cards. */
export function BonePage({ tiles = 4, title = true, label = 'Loading' }: { tiles?: number; title?: boolean; label?: string }) {
  return (
    <Bones label={label} className="space-y-5">
      {title && <Bone className="h-7 w-40 rounded-lg" />}
      {tiles > 0 && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          {Array.from({ length: tiles }, (_, i) => (
            <div key={i} className={`${card} p-5 h-[90px] space-y-3`}>
              <Bone className="h-2.5 w-20" />
              <Bone className="h-6 w-14 rounded-lg" />
            </div>
          ))}
        </div>
      )}
      <div className="grid md:grid-cols-2 gap-4">
        {[0, 1].map((n) => (
          <div key={n} className={`${card} p-5 space-y-5`}>
            <Bone className="h-3.5 w-36" />
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className="flex items-center gap-3">
                <Bone className="w-8 h-8 rounded-full shrink-0" />
                <span className="flex-1 space-y-2">
                  <Bone className={`h-3 ${WIDTHS[i + n]}`} />
                  <Bone className={`h-2.5 ${WIDTHS[i + 2]}`} />
                </span>
              </div>
            ))}
          </div>
        ))}
      </div>
    </Bones>
  );
}

/** A page's own shapes (shapes.ts), below its title, or with it when the title isn't there yet either. */
export function PageShapes({ look, title = false, label = 'Loading' }: { look?: string; title?: boolean; label?: string }) {
  const [html] = useState(() => {
    const { head, body } = lookParts(look ?? lookOf(window.location.pathname));
    return title ? head + body : body;
  });
  return (
    <Bones label={label}>
      <div className="sk-in" dangerouslySetInnerHTML={{ __html: html }} />
    </Bones>
  );
}

/** What takes the place of the whole app's shapes is simply there: fading in, it would blink. */
let steadyOver = 0;
function steady() {
  window.clearTimeout(steadyOver);
  const { dataset } = document.documentElement;
  dataset.steady = '';
  return () => {
    steadyOver = window.setTimeout(() => delete dataset.steady, 600);
  };
}

/** The whole app, for the moment before it knows who is signed in. With `beside`, only what is beside the menu. */
export function BoneApp({ beside }: { beside?: string }) {
  const step = useStep();
  useEffect(steady, []);
  const [html] = useState(() => (beside ? pageLook(beside) : wholeLook(lookOf(window.location.pathname))));
  return (
    <div
      role="status"
      aria-label="Loading"
      className={beside ? 'sk-in contents' : 'sk'}
      style={step}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
