import { useCallback, useId, useLayoutEffect, useMemo, useRef } from 'react';
import { bandPath, heightAlong, smoothPath, type Point } from '../curve';
import { useGlide } from '../glide';
import { growIn } from '../reportMotion';
import { ChartPicker } from './ChartPicker';

const W = 200;
const H = 30;
const WEEK = 7;
/** With fewer than this in the week before, one more or less would already be a big percentage. */
const ENOUGH = 10;

// Made once: toLocaleDateString would set it up again for each of 90 days.
const DAY = new Intl.DateTimeFormat([], { month: 'short', day: 'numeric' });
const dayLabel = (day: string) => DAY.format(new Date(`${day}T12:00:00`));

/**
 * The last seven whole days against the seven before, or null when there is nothing worth saying.
 * Today isn't over yet, so with it the week would always look like less.
 */
export function weekChange(counts: number[] | undefined): { text: string; up: boolean; title: string } | null {
  if (!counts || counts.length <= 2 * WEEK) return null;
  const sum = (part: number[]) => part.reduce((a, b) => a + b, 0);
  const before = sum(counts.slice(-1 - 2 * WEEK, -1 - WEEK));
  const lately = sum(counts.slice(-1 - WEEK, -1));
  const pct = Math.round((lately / before - 1) * 100);
  if (before < ENOUGH || lately === 0 || pct === 0) return null;
  const size = pct >= 1000 ? `${Math.round(lately / before)}×` : `${Math.abs(pct)}%`;
  return {
    text: `${pct > 0 ? '↑' : '↓'} ${size}`,
    up: pct > 0,
    title: `Last 7 days: ${lately.toLocaleString()}. The 7 days before: ${before.toLocaleString()}. Today isn’t counted yet.`,
  };
}

/** The mark that follows the mouse: a dashed line and a dot along the curve, with the stretch around them bright. */
function useMark(top: Point[] | undefined, reach: number) {
  const dot = useRef<HTMLSpanElement>(null);
  const line = useRef<SVGLineElement>(null);
  const bright = useRef<SVGRectElement>(null);
  const height = useMemo(() => (top ? heightAlong(top) : null), [top]);
  const put = useCallback(
    (x: number) => {
      if (!height || !dot.current) return;
      dot.current.style.left = `${(x / W) * 100}%`;
      dot.current.style.top = `${height(x)}px`;
      line.current?.setAttribute('transform', `translate(${x} 0)`);
      bright.current?.setAttribute('x', String(x - reach));
    },
    [height, reach],
  );
  return { dot, line, bright, goTo: useGlide(put) };
}

export interface PickedDay {
  label: string;
  count: number;
  /** Which of `counts` it is. */
  at: number;
}

/** The small line beside a card's number: how much there was each day. Nothing in all that time, no line. */
export function CardTrend({
  days,
  counts,
  show = 2 * WEEK,
  top: ceiling,
  color,
  name,
  say = (n) => n.toLocaleString(),
  still,
  picked,
  onPick,
}: {
  days: string[] | undefined;
  /** One number per day, today last. A day with nothing to measure is null: the line passes over it. */
  counts: (number | null)[] | undefined;
  /** How many of the last days to draw. */
  show?: number;
  /** What the top of the line stands for. Otherwise the highest day. */
  top?: number;
  color: string;
  name: string;
  /** A day's number in words. */
  say?: (n: number) => string;
  /** Back from a chat: it was already there. */
  still: boolean;
  picked: boolean;
  /** The day under the mouse or finger: the card shows its number. */
  onPick: (day: PickedDay | null) => void;
}) {
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const drawing = useRef<SVGSVGElement>(null);
  const drawn = useMemo(() => {
    if (!days || !counts) return null;
    const first = Math.max(0, counts.length - show);
    const known = counts.flatMap((n, at) => (n === null || at < first ? [] : [{ n, at }]));
    const most = ceiling ?? Math.max(...known.map((k) => k.n));
    if (known.length < 2 || most <= 0) return null;
    // From the first day with a number to the last one: the line always fills its place.
    const from = known[0].at;
    const length = known[known.length - 1].at - from + 1;
    const top = known.map(({ n, at }) => ({ x: ((at - from) / (length - 1)) * W, y: H - 1 - (n / most) * (H - 3) }));
    const labels = known.map((k) => dayLabel(days[k.at]));
    // Pointing at a day that was passed over reads the nearest one with a number.
    const nearest = Array.from({ length }, (_, i) =>
      known.reduce((best, k, n) => (Math.abs(k.at - from - i) < Math.abs(known[best].at - from - i) ? n : best), 0),
    );
    return {
      top,
      known,
      labels,
      nearest,
      reach: W / Math.min(13, length - 1),
      line: smoothPath(top),
      area: bandPath(top, top.map(({ x }) => ({ x, y: H }))),
      texts: nearest.map((n) => `${labels[n]}: ${say(known[n].n)}`),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `say` only words it
  }, [days, counts, show, ceiling]);
  const { dot, line, bright, goTo } = useMark(drawn?.top, drawn?.reach ?? 0);
  const pick = useCallback(
    (day: number | null) => {
      const n = day === null || !drawn ? undefined : drawn.nearest[day];
      goTo(n === undefined || !drawn ? null : drawn.top[n].x);
      onPick(n === undefined || !drawn ? null : { label: drawn.labels[n], count: drawn.known[n].n, at: drawn.known[n].at });
    },
    [drawn, goTo, onPick],
  );
  const here = drawn !== null;
  useLayoutEffect(() => {
    if (here && !still && drawing.current) return growIn(drawing.current, 'along');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [here]);
  const stroke = {
    fill: 'none',
    strokeWidth: 1.5,
    strokeLinejoin: 'round',
    vectorEffect: 'non-scaling-stroke',
  } as const;
  const mark = `transition-opacity duration-150 ${picked ? '' : 'opacity-0'}`;

  return (
    <>
      {/* No taller than the number beside it, on phones too: the card keeps its height. */}
      <div ref={box} className="relative h-[30px] max-md:-mt-2 ml-auto basis-[48%] shrink min-w-0">
        {drawn && (
          <>
            <svg ref={drawing} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="w-full h-full overflow-visible" aria-hidden>
              <defs>
                <linearGradient id={`${id}fill`} x1="0" x2="0" y1="0" y2="1">
                  <stop offset="0" stopColor={color} stopOpacity="0.32" />
                  <stop offset="1" stopColor={color} stopOpacity="0" />
                </linearGradient>
                <clipPath id={`${id}near`}>
                  <rect ref={bright} y={-4} width={2 * drawn.reach} height={H + 8} />
                </clipPath>
              </defs>
              <g className={`transition-opacity duration-300 ${picked ? 'opacity-45' : ''}`}>
                <path d={drawn.area} fill={`url(#${id}fill)`} className="live-graph-path" />
                <path {...stroke} d={drawn.line} stroke={color} className="live-graph-path" />
              </g>
              <g className={mark}>
                <line
                  ref={line}
                  y1={0}
                  y2={H}
                  stroke="currentColor"
                  strokeDasharray="2 2"
                  vectorEffect="non-scaling-stroke"
                  className="text-zinc-400"
                />
                <g clipPath={`url(#${id}near)`}>
                  <path {...stroke} d={drawn.line} stroke={color} />
                </g>
              </g>
            </svg>
            <span
              ref={dot}
              className={`pointer-events-none absolute w-2 h-2 -ml-1 -mt-1 rounded-full ring-2 ring-(--zoom-row) ${mark}`}
              style={{ background: color }}
            />
          </>
        )}
      </div>
      <div className="sr-only">
        <ChartPicker box={box} name={name} points aloud onPick={pick} texts={drawn?.texts ?? []}>
          {null}
        </ChartPicker>
      </div>
    </>
  );
}
