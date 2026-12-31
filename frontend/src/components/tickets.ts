export type TicketStatus = 'open' | 'pending' | 'resolved' | 'closed';

export interface Ticket {
  id: number;
  number: string;
  subscriber_id: string;
  subject: string;
  category: string;
  status: TicketStatus;
  assignee: string | null;
  /** The team it's given to (follows the chat's team while open). */
  team_id: number | null;
  source: 'customer' | 'agent';
  channel: string;
  contact_email: string | null;
  contact_phone: string | null;
  video_url: string | null;
  due_at_ms: number;
  first_response_at_ms: number | null;
  resolved_at_ms: number | null;
  closed_at_ms: number | null;
  reopened_count: number;
  rating: number | null;
  rating_comment: string | null;
  created_at_ms: number;
  updated_at_ms: number;
  /** Custom field values by field id. */
  fields?: Record<string, string | number | boolean>;
  contact?: { name: string | null; username: string | null; photo?: string | null };
}

export interface TicketEvent {
  /** created, status, assigned, team, category, note, reopened, rated */
  kind: string;
  /** customer, bot, system or agent:<username> */
  actor: string;
  data: Record<string, unknown>;
  created_at_ms: number;
}

export const customerName = (t: Ticket): string =>
  t.contact?.name || (t.contact?.username ? `@${t.contact.username}` : '') || t.contact_email || 'Customer';

const DAY_TIME = new Intl.DateTimeFormat([], { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
const YEAR_TIME = new Intl.DateTimeFormat([], { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });

/** Writing out a date is slow, and a list asks for the same ones each time it is drawn. */
const remember = (format: Intl.DateTimeFormat) => {
  const known = new Map<number, string>();
  return (ms: number): string => {
    let text = known.get(ms);
    if (text === undefined) {
      if (known.size > 5000) known.clear();
      text = format.format(ms);
      known.set(ms, text);
    }
    return text;
  };
};
const dayTime = remember(DAY_TIME);
/** "31 Dec 2026, 2:15 PM" */
export const fullTime = remember(YEAR_TIME);

let year = { from: 0, to: 0 }; // the year it is now

/** "5m ago" today, "28 Oct, 2:15 PM" before that, with the year when it was another one. */
export function shortTime(ms: number, now: number): string {
  if (now - ms < 86_400_000) return ago(ms, now);
  if (now < year.from || now >= year.to) {
    const y = new Date(now).getFullYear();
    year = { from: new Date(y, 0, 1).getTime(), to: new Date(y + 1, 0, 1).getTime() };
  }
  return (ms >= year.from ? dayTime : fullTime)(ms);
}

export const CATEGORIES = ['refund', 'delivery', 'payment', 'product issue', 'account', 'other'];

export const STATUS_LABEL: Record<TicketStatus, string> = {
  open: 'Open',
  pending: 'Waiting on customer',
  resolved: 'Resolved',
  closed: 'Closed',
};

export function statusPill(status: TicketStatus): string {
  switch (status) {
    case 'open':
      return 'bg-sky-950 border border-sky-900 text-sky-300';
    case 'pending':
      return 'bg-amber-950 border border-amber-900 text-amber-300';
    case 'resolved':
      return 'bg-emerald-950 border border-emerald-900 text-emerald-300';
    default:
      return 'bg-zinc-800 border border-zinc-700 text-zinc-400';
  }
}

function span(ms: number): string {
  const mins = Math.max(1, Math.round(ms / 60000));
  if (mins < 60) return `${mins}m`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  const days = Math.floor(h / 24);
  if (days) return days === 1 ? '1 day' : `${days} days`;
  return m ? `${h}h ${m}m` : `${h}h`;
}

/** "Reply due in 5h 20m", "Overdue by 2h", "Overdue by 3 days", or "Replied" for the 24-hour promise. */
export function dueLabel(t: Ticket, now: number): { text: string; overdue: boolean } | null {
  if (t.status !== 'open' && t.status !== 'pending') return null;
  if (t.first_response_at_ms) return { text: 'Team replied', overdue: false };
  const left = t.due_at_ms - now;
  return left > 0
    ? { text: `Reply due in ${span(left)}`, overdue: false }
    : { text: `Overdue by ${span(-left)}`, overdue: true };
}

// --- Phase C ---------------------------------------------------------------------------

export interface TicketBrief {
  id: number;
  number: string;
  subject: string;
  status: TicketStatus;
  category: string;
  subscriber_id: string;
  created_at_ms: number;
  score?: number;
}

export interface TicketInsights {
  summary: string | null;
  analyzed: boolean;
  latest_message: { text: string; created_at_ms: number } | null;
  category_by_bot: boolean;
  similar: TicketBrief[];
  /** Other chats linked to this ticket. */
  linked_chats?: { subscriber_id: string; name: string; linked_at_ms: number }[];
}

export interface TrendingGroup {
  count: number;
  subject: string;
  tickets: TicketBrief[];
}

export interface PeriodStats {
  opened: number;
  resolved: number;
  avg_first_reply_ms: number | null;
  on_time_rate: number | null;
  avg_resolve_ms: number | null;
  avg_rating: number | null;
  ratings: number;
}

export interface TicketReport extends PeriodStats {
  days: number;
  previous: PeriodStats;
  by_category: Record<string, number>;
  by_channel: Record<string, number>;
  open_now: number;
  overdue_now: number;
}

/** "2h 15m", "3d 4h", "12m" for report durations. */
export function duration(ms: number | null): string {
  if (ms == null) return '—';
  const mins = Math.max(1, Math.round(ms / 60000));
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return mins % 60 ? `${hours}h ${mins % 60}m` : `${hours}h`;
  const days = Math.floor(hours / 24);
  return hours % 24 ? `${days}d ${hours % 24}h` : `${days}d`;
}

export function ago(ms: number, now: number): string {
  const mins = Math.max(0, Math.round((now - ms) / 60000));
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  return hours < 24 ? `${hours}h ago` : `${Math.round(hours / 24)}d ago`;
}
