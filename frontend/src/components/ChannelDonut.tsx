import { useLayoutEffect, useRef, useState, type MouseEvent } from 'react';
import { growIn, Rolling } from '../reportMotion';
import { CHANNEL_COLORS, channelName, type ChannelId } from './ChannelDot';

type Channel = Exclude<ChannelId, 'all'>;

const R = 42;
const THICK = 9;
const ROUND = 2 * Math.PI * R;
/** Between two parts, besides their round ends. */
const GAP = 3;
/** Even one chat among thousands is a dot that can be seen. */
const LEAST = THICK + GAP;

/** Where each part starts and how long its line is; the round ends stick out half a THICK each side. */
function partsOf(counts: number[]) {
  const total = counts.reduce((a, b) => a + b, 0);
  if (counts.length < 2) return counts.map(() => ({ start: 0, line: ROUND }));
  const spare = ROUND - LEAST * counts.length;
  let start = 0;
  return counts.map((n) => {
    const room = LEAST + (n / total) * spare;
    const part = { start: start + LEAST / 2, line: Math.max(0.01, room - LEAST) };
    start += room;
    return part;
  });
}

/** Never "0%" for a channel that has chats, nor "100%" when another has some too. */
function share(n: number, total: number): string {
  const pct = (n / total) * 100;
  if (pct > 0 && pct < 1) return '<1%';
  if (pct > 99 && pct < 100) return '99%';
  return `${Math.round(pct)}%`;
}

/** Which channels the chats came from: a ring, the total in its middle, and every channel beside it. */
export function ChannelDonut({ channels }: { channels: [Channel, number][] | null }) {
  const [picked, setPicked] = useState<Channel | null>(null);
  const ring = useRef<SVGSVGElement>(null);
  const list = (channels ?? []).filter(([, n]) => n > 0);
  const total = list.reduce((sum, [, n]) => sum + n, 0);
  const parts = partsOf(list.map(([, n]) => n));
  const shown = list.find(([id]) => id === picked);
  const any = list.length > 0;

  useLayoutEffect(() => {
    if (any && ring.current) return growIn(ring.current, 'turn');
  }, [any]);

  // A mouse shows it by pointing; a finger, or Enter, picks it and lets it go again.
  const press = (id: Channel) => (e: MouseEvent) => {
    if ((e.nativeEvent as PointerEvent).pointerType !== 'mouse') setPicked((cur) => (cur === id ? null : id));
  };
  const point = (id: Channel) => ({
    onPointerEnter: (e: { pointerType: string }) => e.pointerType === 'mouse' && setPicked(id),
    onPointerLeave: (e: { pointerType: string }) => e.pointerType === 'mouse' && setPicked(null),
    onClick: press(id),
  });

  return (
    <div className="flex items-center gap-7 max-md:gap-5">
      <div className="relative w-40 h-40 max-md:w-32 max-md:h-32 shrink-0">
        <svg ref={ring} viewBox="0 0 100 100" className="w-full h-full -rotate-90" aria-hidden>
          {!any && <circle cx="50" cy="50" r={R} fill="none" stroke="currentColor" strokeWidth={THICK} className="text-white/[0.06]" />}
          {list.map(([id], i) => (
            <circle
              key={id}
              {...point(id)}
              cx="50"
              cy="50"
              r={R}
              fill="none"
              stroke={CHANNEL_COLORS[id]}
              strokeWidth={THICK}
              strokeLinecap={list.length > 1 ? 'round' : 'butt'}
              strokeDasharray={`${parts[i].line} ${ROUND}`}
              strokeDashoffset={-parts[i].start}
              className={`donut-part ${shown && picked !== id ? 'opacity-30' : ''}`}
            />
          ))}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center text-center pointer-events-none">
          <span className="text-2xl max-md:text-xl leading-tight font-bold text-white tabular-nums">
            {shown?.[1].toLocaleString()}
            {/* Only out of sight meanwhile, or it would count up again each time. */}
            {channels && (
              <span className={shown ? 'hidden' : ''}>
                <Rolling value={total} format={(v) => Math.round(v).toLocaleString()} />
              </span>
            )}
          </span>
          <span className="text-[11px] text-zinc-400">
            {!channels ? '' : shown ? `${channelName(shown[0])} · ${share(shown[1], total)}` : total === 1 ? 'chat' : 'chats'}
          </span>
        </div>
      </div>
      {any ? (
        <ul className="flex-1 min-w-0 -my-1">
          {list.map(([id, n]) => (
            <li key={id}>
              <button
                type="button"
                {...point(id)}
                aria-pressed={picked === id}
                className={`w-full flex items-center gap-2.5 h-9 px-2.5 max-md:px-1.5 rounded-xl text-left text-xs transition-colors ${picked === id ? 'bg-white/[0.06]' : ''}`}
              >
                <span aria-hidden className="w-2 h-2 rounded-full shrink-0" style={{ background: CHANNEL_COLORS[id] }} />
                <span className="flex-1 min-w-0 truncate text-zinc-300">{channelName(id)}</span>
                <span className="tabular-nums font-medium text-white">{n.toLocaleString()}</span>
                <span className="max-md:hidden w-9 text-right tabular-nums text-zinc-500">{share(n, total)}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="flex-1 text-xs text-zinc-500">{channels ? 'No chats in this period.' : ''}</p>
      )}
    </div>
  );
}
