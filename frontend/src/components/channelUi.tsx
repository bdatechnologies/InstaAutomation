import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { api } from '../api';
import { INBOX_MESSAGE_EVENT } from '../inboxNotify';
import { CHANNEL_COLORS } from './ChannelDot';
import { ChannelLines } from './ChannelLines';

/** Building blocks of Settings → Channels: iOS-style tiles, pills, a segmented switch and live graphs. */

export type StatRange = '24h' | '7d' | '30d';
export type ChannelKey = 'instagram' | 'whatsapp' | 'telegram' | 'web' | 'email';

export interface ChannelSeries {
  received: number[];
  replied: number[];
  total_received: number;
  total_replied: number;
  /** Chats with a customer message in the range, and how many of them got a reply after it. */
  chats: number;
  chats_answered: number;
}

export interface ChannelStats {
  range: StatRange;
  step_ms: number;
  starts: number[];
  now_ms: number;
  channels: Record<ChannelKey, ChannelSeries>;
}

export const CHANNEL_NAMES: Record<ChannelKey, string> = {
  instagram: 'Instagram',
  whatsapp: 'WhatsApp',
  telegram: 'Telegram',
  web: 'Website',
  email: 'Email',
};

/** Card shell shared by every channel tile. */
export const tile =
  'rounded-[22px] border border-white/[0.06] bg-[#141416] p-5 max-md:p-4 shadow-[0_1px_0_rgba(255,255,255,0.03)_inset]';

/** Words and their button: side by side, and on phones the button below, as wide as the card. */
export const tileRow =
  'flex items-center justify-between gap-4 max-md:flex-col max-md:items-stretch max-md:gap-3 max-md:[&>button]:min-h-[42px] max-md:[&>a]:min-h-[42px]';

export const pillBtn =
  'apple-press inline-flex items-center justify-center gap-1.5 min-h-[34px] text-[13px] font-semibold px-4 py-1.5 rounded-full bg-white/[0.08] text-zinc-100 hover:bg-white/[0.12] disabled:opacity-50 disabled:cursor-not-allowed';

export const pillBtnBlue =
  'apple-press inline-flex items-center justify-center gap-1.5 min-h-[34px] text-[13px] font-semibold px-4 py-1.5 rounded-full bg-[#0a84ff] text-white hover:bg-[#2b95ff] disabled:opacity-50 disabled:cursor-not-allowed';

export type PillTone = 'on' | 'off' | 'loading' | 'warn' | 'error' | 'working';

/** Small capsule with a dot, like iOS status labels. */
export function StatusPill({ tone, children }: { tone: PillTone; children: ReactNode }) {
  const styles: Record<PillTone, [string, string]> = {
    on: ['bg-emerald-500/15 text-emerald-300', 'bg-emerald-400'],
    off: ['bg-white/[0.06] text-zinc-400', 'bg-zinc-500'],
    loading: ['bg-white/[0.06] text-zinc-400', 'bg-zinc-500 animate-pulse'],
    warn: ['bg-amber-500/15 text-amber-300', 'bg-amber-400'],
    error: ['bg-rose-500/15 text-rose-300', 'bg-rose-400'],
    working: ['bg-sky-500/15 text-sky-300', 'bg-sky-400 animate-pulse'],
  };
  const [box, dot] = styles[tone];
  return (
    <span className={`inline-flex items-center gap-1.5 h-6 px-2.5 rounded-full whitespace-nowrap text-[11px] font-semibold ${box}`}>
      <span className={`w-1.5 h-1.5 rounded-full ${dot}`} />
      {children}
    </span>
  );
}

/** Icon, title and subtitle on the left; a status pill (or anything) on the right. */
export function TileHeader({
  icon,
  title,
  subtitle,
  right,
}: {
  icon: ReactNode;
  title: string;
  subtitle: ReactNode;
  right?: ReactNode;
}) {
  return (
    // On phones the pill stands under the title and the words get the whole width.
    <div className="grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-3.5">
      <span className="md:row-span-2 shrink-0 [&>svg]:w-11 [&>svg]:h-11 [&>svg]:rounded-[12px]">{icon}</span>
      <div className="min-w-0 flex items-center justify-between gap-3 max-md:flex-col max-md:items-start max-md:gap-1">
        <h3 className="max-w-full text-[16px] font-semibold tracking-[-0.015em] text-white truncate">{title}</h3>
        {right && <div className="shrink-0 flex">{right}</div>}
      </div>
      <div className="max-md:col-span-2 min-w-0 [overflow-wrap:anywhere] text-[12.5px] text-zinc-400 mt-0.5 max-md:mt-3 leading-relaxed">{subtitle}</div>
    </div>
  );
}

/** iOS segmented control with a sliding thumb. */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
  label: string;
}) {
  const idx = Math.max(0, options.findIndex((o) => o.value === value));
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className="relative inline-grid max-md:grid max-md:w-full p-0.5 rounded-[10px] bg-white/[0.07]"
      style={{ gridTemplateColumns: `repeat(${options.length}, minmax(0, 1fr))` }}
    >
      <span
        aria-hidden="true"
        className="absolute top-0.5 bottom-0.5 left-0.5 rounded-[8px] bg-white/[0.16] shadow-[0_1px_3px_rgba(0,0,0,0.35)] transition-transform duration-200 ease-(--glide)"
        style={{ width: `calc((100% - 4px) / ${options.length})`, transform: `translateX(${idx * 100}%)` }}
      />
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={o.value === value}
          onClick={() => onChange(o.value)}
          className={`relative z-10 px-3.5 h-7 max-md:h-8 text-[12px] font-semibold transition-colors duration-200 ${
            o.value === value ? 'text-white' : 'text-zinc-400 hover:text-zinc-200'
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Loads the per-channel counts and reloads them the moment any inbox message arrives. */
export function useChannelStats(projectId: number, range: StatRange) {
  const [stats, setStats] = useState<ChannelStats | null>(null);
  const [pulse, setPulse] = useState(0);
  const timer = useRef<number | null>(null);

  const load = useCallback(async () => {
    const tz = -new Date().getTimezoneOffset();
    const r = await api(`/api/projects/${projectId}/channel-stats?range=${range}&tz_offset_min=${tz}`).catch(
      () => null,
    );
    if (r?.ok) setStats((await r.json()) as ChannelStats);
  }, [projectId, range]);

  useEffect(() => {
    setStats(null);
    void load();
    const onMessage = () => {
      setPulse((n) => n + 1);
      if (timer.current) window.clearTimeout(timer.current);
      // The message row is saved just before the event: a short wait catches it.
      timer.current = window.setTimeout(() => void load(), 600);
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') void load();
    };
    window.addEventListener(INBOX_MESSAGE_EVENT, onMessage);
    document.addEventListener('visibilitychange', onVisible);
    // A slow safety net, and it moves the hourly window along.
    const every = window.setInterval(() => void load(), 60_000);
    return () => {
      window.removeEventListener(INBOX_MESSAGE_EVENT, onMessage);
      document.removeEventListener('visibilitychange', onVisible);
      window.clearInterval(every);
      if (timer.current) window.clearTimeout(timer.current);
    };
  }, [load]);

  return { stats, pulse };
}

export function bucketLabel(startMs: number, range: StatRange): string {
  const d = new Date(startMs);
  if (range === '24h') return d.toLocaleTimeString([], { hour: 'numeric' });
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

/** Exactly where the graph starts: "since 5 PM yesterday", "since Tue, Dec 16". */
export function sinceLabel(stats: ChannelStats): string {
  const start = new Date(stats.starts[0]);
  if (stats.range === '24h') {
    const sameDay = start.toDateString() === new Date(stats.now_ms).toDateString();
    return `since ${start.toLocaleTimeString([], { hour: 'numeric' })} ${sameDay ? 'today' : 'yesterday'}`;
  }
  return `since ${start.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })}`;
}

/** A channel as the graph draws it. */
export const channelLine = (key: ChannelKey, { channels }: ChannelStats) => ({
  key,
  name: CHANNEL_NAMES[key],
  color: CHANNEL_COLORS[key],
  received: channels[key].received,
  replied: channels[key].replied,
});

/** A connected channel's own live graph with its counts, shown inside its tile. */
export function ChannelActivity({
  channel,
  stats,
  pulse,
}: {
  channel: ChannelKey;
  stats: ChannelStats | null;
  pulse: number;
}) {
  const lines = useMemo(() => (stats ? [channelLine(channel, stats)] : []), [channel, stats]);
  if (!stats) return <div className="h-[92px] rounded-2xl bg-white/[0.03] animate-pulse" />;
  const s = stats.channels[channel];
  return (
    <div className="rounded-2xl bg-white/[0.025] border border-white/[0.04] px-3.5 pt-3 pb-2.5">
      <div className="flex items-end justify-between gap-3 mb-2">
        <div className="flex items-baseline gap-4">
          <div>
            <div className="text-[20px] font-semibold tracking-[-0.02em] text-white tabular-nums leading-none">
              {s.total_received.toLocaleString()}
            </div>
            <div className="text-[10.5px] text-zinc-500 mt-1">received</div>
          </div>
          <div>
            <div className="text-[20px] font-semibold tracking-[-0.02em] text-white tabular-nums leading-none">
              {s.total_replied.toLocaleString()}
            </div>
            <div className="text-[10.5px] text-zinc-500 mt-1">replied</div>
          </div>
          {s.chats > 0 && (
            <div>
              <div className="text-[20px] font-semibold tracking-[-0.02em] text-white tabular-nums leading-none">
                {s.chats_answered}
                <span className="text-zinc-500 text-[14px] font-medium">/{s.chats}</span>
              </div>
              <div className="text-[10.5px] text-zinc-500 mt-1 whitespace-nowrap"><span className="max-md:hidden">chats </span>answered</div>
            </div>
          )}
        </div>
        <span className="flex items-center gap-1.5 text-[10.5px] text-zinc-500">
          <span className="relative flex w-1.5 h-1.5">
            <span className="absolute inset-0 rounded-full animate-ping opacity-60" style={{ background: CHANNEL_COLORS[channel] }} />
            <span className="relative w-1.5 h-1.5 rounded-full" style={{ background: CHANNEL_COLORS[channel] }} />
          </span>
          Live<span className="max-md:hidden"> · {sinceLabel(stats)}</span>
        </span>
      </div>
      <ChannelLines
        lines={lines}
        starts={stats.starts}
        range={stats.range}
        height={56}
        compact
        pulse={pulse}
        testId={`channel-graph-${channel}`}
      />
    </div>
  );
}
