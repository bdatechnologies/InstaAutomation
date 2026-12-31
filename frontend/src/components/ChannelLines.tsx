import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { heightAlong, smoothPath } from '../curve';
import { FLOATING, QUICK, SOFT, useGlide } from '../glide';
import { growIn } from '../reportMotion';
import { bucketLabel, type StatRange } from './channelUi';
import { ChartPicker } from './ChartPicker';

const W = 600;
const TOP = 10;
const FOOT = 4;
/** The upright line and its dots, the bright stretch, and the box with the numbers. */
const SPRINGS = [QUICK, SOFT, FLOATING];
/** Points further apart than this many pixels: jumping from one to the next would look jerky. */
const FAR_APART = 24;
/** The mouse has stopped: the mark settles on the nearest real point. */
const RESTED_MS = 130;

export interface ChannelLine {
  key: string;
  name: string;
  color: string;
  received: number[];
  replied: number[];
}

/** Text that rolls to its next value, like a counter. Each word rolls on its own, and only when it changes. */
function RollingLabel({ labels, at }: { labels: string[]; at: number }) {
  const columns = useMemo(() => {
    const words = labels.map((l) => l.split(/\s+/));
    const same = words.every((w) => w.length === words[0].length);
    const split = same ? words : labels.map((l) => [l]);
    return (split[0] ?? []).map((_, c) => {
      const rows: string[] = [];
      const rowOf = split.map((w) => {
        if (rows[rows.length - 1] !== w[c]) rows.push(w[c]);
        return rows.length - 1;
      });
      return { rows, rowOf };
    });
  }, [labels]);
  return (
    <span className="flex gap-[3px] h-5 overflow-hidden">
      {columns.map(({ rows, rowOf }, c) => (
        <span
          key={c}
          className="chart-roll flex flex-col items-center tabular-nums"
          style={{
            transform: `translateY(${-20 * (rowOf[at] ?? 0)}px)`,
            // A number is as wide as its digits: "6 PM" keeps no room for "10 PM".
            width: rows.every((r) => /^\d+$/.test(r)) ? `${rows[rowOf[at] ?? 0]?.length ?? 1}ch` : undefined,
          }}
        >
          {rows.map((r, n) => (
            <span key={n} className="h-5 leading-5 shrink-0">
              {r}
            </span>
          ))}
        </span>
      ))}
    </span>
  );
}

/**
 * Messages over time, a smooth line for each channel. With `focus` only that channel's line stays and
 * takes the whole height. Pointing at it, or touching it, a mark glides along with every number.
 */
export function ChannelLines({
  lines,
  focus = null,
  starts,
  range,
  height = 120,
  compact = false,
  pulse = 0,
  testId,
}: {
  lines: ChannelLine[];
  focus?: string | null;
  starts: number[];
  range: StatRange;
  height?: number;
  /** The small one in a channel's own card: no dates under it. */
  compact?: boolean;
  pulse?: number;
  testId?: string;
}) {
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const drawing = useRef<SVGSVGElement>(null);
  const near = useRef<SVGRectElement>(null);
  const cross = useRef<HTMLDivElement>(null);
  const tip = useRef<HTMLDivElement>(null);
  const day = useRef<HTMLSpanElement>(null);
  const dots = useRef(new Map<string, HTMLSpanElement>());
  /** The chart's width, measured once a day is picked and not on every frame. */
  const width = useRef(W);
  const [at, setAt] = useState<number | null>(null);
  // The last one read stays in the box while it fades out.
  const [read, setRead] = useState(0);
  const count = starts.length;
  const step = count > 1 ? W / (count - 1) : W;

  const drawn = useMemo(() => {
    const all = lines.map((l) => ({ ...l, values: l.received.map((v, i) => v + l.replied[i]) }));
    const most = (some: typeof all) => Math.max(1, ...some.flatMap((l) => l.values));
    const inFocus = all.filter((l) => focus === null || l.key === focus);
    const high = most(inFocus);
    const highest = most(all);
    return all.map((l) => {
      const shown = focus === null || l.key === focus;
      // A line on its way out keeps its own size: at another channel's it could shoot off the card.
      const max = shown ? high : highest;
      const pts = l.values.map((v, i) => ({ x: i * step, y: TOP + (1 - v / max) * (height - TOP - FOOT) }));
      const line = smoothPath(pts);
      return { ...l, shown, line, area: line && `${line} L${W},${height} L0,${height} Z`, last: pts[pts.length - 1], heightAt: heightAlong(pts) };
    });
  }, [lines, focus, height, step]);
  const shown = drawn.filter((l) => l.shown);
  const alone = shown.length === 1;

  const put = useCallback(
    (x: number, bright: number, floating: number) => {
      const wide = width.current;
      const px = (x / W) * wide;
      near.current?.setAttribute('x', String(bright - step));
      if (cross.current) cross.current.style.transform = `translateX(${px}px)`;
      if (tip.current) tip.current.style.transform = `translateX(${(floating / W) * wide}px)`;
      if (day.current) day.current.style.transform = `translateX(calc(${Math.max(26, Math.min(wide - 26, px))}px - 50%))`;
      for (const l of drawn) {
        const dot = dots.current.get(l.key);
        if (dot) dot.style.transform = `translate(${px}px, ${l.heightAt(x)}px)`;
      }
    },
    [drawn, step],
  );
  const goTo = useGlide(put, SPRINGS);
  const rest = useRef(0);
  useEffect(() => () => window.clearTimeout(rest.current), []);
  // With points far apart the mark follows the mouse itself, and settles on a point when it rests.
  const follow = (part: number) => {
    const wide = box.current?.clientWidth ?? W;
    width.current = wide;
    const nearest = Math.round(part * (count - 1)) * step;
    window.clearTimeout(rest.current);
    if ((step / W) * wide < FAR_APART) {
      goTo(nearest);
      return;
    }
    goTo(part * W);
    rest.current = window.setTimeout(() => goTo(nearest), RESTED_MS);
  };
  const pick = useCallback(
    (i: number | null) => {
      setAt(i);
      if (i !== null) {
        setRead(i);
        return;
      }
      window.clearTimeout(rest.current);
      goTo(null);
    },
    [goTo],
  );

  useLayoutEffect(() => {
    if (drawing.current) return growIn(drawing.current, 'along');
  }, []);

  const picked = at !== null;
  const i = Math.min(read, count - 1);
  const labels = useMemo(() => starts.map((s) => bucketLabel(s, range)), [starts, range]);
  const label = labels[i] ?? '';
  const rows = alone
    ? [
        { key: 'in', name: 'Received', color: shown[0].color, n: shown[0].received[i] },
        { key: 'out', name: 'Replied', color: null, n: shown[0].replied[i] },
      ]
    : shown.map((l) => ({ key: l.key, name: l.name, color: l.color, n: l.values[i] }));
  const texts = useMemo(
    () =>
      starts.map((s, n) => {
        const parts = drawn.filter((l) => l.shown);
        const said =
          parts.length === 1
            ? `${parts[0].received[n]} received, ${parts[0].replied[n]} replied`
            : parts.map((l) => `${l.name} ${l.values[n]}`).join(', ');
        return `${bucketLabel(s, range)}: ${said}`;
      }),
    [starts, range, drawn],
  );
  // The day being read takes the place of a date it would cover.
  const covered = (t: number) => at !== null && (Math.abs(t - at) * step * width.current) / W < 58;
  const ticks = count ? [0, Math.floor((count - 1) / 2), count - 1] : [];
  const mark = `pointer-events-none transition-opacity duration-150 ${picked ? '' : 'opacity-0'}`;
  const toLeft = i > (count - 1) / 2;
  const stroke = {
    fill: 'none',
    strokeWidth: compact ? 2 : 2.5,
    strokeLinejoin: 'round',
    strokeLinecap: 'round',
    vectorEffect: 'non-scaling-stroke',
  } as const;

  return (
    <div className="select-none" data-testid={testId}>
      <div className="relative">
        <div ref={box} className="relative w-full cursor-crosshair" style={{ height }}>
          <svg ref={drawing} viewBox={`0 0 ${W} ${height}`} preserveAspectRatio="none" className="w-full h-full overflow-visible" aria-hidden>
            <defs>
              {drawn.map((l) => (
                <linearGradient key={l.key} id={`${id}${l.key}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stopColor={l.color} stopOpacity="0.32" />
                  <stop offset="1" stopColor={l.color} stopOpacity="0" />
                </linearGradient>
              ))}
              <clipPath id={`${id}near`}>
                <rect ref={near} y={-8} width={2 * step} height={height + 16} />
              </clipPath>
            </defs>
            {[0.25, 0.5, 0.75].map((f) => (
              <line
                key={f}
                x1="0"
                x2={W}
                y1={TOP + f * (height - TOP - FOOT)}
                y2={TOP + f * (height - TOP - FOOT)}
                stroke="currentColor"
                className="text-white/[0.05]"
                strokeDasharray="2 4"
                vectorEffect="non-scaling-stroke"
              />
            ))}
            <g className={`transition-opacity duration-300 ${picked ? 'opacity-30' : ''}`}>
              {drawn.map((l) => (
                <g key={l.key} className={`transition-opacity duration-300 ${l.shown ? '' : 'opacity-0'}`}>
                  <path
                    d={l.area}
                    fill={`url(#${id}${l.key})`}
                    className={`live-graph-path chart-fill ${alone && l.shown ? '' : 'opacity-0'}`}
                  />
                  <path {...stroke} d={l.line} stroke={l.color} className="live-graph-path" />
                </g>
              ))}
            </g>
            <g clipPath={`url(#${id}near)`} className={mark}>
              {shown.map((l) => (
                <path key={l.key} {...stroke} d={l.line} stroke={l.color} className="live-graph-path" />
              ))}
            </g>
          </svg>
          {shown.map(
            (l) =>
              l.last && (
                <span
                  key={alone ? `${l.key}${pulse}` : l.key}
                  className={`pointer-events-none absolute rounded-full transition-[top,opacity] duration-300 ${
                    alone ? 'live-dot w-2.5 h-2.5 -ml-[5px] -mt-[5px]' : 'w-2 h-2 -ml-1 -mt-1'
                  } ${picked ? 'opacity-40' : ''}`}
                  style={{ left: `${(l.last.x / W) * 100}%`, top: l.last.y, background: l.color, color: l.color }}
                />
              ),
          )}
          <div ref={cross} className={`chart-cross absolute left-0 inset-y-0 w-px ${mark}`} />
          {shown.map((l) => (
            <span
              key={l.key}
              ref={(el) => void (el ? dots.current.set(l.key, el) : dots.current.delete(l.key))}
              className={`absolute left-0 top-0 ${mark}`}
            >
              <span
                className="block w-2 h-2 -ml-1 -mt-1 rounded-full"
                style={{ background: l.color, boxShadow: `0 0 0 5px color-mix(in srgb, ${l.color} 28%, transparent)` }}
              />
            </span>
          ))}
          <div ref={tip} className={`absolute left-0 z-10 ${compact ? '-top-8' : 'top-0'} ${mark}`}>
            <div
              className="chart-tip w-max rounded-xl px-3 py-2 text-[11.5px]"
              style={{ transform: toLeft ? 'translateX(calc(-100% - 14px))' : 'translateX(14px)' }}
            >
              <div className="font-semibold text-white">{label}</div>
              {rows.map((r) => (
                <div key={r.key} className="mt-1 flex items-center gap-1.5 text-zinc-400">
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${r.color ? '' : 'bg-zinc-500'}`}
                    style={r.color ? { background: r.color } : undefined}
                  />
                  {r.name}
                  <span className="ml-auto pl-4 font-semibold tabular-nums text-white">{(r.n ?? 0).toLocaleString()}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
        <div className={compact ? 'sr-only' : ''}>
          <ChartPicker box={box} name="Messages" points aloud onPick={pick} onMove={follow} texts={texts}>
            {ticks.map((t, n) => (
              <span key={n} className={`transition-opacity duration-150 ${covered(t) ? 'opacity-0' : ''}`}>
                {n === ticks.length - 1 ? (range === '24h' ? 'Now' : 'Today') : bucketLabel(starts[t], range)}
              </span>
            ))}
          </ChartPicker>
        </div>
        {!compact && (
          <span
            ref={day}
            className={`absolute left-0 -bottom-[5px] rounded-full bg-white text-zinc-950 px-3 py-0.5 text-[12px] font-medium whitespace-nowrap ${mark}`}
          >
            <RollingLabel labels={labels} at={i} />
          </span>
        )}
      </div>
    </div>
  );
}
