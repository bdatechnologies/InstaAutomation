import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowUpRight,
  Clock,
  MessageCircle,
  MessageSquare,
  MousePointerClick,
  Ticket as TicketIcon,
  UserCheck,
  Users,
  Workflow,
  type LucideIcon,
} from 'lucide-react';
import { FaceImg } from './FaceImg';
import { BoneRows } from './Skeleton';
import { api, TZ_OFFSET_MIN } from '../api';
import { useLiveReload } from '../live';
import { Rolling } from '../reportMotion';
import { isComingBack, preloadChat } from '../zoomTransition';
import { CardTrend, weekChange } from './CardTrend';
import { ChannelDot, channelId } from './ChannelDot';
import { avatarTint, type InboxFilter } from './LiveInbox';
import { plainPreview } from './FormattedText';
import { STATUS_LABEL, dueLabel, statusPill, type Ticket } from './tickets';

interface DashboardSummary {
  leads: number;
  messages: number;
  flow_sends: number;
  ctr_percent: number;
}

/** New ones on each of the last days, today last. */
interface Trend {
  days: string[];
  leads: number[];
  messages: number[];
  flow_sends: number[];
}

interface OverviewThread {
  subscriber_id: string;
  username: string | null;
  first_name: string | null;
  profile_pic_url?: string | null;
  channel?: string;
  /** A website chat that now goes on by email. */
  on_email?: boolean;
  needs_human?: boolean;
  last_message: string;
  last_message_at?: number | null;
}

/** The latest open chats and the counts above them. */
interface InboxOverview {
  threads: OverviewThread[];
  needs_reply: number;
  unassigned: number;
}

interface TicketOverview {
  tickets: Ticket[];
  open: number | null;
  overdue: number | null;
}

interface OverviewDashboardProps {
  projectId: number;
  /** null: still being counted. The rest of the page doesn't wait for it. */
  summary: DashboardSummary | null;
  summaryFailed: boolean;
  onOpenThread: (subscriberId: string, row: string) => void;
  onOpenList: (list: InboxFilter | 'tickets') => void;
}

function initialsOf(name: string | null | undefined): string {
  const words = (name || '').trim().split(/\s+/).filter(Boolean);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  return (words[0] || 'IG').slice(0, 2).toUpperCase();
}

function formatShortTime(ms: number | null | undefined): string {
  if (!ms) return '';
  const diff = Math.max(0, Date.now() - ms);
  if (diff < 60_000) return 'now';
  const mins = Math.floor(diff / 60_000);
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h`;
  return `${Math.floor(hrs / 24)}d`;
}

/** Remembered across opening a chat so coming back renders the rows at once for the zoom-back animation. */
let left: { projectId: number; inbox: InboxOverview | null; desk: TicketOverview | null } | null = null;

/** The lines as last loaded: opening the Dashboard again within a minute doesn't count them again. */
let lines: { projectId: number; trend: Trend; at: number } | null = null;
const LINES_KEEP_MS = 60_000;

const load = async <T,>(path: string): Promise<T> => {
  const res = await api(path);
  if (!res.ok) throw new Error(path);
  return res.json() as Promise<T>;
};
/** Tickets shown on the Dashboard. */
const LISTED = 5;
const loadTrend = () => load<Trend>(`/api/analytics/trend?tz_offset_min=${TZ_OFFSET_MIN}`);
const loadInbox = () => load<InboxOverview>('/api/inbox/overview');
const loadTickets = async (): Promise<TicketOverview> => {
  const [tickets, open] = await Promise.all([
    load<Ticket[]>(`/api/tickets?status=open&limit=${LISTED}`),
    load<{ all?: number; overdue?: number }>('/api/tickets/counts?status=open'),
  ]);
  return { tickets, open: open.all ?? null, overdue: open.overdue ?? null };
};

interface KpiCardProps {
  label: string;
  value: number | undefined;
  percent?: boolean;
  icon: LucideIcon;
  tint: string;
  /** The small line under the number, and what one day of it is called. */
  line?: { counts: number[] | undefined; color: string; name: string };
  days: string[] | undefined;
  instant: boolean;
  still: boolean;
}

/** One number at the top, with its last two weeks beside it. Pointing at the line shows that day's number instead. */
function KpiCard({ label, value, percent, icon: Icon, tint, line, days, instant, still }: KpiCardProps) {
  const [day, setDay] = useState<{ label: string; count: number } | null>(null);
  const change = weekChange(line?.counts);
  return (
    <div className="min-w-0 bg-white/[0.04] border border-white/[0.03] rounded-[22px] px-4 py-3.5 md:p-5 flex items-center md:items-start justify-between gap-3 lg:gap-4">
      <div className="min-w-0 flex-1">
        <div className="text-xs text-zinc-400 whitespace-nowrap">
          {day && line ? (
            `${line.name} · ${day.label}`
          ) : (
            <>
              {label}
              {change && (
                <span title={change.title} className={`ml-1.5 text-[11px] tabular-nums ${change.up ? 'text-emerald-400' : 'text-zinc-500'}`}>
                  {change.text}
                </span>
              )}
            </>
          )}
        </div>
        <div className="flex items-end gap-3 lg:gap-4 mt-1.5 md:mt-2.5">
          <div className="relative shrink-0 text-[22px] md:text-3xl font-semibold tracking-[-0.035em] tabular-nums leading-none text-white">
            {/* The total stays where it is underneath, so it doesn't count up again. */}
            <span className={day ? 'invisible' : ''}>
              {value === undefined ? (
                '—'
              ) : (
                <Rolling
                  value={value}
                  instant={instant}
                  format={(v, to) =>
                    percent ? `${v === to ? to : v.toFixed(Number.isInteger(to) ? 0 : 1)}%` : Math.round(v).toLocaleString()
                  }
                />
              )}
            </span>
            {day && <span className="absolute left-0 top-0">{day.count.toLocaleString()}</span>}
          </div>
          {line && <CardTrend {...line} days={days} still={still} picked={day !== null} onPick={setDay} />}
        </div>
      </div>
      <span className={`max-md:hidden w-10 h-10 rounded-[12px] flex items-center justify-center shrink-0 shadow-[0_2px_8px_rgba(0,0,0,0.3),inset_0_1px_0_rgba(255,255,255,0.12)] ${tint}`}>
        <Icon className="w-4 h-4" />
      </span>
    </div>
  );
}

export function OverviewDashboard({
  projectId,
  summary,
  summaryFailed,
  onOpenThread,
  onOpenList,
}: OverviewDashboardProps) {
  const [was] = useState(() => (isComingBack() && left?.projectId === projectId ? left : null));
  const [inbox, setInbox] = useState<InboxOverview | null>(was?.inbox ?? null);
  const [desk, setDesk] = useState<TicketOverview | null>(was?.desk ?? null);
  const [hadLines] = useState(() => (lines?.projectId === projectId ? lines.trend : null));
  const [trend, setTrend] = useState<Trend | null>(hadLines);
  const [inboxError, setInboxError] = useState(false);
  const [deskError, setDeskError] = useState(false);
  const remember = () => {
    left = { projectId, inbox, desk };
  };

  // Chats and tickets each show as soon as they are in: neither waits for the other.
  const asked = useRef(0);
  const refresh = useCallback(() => {
    const mine = ++asked.current;
    const part = <T,>(loading: Promise<T>, set: (value: T) => void, setFailed: (failed: boolean) => void) =>
      void loading
        .then((value) => {
          if (asked.current !== mine) return;
          set(value);
          setFailed(false);
        })
        .catch(() => {
          if (asked.current === mine) setFailed(true);
        });
    part(loadInbox(), setInbox, setInboxError);
    part(loadTickets(), setDesk, setDeskError);
  }, []);
  useLiveReload(refresh);

  // The small lines on the cards are asked for last, so nothing else on the page is slower for
  // them. If they can't be loaded the cards simply stay without.
  const trendAsked = useRef(0);
  const refreshTrend = useCallback(() => {
    const mine = ++trendAsked.current;
    void loadTrend()
      .then((got) => {
        if (trendAsked.current !== mine) return;
        lines = { projectId, trend: got, at: Date.now() };
        setTrend(got);
      })
      .catch(() => undefined);
  }, [projectId]);
  const restIsHere = summary !== null && (inbox !== null || inboxError) && (desk !== null || deskError);
  useEffect(() => {
    if (!restIsHere) return;
    const fresh = lines?.projectId === projectId && Date.now() - lines.at < LINES_KEEP_MS;
    if (fresh && lines) setTrend(lines.trend);
    const timer = fresh ? 0 : window.setTimeout(refreshTrend, 200);
    return () => {
      window.clearTimeout(timer);
      trendAsked.current += 1;
    };
  }, [projectId, restIsHere, refreshTrend]);
  useLiveReload(refreshTrend, { gap: LINES_KEEP_MS, on: restIsHere });

  const shownProject = useRef(projectId);
  useEffect(() => {
    if (shownProject.current !== projectId) {
      shownProject.current = projectId;
      setInbox(null);
      setDesk(null);
      setTrend(null);
    }
    setInboxError(false);
    setDeskError(false);
    refresh();
    return () => {
      asked.current += 1; // answers for a page or project that was left are dropped
    };
  }, [projectId, refresh]);

  // After a failure: again every few seconds until it works.
  const failed = inboxError || deskError;
  useEffect(() => {
    if (!failed) return;
    const timer = window.setInterval(() => !document.hidden && refresh(), 5000);
    return () => window.clearInterval(timer);
  }, [failed, refresh]);

  const now = Date.now();
  // A failed refresh keeps what is already shown.
  const error = (inboxError && !inbox) || (deskError && !desk) || (summaryFailed && !summary);
  const tickets = desk?.tickets ?? [];
  const totalOpenTickets = desk?.open ?? tickets.length;
  const overdueCount = desk?.overdue ?? tickets.filter((t) => dueLabel(t, now)?.overdue).length;
  const chats = (n: number | undefined) => (n === undefined ? '—' : `${n.toLocaleString()} ${n === 1 ? 'chat' : 'chats'}`);

  const recentThreads = inbox?.threads ?? [];
  const recentTickets = tickets.slice(0, LISTED);

  const kpis: Pick<KpiCardProps, 'label' | 'value' | 'percent' | 'icon' | 'tint' | 'line'>[] = [
    {
      label: 'Total contacts',
      value: summary?.leads,
      line: { counts: trend?.leads, color: 'var(--color-sky-400)', name: 'New contacts' },
      icon: Users,
      tint: 'bg-sky-500/15 text-sky-300',
    },
    {
      label: 'Messages',
      value: summary?.messages,
      line: { counts: trend?.messages, color: 'var(--color-emerald-400)', name: 'Messages' },
      icon: MessageSquare,
      tint: 'bg-emerald-500/15 text-emerald-300',
    },
    {
      label: 'Flow sends',
      value: summary?.flow_sends,
      line: { counts: trend?.flow_sends, color: 'var(--color-violet-400)', name: 'Flow sends' },
      icon: Workflow,
      tint: 'bg-violet-500/15 text-violet-300',
    },
    {
      label: 'Link CTR',
      value: summary?.ctr_percent,
      percent: true,
      icon: MousePointerClick,
      tint: 'bg-amber-500/15 text-amber-300',
    },
  ];

  return (
    <div className="arrive flex flex-col gap-4 md:gap-5">
      <div className="flex items-center justify-between gap-3">
        <h2 className="page-title text-white">Overview</h2>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/20 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">
          Some of this could not be loaded. Trying again every few seconds.
        </div>
      )}

      {/* Top KPI Row */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5 md:gap-3">
        {kpis.map((stat) => (
          <KpiCard key={stat.label} {...stat} days={trend?.days} instant={Boolean(was)} still={Boolean(hadLines)} />
        ))}
      </div>

      {/* #1: Needs Attention Now */}
      <div className="space-y-2.5">
        <div className="text-xs font-medium tracking-[-0.01em] text-zinc-400 px-0.5">
          Needs attention
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5 md:gap-3">
          <button
            type="button"
            onClick={() => onOpenList('needs_reply')}
            className="apple-press group text-left bg-white/[0.04] border border-white/[0.03] rounded-[22px] hover:bg-white/[0.06] px-4 py-3 md:p-4 flex items-center justify-between gap-3 transition-colors"
          >
            <div className="flex items-center gap-3 min-w-0">
              <span className="w-10 h-10 rounded-[12px] bg-amber-500/15 text-amber-300 flex items-center justify-center shrink-0 shadow-[0_2px_8px_rgba(0,0,0,0.3),inset_0_1px_0_rgba(255,255,255,0.12)]">
                <AlertCircle className="w-4 h-4" />
              </span>
              <div className="min-w-0">
                <div className="text-xs text-zinc-400">Needs reply</div>
                <div className="text-lg font-semibold tracking-[-0.02em] tabular-nums text-white">
                  {chats(inbox?.needs_reply)}
                </div>
              </div>
            </div>
            <ArrowUpRight className="w-4 h-4 text-zinc-600 group-hover:text-zinc-300 transition-colors shrink-0" />
          </button>

          <button
            type="button"
            onClick={() => onOpenList('unassigned')}
            className="apple-press group text-left bg-white/[0.04] border border-white/[0.03] rounded-[22px] hover:bg-white/[0.06] px-4 py-3 md:p-4 flex items-center justify-between gap-3 transition-colors"
          >
            <div className="flex items-center gap-3 min-w-0">
              <span className="w-10 h-10 rounded-[12px] bg-sky-500/15 text-sky-300 flex items-center justify-center shrink-0 shadow-[0_2px_8px_rgba(0,0,0,0.3),inset_0_1px_0_rgba(255,255,255,0.12)]">
                <UserCheck className="w-4 h-4" />
              </span>
              <div className="min-w-0">
                <div className="text-xs text-zinc-400">Unassigned open</div>
                <div className="text-lg font-semibold tracking-[-0.02em] tabular-nums text-white">
                  {chats(inbox?.unassigned)}
                </div>
              </div>
            </div>
            <ArrowUpRight className="w-4 h-4 text-zinc-600 group-hover:text-zinc-300 transition-colors shrink-0" />
          </button>

          <button
            type="button"
            onClick={() => onOpenList('tickets')}
            className="apple-press group text-left bg-white/[0.04] border border-white/[0.03] rounded-[22px] hover:bg-white/[0.06] px-4 py-3 md:p-4 flex items-center justify-between gap-3 transition-colors"
          >
            <div className="flex items-center gap-3 min-w-0">
              <span className="w-10 h-10 rounded-[12px] bg-violet-500/15 text-violet-300 flex items-center justify-center shrink-0 shadow-[0_2px_8px_rgba(0,0,0,0.3),inset_0_1px_0_rgba(255,255,255,0.12)]">
                <TicketIcon className="w-4 h-4" />
              </span>
              <div className="min-w-0">
                <div className="text-xs text-zinc-400">Open tickets</div>
                <div className="flex items-center gap-2">
                  <span className="text-lg font-semibold tracking-[-0.02em] tabular-nums text-white">
                    {desk ? totalOpenTickets.toLocaleString() : '—'}
                  </span>
                  {overdueCount > 0 && (
                    <span className="px-1.5 py-0.5 rounded-full bg-rose-500/15 text-[10px] font-medium text-rose-300">
                      {overdueCount.toLocaleString()} overdue
                    </span>
                  )}
                </div>
              </div>
            </div>
            <ArrowUpRight className="w-4 h-4 text-zinc-600 group-hover:text-zinc-300 transition-colors shrink-0" />
          </button>
        </div>
      </div>

      {/* #2: Recent Conversations & Open Tickets (2-Column Bento) */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* Recent Conversations */}
        <section className="bg-white/[0.04] border border-white/[0.03] rounded-[22px] overflow-hidden flex flex-col">
          <div className="px-5 pt-4 pb-2 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2.5 text-[15px] font-semibold tracking-[-0.015em] text-white">
              <span className="w-7 h-7 rounded-[9px] bg-emerald-500/15 text-emerald-300 flex items-center justify-center shadow-[0_2px_8px_rgba(0,0,0,0.3),inset_0_1px_0_rgba(255,255,255,0.12)]">
                <MessageCircle className="w-3.5 h-3.5" />
              </span>
              <span>Recent conversations</span>
            </div>
            <button
              type="button"
              onClick={() => onOpenList('open')}
              className="apple-press text-xs font-medium text-zinc-300 hover:text-white px-3 py-1 rounded-full bg-white/[0.06] hover:bg-white/[0.11] transition-colors"
            >
              View all
            </button>
          </div>
          {!inbox && !inboxError ? (
            <BoneRows count={4} boxed={false} label="Loading conversations" />
          ) : !inbox ? (
            <div className="p-8 text-center text-xs text-rose-300">Could not load conversations.</div>
          ) : recentThreads.length === 0 ? (
            <div className="p-8 text-center text-xs text-zinc-500">No open conversations right now.</div>
          ) : (
            <div className="divide-y divide-white/[0.05] inset-lines [--line:68px] [--line-end:20px]">
              {recentThreads.map((t) => {
                const name = t.username ? `@${t.username}` : t.first_name || t.subscriber_id;
                return (
                  <button
                    key={t.subscriber_id}
                    type="button"
                    data-zoom-id={`c:${t.subscriber_id}`}
                    onPointerDown={() => preloadChat(t.subscriber_id)}
                    onClick={() => {
                      remember();
                      onOpenThread(t.subscriber_id, `c:${t.subscriber_id}`);
                    }}
                    className="w-full text-left px-5 py-3 hover:bg-white/[0.04] flex items-center gap-3 transition-colors"
                  >
                    <div
                      data-vt="face"
                      className={`relative w-9 h-9 rounded-full border flex items-center justify-center text-[12px] font-semibold shrink-0 ${avatarTint(t.subscriber_id)}`}
                    >
                      {initialsOf(t.username || t.first_name)}
                      <FaceImg url={t.profile_pic_url} />
                      <ChannelDot channel={t.on_email && channelId(t.channel) === 'web' ? 'email' : channelId(t.channel)} />
                    </div>
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span data-vt="name" className="text-[13.5px] font-semibold text-white truncate">{name}</span>
                          {t.needs_human && (
                            <span className="px-1.5 py-px rounded-full bg-amber-500/15 text-[10px] font-medium text-amber-300 shrink-0">
                              Needs reply
                            </span>
                          )}
                        </div>
                        <span className="text-[10.5px] text-zinc-500 tabular-nums shrink-0">
                          {formatShortTime(t.last_message_at)}
                        </span>
                      </div>
                      <div className="text-[12.5px] text-zinc-400 truncate mt-0.5">
                        {plainPreview(t.last_message) || 'No messages yet'}
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>

        {/* Open tickets */}
        <section className="bg-white/[0.04] border border-white/[0.03] rounded-[22px] overflow-hidden flex flex-col">
          <div className="px-5 pt-4 pb-2 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2.5 text-[15px] font-semibold tracking-[-0.015em] text-white">
              <span className="w-7 h-7 rounded-[9px] bg-violet-500/15 text-violet-300 flex items-center justify-center shadow-[0_2px_8px_rgba(0,0,0,0.3),inset_0_1px_0_rgba(255,255,255,0.12)]">
                <TicketIcon className="w-3.5 h-3.5" />
              </span>
              <span>Open tickets</span>
            </div>
            <button
              type="button"
              onClick={() => onOpenList('tickets')}
              className="apple-press text-xs font-medium text-zinc-300 hover:text-white px-3 py-1 rounded-full bg-white/[0.06] hover:bg-white/[0.11] transition-colors"
            >
              View all
            </button>
          </div>
          {!desk && !deskError ? (
            <BoneRows count={4} lead="none" boxed={false} label="Loading tickets" />
          ) : !desk ? (
            <div className="p-8 text-center text-xs text-rose-300">Could not load tickets.</div>
          ) : recentTickets.length === 0 ? (
            <div className="p-8 text-center text-xs text-zinc-500">No open tickets right now.</div>
          ) : (
            <div className="divide-y divide-white/[0.05] inset-lines [--line:20px] [--line-end:20px]">
              {recentTickets.map((tk) => {
                const due = dueLabel(tk, now);
                return (
                  <button
                    key={tk.id}
                    type="button"
                    data-zoom-id={tk.subscriber_id ? `t:${tk.id}` : undefined}
                    onPointerDown={() => tk.subscriber_id && preloadChat(tk.subscriber_id)}
                    onClick={() => {
                      remember();
                      if (tk.subscriber_id) onOpenThread(tk.subscriber_id, `t:${tk.id}`);
                      else onOpenList('tickets');
                    }}
                    className="w-full text-left px-5 py-3 hover:bg-white/[0.04] flex items-center justify-between gap-3 transition-colors"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="text-[13.5px] font-semibold text-white shrink-0">#{tk.number}</span>
                        <span className={`px-2 py-px rounded-full text-[10px] font-medium shrink-0 ${statusPill(tk.status)}`}>
                          {STATUS_LABEL[tk.status]}
                        </span>
                        {tk.assignee && (
                          <span className="text-[10.5px] text-zinc-400 truncate">@{tk.assignee}</span>
                        )}
                      </div>
                      <div className="text-[12.5px] text-zinc-400 truncate mt-0.5">{tk.subject}</div>
                    </div>
                    {due && (
                      <span
                        className={`inline-flex items-center gap-1 text-[10.5px] shrink-0 tabular-nums ${
                          due.overdue ? 'text-rose-300 font-medium' : 'text-zinc-500'
                        }`}
                      >
                        <Clock className="w-3 h-3" />
                        {due.text.replace(/^Reply due in /, '')}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
