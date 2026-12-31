import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { bandPath, smoothPath, type Point } from '../curve';
import { growIn } from '../reportMotion';
import { ChartPicker } from './ChartPicker';

export interface VolumeDay {
  date: string;
  label: string;
  inbound: number;
  bot: number;
  human: number;
}

const W = 600;
const H = 144;
const TOP = 6;
/** From the bottom up. */
const LAYERS = [
  { key: 'inbound', color: 'var(--color-sky-400)' },
  { key: 'bot', color: 'var(--color-emerald-400)' },
  { key: 'human', color: 'var(--color-violet-400)' },
] as const;

/** Messages per day as smooth layers on top of each other, so the upper edge is all of them. */
export function VolumeChart({ days }: { days: VolumeDay[] }) {
  const box = useRef<HTMLDivElement>(null);
  const drawing = useRef<SVGSVGElement>(null);
  const [at, setAt] = useState<number | null>(null);
  const layers = useMemo(() => {
    const most = Math.max(1, ...days.map((d) => d.inbound + d.bot + d.human));
    const sums = days.map(() => 0);
    const edge = (): Point[] =>
      sums.map((n, i) => ({ x: (i / Math.max(1, days.length - 1)) * W, y: H - 1 - (n / most) * (H - 1 - TOP) }));
    let under = edge();
    return LAYERS.map(({ key, color }) => {
      let any = false;
      days.forEach((d, i) => {
        sums[i] += d[key];
        any ||= d[key] > 0;
      });
      const top = edge();
      const layer = { key, color, any, top, line: smoothPath(top), area: bandPath(top, under) };
      under = top;
      return layer;
    });
  }, [days]);
  // Other dates are another drawing; the same ones with new numbers glide there by themselves.
  const period = `${days.length} ${days[0]?.date ?? ''}`;
  useLayoutEffect(() => {
    if (days.length && drawing.current) return growIn(drawing.current, 'up');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [period]);
  // The lowest last: a layer with next to nothing in it lies on the one below, and must not hide its line.
  const seen = layers.filter((l) => l.any).reverse();
  const x = at === null ? 0 : (at / Math.max(1, days.length - 1)) * 100;

  return (
    <>
      <div ref={box} className="relative h-36">
        <svg ref={drawing} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="w-full h-full overflow-visible" aria-hidden>
          <path d={`M0,${H - 0.5} H${W}`} stroke="currentColor" className="text-white/[0.08]" vectorEffect="non-scaling-stroke" />
          {seen.map((l) => (
            <g key={l.key}>
              <path d={l.area} fill={l.color} fillOpacity="0.3" className="live-graph-path" />
              <path
                d={l.line}
                fill="none"
                stroke={l.color}
                strokeWidth="2"
                strokeLinejoin="round"
                vectorEffect="non-scaling-stroke"
                className="live-graph-path"
              />
            </g>
          ))}
        </svg>
        {at !== null && days[at] && (
          <>
            <span className="pointer-events-none absolute inset-y-0 w-px -ml-[0.5px] bg-white/25" style={{ left: `${x}%` }} />
            {seen.map((l) => (
              <span
                key={l.key}
                className="pointer-events-none absolute w-2.5 h-2.5 -ml-[5px] -mt-[5px] rounded-full ring-2 ring-(--zoom-row)"
                style={{ left: `${x}%`, top: l.top[at].y, background: l.color }}
              />
            ))}
          </>
        )}
      </div>
      <ChartPicker
        box={box}
        name="Message volume"
        points
        onPick={setAt}
        texts={days.map((d) => `${d.label} · ${d.inbound} visitor · ${d.bot} bot · ${d.human} team`)}
      >
        <span>{days[0]?.label ?? ''}</span>
        <span>{days[days.length - 1]?.label ?? ''}</span>
      </ChartPicker>
    </>
  );
}
