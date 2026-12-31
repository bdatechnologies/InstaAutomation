import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { growIn, Rolling } from '../reportMotion';
import { CardTrend, type PickedDay } from './CardTrend';
import { Bone } from './Skeleton';

/** One number at the top of Reports, with its days beside it. Pointing at a day shows that day's number instead. */
export function ReportCard({
  name,
  icon,
  value,
  say,
  onTheWay,
  under,
  color,
  days,
  counts,
  top,
  underDay,
  beside,
}: {
  name: string;
  icon: ReactNode;
  /** null: nothing to show yet. */
  value: number | null;
  say: (n: number) => string;
  /** While it counts up. */
  onTheWay?: (n: number, to: number) => string;
  /** The small line below. Empty while loading. */
  under: ReactNode;
  color?: string;
  days?: string[];
  counts?: (number | null)[];
  top?: number;
  /** The small line below while a day is read. */
  underDay?: (at: number) => string;
  /** Something else than a line of days. */
  beside?: ReactNode;
}) {
  const [picked, setPicked] = useState<PickedDay | null>(null);
  // New dates can be shorter: the day being read may be gone for a moment.
  const day = picked && days && picked.at < days.length ? picked : null;
  return (
    <div className="min-w-0 bg-white/[0.04] border border-white/[0.03] rounded-[22px] p-5 max-md:p-4">
      <div className="flex items-center justify-between gap-2 text-xs text-zinc-400">
        <span className="truncate">{day ? `${name} · ${day.label}` : name}</span>
        <span className="shrink-0">{icon}</span>
      </div>
      <div className="mt-2 flex items-end gap-3 lg:gap-4">
        <div className="relative shrink-0 text-2xl font-bold text-white tabular-nums whitespace-nowrap">
          {/* The total stays where it is underneath, so it doesn't count up again. */}
          <span className={day ? 'invisible' : ''}>
            {value === null ? (
              '—'
            ) : (
              <Rolling value={value} format={onTheWay ?? ((v, to) => say(v === to ? to : Math.round(v)))} />
            )}
          </span>
          {day && <span className="absolute left-0 top-0">{say(day.count)}</span>}
        </div>
        {beside}
        {color && value !== null && (
          <CardTrend
            days={days}
            counts={counts}
            show={days?.length}
            top={top}
            color={color}
            name={name}
            say={say}
            still={false}
            picked={day !== null}
            onPick={setPicked}
          />
        )}
      </div>
      <div className="mt-1 min-h-[17px] text-[11px] leading-[17px] text-zinc-500">
        {under ? (day && underDay ? underDay(day.at) : under) : <span className="bones block"><Bone className="h-2.5 w-28 my-1" /></span>}
      </div>
    </div>
  );
}

/** How many gave each star, one to five from left to right. */
export function StarBars({ counts }: { counts: Record<string, number> }) {
  const box = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => (box.current ? growIn(box.current, 'up') : undefined), []);
  const all = [1, 2, 3, 4, 5].map((star) => ({ star, n: counts[star] ?? 0 }));
  const most = Math.max(1, ...all.map((s) => s.n));
  const said = all.map(({ star, n }) => `${star} ${star === 1 ? 'star' : 'stars'}: ${n.toLocaleString()}`);
  return (
    <div className="ml-auto basis-[48%] min-w-0 flex justify-end" role="img" aria-label={said.join(', ')}>
      <div ref={box} className="flex items-end gap-1 h-[30px] w-full max-w-[104px]">
        {all.map(({ star, n }, i) => (
          <span key={star} data-tip={said[i]} className="flex-1 h-full flex items-end">
            <span
              className={`w-full rounded-[3px] ${n ? 'bg-amber-400' : 'bg-white/[0.1]'}`}
              style={{ height: n ? `${Math.max(12, (n / most) * 100)}%` : 3 }}
            />
          </span>
        ))}
      </div>
    </div>
  );
}
