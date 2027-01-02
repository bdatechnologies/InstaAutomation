import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  CheckCircle2,
  CircleDot,
  Loader2,
  Mail,
  MessageSquare,
  Phone,
  PlayCircle,
  RotateCcw,
  StickyNote,
  X,
} from 'lucide-react';
import { api, jsonBody, tryApi } from '../api';
import { TICKET_EVENT } from '../inboxNotify';
import { smallPhoto } from '../smallPhoto';
import { preloadChat } from '../zoomTransition';
import { ChannelLogo, channelId, channelName } from './ChannelDot';
import { FieldInput, useCustomFields, type FieldValue } from './CustomFields';
import { DarkSelect } from './DarkSelect';
import type { InboxTeam } from './InboxTeams';
import { avatarTint } from './LiveInbox';
import { MobileBottomSheet } from './MobileBottomSheet';
import OverlayScrollbar from './OverlayScrollbar';
import { Bone, Bones } from './Skeleton';
import { TeamIcon } from './teamIcons';
import { useAnimatedOpen } from './useAnimatedOpen';
import {
  CATEGORIES,
  STATUS_LABEL,
  customerName,
  dueLabel,
  fullTime,
  shortTime,
  statusPill,
  type Ticket,
  type TicketEvent,
  type TicketInsights,
} from './tickets';

export interface Teammate {
  username: string;
  display_name: string;
  avatar_url?: string | null;
}

/** A round photo, or the initials while there is none. `id` picks the colour behind them. */
export function Face({ id, name, photo, className }: { id: string; name: string; photo?: string | null; className: string }) {
  const words = name.replace(/^@/, '').split(/[\s._-]+/).filter(Boolean);
  return (
    <span aria-hidden className={`relative shrink-0 rounded-full border flex items-center justify-center font-semibold ${avatarTint(id)} ${className}`}>
      {((words[0]?.[0] ?? '?') + (words[1]?.[0] ?? '')).toUpperCase()}
      {photo && <Photo key={photo} url={photo} />}
    </span>
  );
}

function Photo({ url }: { url: string }) {
  const [broken, setBroken] = useState(false);
  if (broken) return null;
  return (
    <img
      src={smallPhoto(url)}
      alt=""
      loading="lazy"
      referrerPolicy="no-referrer"
      onError={() => setBroken(true)}
      className="absolute inset-0 w-full h-full rounded-full object-cover"
    />
  );
}

type Detail = Ticket & {
  events: TicketEvent[];
  /** The customer's latest message, also from before the ticket. */
  last_message: { text: string; created_at_ms: number } | null;
};

/** Notes that were typed but not saved yet, by ticket. */
const drafts = new Map<number, string>();
const FIRST_EVENTS = 8;

const button =
  'apple-press inline-flex items-center justify-center gap-1.5 text-[12.5px] font-medium px-3 h-9 rounded-xl border transition-colors disabled:opacity-40';
const plain = `${button} bg-white/[0.05] border-white/[0.08] text-zinc-200 hover:bg-white/[0.09]`;

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="px-4 py-3.5 border-t border-white/[0.06]">
      <h4 className="mb-2 text-[11.5px] font-semibold text-zinc-500">{title}</h4>
      {children}
    </section>
  );
}

function When({ label, at, late, text }: { label: string; at?: number | null; late?: boolean; text?: string }) {
  if (!at && !text) return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-[3px] text-[12.5px]">
      <dt className="text-zinc-500">{label}</dt>
      <dd className={`text-right ${late ? 'text-rose-300' : 'text-zinc-200'}`}>
        {at ? fullTime(at) : text}
      </dd>
    </div>
  );
}

/** Everything about one ticket, beside the list (phones: a sheet from below). */
export function TicketPanel({
  ticketId,
  seed,
  team,
  teams,
  phone,
  now,
  still,
  onClose,
  onOpenChat,
  onPick,
  onChanged,
}: {
  /** Null: closed. */
  ticketId: number | null;
  /** What the list knows already, shown while the rest loads. */
  seed: Ticket | null;
  team: Teammate[];
  teams: InboxTeam[];
  phone: boolean;
  now: number;
  /** It was open before (back from the chat): it doesn't slide in again. */
  still: boolean;
  onClose: () => void;
  onOpenChat: (t: Ticket) => void;
  onPick: (id: number) => void;
  onChanged: () => void;
}) {
  const { mounted, closing } = useAnimatedOpen(ticketId !== null, 200);
  // What it showed stays while it slides away.
  const last = useRef<{ id: number; seed: Ticket | null } | null>(null);
  if (ticketId !== null) last.current = { id: ticketId, seed: seed ?? (last.current?.id === ticketId ? last.current.seed : null) };
  const shown = last.current;
  const box = useRef<HTMLElement>(null);

  useEffect(() => {
    if (ticketId === null || phone) return;
    if (!still) box.current?.focus({ preventScroll: true });
    const onKey = (e: KeyboardEvent) => {
      // An open menu in the panel closes first.
      if (e.key === 'Escape' && !box.current?.querySelector('[aria-expanded="true"]')) onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [ticketId, phone, still, onClose]);

  const body = shown && (
    <PanelBody
      key={shown.id}
      id={shown.id}
      seed={shown.seed}
      team={team}
      teams={teams}
      now={now}
      phone={phone}
      onClose={onClose}
      onOpenChat={onOpenChat}
      onPick={onPick}
      onChanged={onChanged}
    />
  );
  if (phone) {
    return (
      <MobileBottomSheet open={ticketId !== null} onClose={onClose} label="Ticket details">
        {body}
      </MobileBottomSheet>
    );
  }
  if (!mounted) return null;
  return (
    <aside
      ref={box}
      tabIndex={-1}
      aria-label="Ticket details"
      data-closing={closing}
      data-still={still}
      className="ticket-panel absolute inset-y-0 right-0 z-30 w-[400px] max-w-full flex flex-col min-h-0 bg-[#1c1c1f] border border-[#262629] rounded-xl overflow-hidden focus:outline-none"
    >
      {body}
    </aside>
  );
}

function PanelBody({
  id,
  seed,
  team,
  teams,
  now,
  phone,
  onClose,
  onOpenChat,
  onPick,
  onChanged,
}: {
  id: number;
  seed: Ticket | null;
  team: Teammate[];
  teams: InboxTeam[];
  now: number;
  phone: boolean;
  onClose: () => void;
  onOpenChat: (t: Ticket) => void;
  onPick: (id: number) => void;
  onChanged: () => void;
}) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [insights, setInsights] = useState<TicketInsights | null>(null);
  const [state, setState] = useState<'ok' | 'failed' | 'gone'>('ok');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState(() => drafts.get(id) ?? '');
  const [allEvents, setAllEvents] = useState(false);
  const fields = useCustomFields().fields.filter((f) => f.applies_to === 'ticket');

  const seq = useRef(0);
  const load = useCallback(async () => {
    const mine = ++seq.current;
    const res = await tryApi(`/api/tickets/${id}`);
    const data = res.ok ? await res.json().catch(() => null) : null;
    if (mine !== seq.current) return;
    if (data) {
      setDetail(data);
      setState('ok');
    } else setState(res.status === 404 ? 'gone' : 'failed');
  }, [id]);
  useEffect(() => {
    void load();
    let timer = 0;
    const again = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void load(), 400);
    };
    window.addEventListener(TICKET_EVENT, again);
    return () => {
      seq.current = -1;
      window.clearTimeout(timer);
      window.removeEventListener(TICKET_EVENT, again);
    };
  }, [load]);

  const changedAt = detail?.updated_at_ms;
  useEffect(() => {
    if (changedAt === undefined) return;
    let live = true;
    api(`/api/tickets/${id}/insights`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => live && d && setInsights(d))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [id, changedAt]);

  const t: Ticket | null = detail ?? seed;
  const close = (
    <button
      type="button"
      onClick={onClose}
      aria-label="Close ticket details"
      className="w-8 h-8 -mr-1.5 shrink-0 inline-flex items-center justify-center rounded-full text-zinc-400 hover:text-white hover:bg-white/[0.08]"
    >
      <X className="w-4 h-4" />
    </button>
  );

  if (state === 'gone' || !t) {
    return (
      <div className="p-4">
        <div className="flex justify-end">{close}</div>
        {state === 'ok' ? (
          <Bones label="Loading the ticket" className="space-y-3">
            <Bone className="h-4 w-24" />
            <Bone className="h-5 w-3/4" />
            <Bone className="h-16 w-full" />
          </Bones>
        ) : (
          <p role="status" className="py-10 text-center text-sm text-zinc-400">
            {state === 'gone' ? 'This ticket was deleted, or you can’t see it any more.' : 'Couldn’t load the ticket.'}
            {state === 'failed' && (
              <button type="button" onClick={() => void load()} className="block mx-auto mt-2 text-sky-300 hover:text-sky-200">
                Try again
              </button>
            )}
          </p>
        )}
      </div>
    );
  }

  const patch = async (change: Record<string, unknown>) => {
    setBusy(true);
    setError(null);
    const res = await tryApi(`/api/tickets/${id}`, { method: 'PATCH', ...jsonBody(change) });
    if (!res.ok) {
      const data = await res.json().catch(() => null);
      setError(typeof data?.detail === 'string' ? data.detail : 'Couldn’t save. Try again.');
    }
    await load();
    setBusy(false);
    onChanged();
  };
  const saveField = async (fieldId: string, value: FieldValue | null): Promise<string | null> => {
    const res = await tryApi(`/api/tickets/${id}`, { method: 'PATCH', ...jsonBody({ fields: { [fieldId]: value } }) });
    if (res.ok) return null;
    const data = await res.json().catch(() => null);
    return typeof data?.detail === 'string' ? data.detail : 'Couldn’t save. Try again.';
  };
  const typeNote = (text: string) => {
    setNote(text);
    if (text) drafts.set(id, text);
    else drafts.delete(id);
  };
  const saveNote = async (e: FormEvent) => {
    e.preventDefault();
    if (!note.trim() || busy) return;
    setBusy(true);
    setError(null);
    const res = await tryApi(`/api/tickets/${id}/notes`, { method: 'POST', ...jsonBody({ text: note.trim() }) });
    if (res.ok) {
      // Only what was saved goes: they may have typed on meanwhile.
      const typed = drafts.get(id) ?? '';
      typeNote(typed.startsWith(note) ? typed.slice(note.length).trimStart() : typed);
      await load();
    } else setError('Couldn’t save the note. Try again.');
    setBusy(false);
  };

  const customer = customerName(t);
  const nameOf = (username: string) => team.find((m) => m.username === username)?.display_name ?? username;
  const due = dueLabel(t, now);
  const active = t.status === 'open' || t.status === 'pending';
  const username = t.contact?.username && `@${t.contact.username}` !== customer ? `@${t.contact.username}` : null;

  // The latest first reply is kept on the ticket, and the ones from before it was reopened with the
  // reopening: they are put in their place here.
  const history: TicketEvent[] = [...(detail?.events ?? [])];
  if (detail && !history.some((e) => e.kind === 'created')) {
    history.push({ kind: 'created', actor: t.source === 'customer' ? 'customer' : 'system', data: {}, created_at_ms: t.created_at_ms });
  }
  const replies = [...history.map((e) => Number(e.data.first_reply_at_ms) || 0), t.first_response_at_ms ?? 0].filter(Boolean);
  for (const at of replies) {
    const again = history.some((e) => reopens(e) && e.created_at_ms <= at);
    history.push({ kind: 'first_reply', actor: 'team', data: { again }, created_at_ms: at });
  }
  history.sort((a, b) => b.created_at_ms - a.created_at_ms);
  const events = allEvents ? history : history.slice(0, FIRST_EVENTS);
  const say = (e: TicketEvent) => sentence(e, { customer, nameOf, teams });

  return (
    <>
      <header className={`shrink-0 px-4 pb-3.5 ${phone ? '' : 'pt-3'}`}>
        <div className="flex items-center gap-2 min-h-8">
          <span className="text-[13px] font-semibold text-white">#{t.number}</span>
          <span className={`text-[10.5px] font-semibold px-2 py-0.5 rounded-full whitespace-nowrap ${statusPill(t.status)}`}>
            {STATUS_LABEL[t.status]}
          </span>
          {busy && <Loader2 className="w-3.5 h-3.5 animate-spin text-zinc-500" />}
          <span className="flex-1" />
          {close}
        </div>
        <h3 className="mt-1 text-[16px] leading-snug font-semibold tracking-tight text-white break-words">{t.subject}</h3>
        <div className="mt-3 flex flex-wrap gap-2">
          <button
            type="button"
            onPointerDown={() => preloadChat(t.subscriber_id)}
            onClick={() => onOpenChat(t)}
            className={`${button} flex-1 bg-white text-[#0a0a0a] border-white hover:bg-zinc-200`}
          >
            <MessageSquare className="w-3.5 h-3.5" /> Open chat
          </button>
          {active ? (
            <button type="button" disabled={busy} onClick={() => void patch({ status: 'resolved' })} data-tip="Also tells the customer in the chat" className={`${plain} flex-1`}>
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" /> Mark resolved
            </button>
          ) : (
            t.status === 'resolved' && (
              <button type="button" disabled={busy} onClick={() => void patch({ status: 'open' })} className={`${plain} flex-1`}>
                <RotateCcw className="w-3.5 h-3.5" /> Reopen
              </button>
            )
          )}
          {active && (
            <button type="button" disabled={busy} onClick={() => void patch({ status: t.status === 'pending' ? 'open' : 'pending' })} className={`${plain} w-full`}>
              {t.status === 'pending' ? 'Back to open' : 'Waiting on customer'}
            </button>
          )}
        </div>
        {error && <p role="alert" className="mt-2 text-[12px] text-rose-300">{error}</p>}
      </header>

      <div className={phone ? '' : 'relative flex-1 min-h-0 overflow-y-auto overscroll-contain no-scrollbar'}>
        <Section title="Customer">
          <div className="flex items-center gap-3">
            <Face id={t.subscriber_id} name={customer} photo={t.contact?.photo} className="w-10 h-10 text-[13px]" />
            <div className="min-w-0">
              <div className="text-[14px] font-semibold text-white truncate">{customer}</div>
              <div className="flex items-center gap-1.5 text-[12px] text-zinc-500">
                <ChannelLogo channel={channelId(t.channel)} />
                <span className="truncate">{channelName(channelId(t.channel))}{username ? ` · ${username}` : ''}</span>
              </div>
            </div>
          </div>
          {(t.contact_email || t.contact_phone || t.video_url) && (
            <div className="mt-2.5 space-y-1.5 text-[12.5px] text-zinc-200">
              {t.contact_email && (
                <div className="flex items-center gap-2 min-w-0">
                  <Mail className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                  <span className="select-text break-all">{t.contact_email}</span>
                </div>
              )}
              {t.contact_phone && (
                <div className="flex items-center gap-2">
                  <Phone className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                  <span className="select-text">{t.contact_phone}</span>
                </div>
              )}
              {t.video_url && (
                <a href={t.video_url} target="_blank" rel="noopener noreferrer" className="flex items-center gap-2 text-sky-300 hover:text-sky-200">
                  <PlayCircle className="w-3.5 h-3.5 shrink-0" /> Screen recording
                </a>
              )}
            </div>
          )}
        </Section>

        {detail?.last_message && (
          <Section title="Latest message from the customer">
            <p className="text-[13px] leading-relaxed text-zinc-200 whitespace-pre-wrap break-words line-clamp-6">{detail.last_message.text}</p>
            <p className="mt-1 text-[11.5px] text-zinc-500">{shortTime(detail.last_message.created_at_ms, now)}</p>
          </Section>
        )}

        <Section title="Times">
          <dl>
            <When label="Created" at={t.created_at_ms} />
            <When
              label="First reply"
              at={t.first_response_at_ms}
              text={due?.overdue ? `Not yet, ${due.text.toLowerCase()}` : 'Not yet'}
              late={due?.overdue}
            />
            {active && !t.first_response_at_ms && <When label={due?.overdue ? 'Reply was due' : 'Reply due'} at={t.due_at_ms} />}
            <When label="Resolved" at={t.resolved_at_ms} />
            <When label="Closed" at={t.closed_at_ms} />
            <When label="Last update" at={t.updated_at_ms} />
          </dl>
        </Section>

        <Section title="Details">
          <div className="grid grid-cols-2 gap-2">
            <label className="space-y-1 min-w-0">
              <span className="block text-[11px] text-zinc-500">Person</span>
              <DarkSelect
                ariaLabel="Ticket person"
                value={t.assignee ?? ''}
                onChange={(v) => void patch({ assignee: v || null })}
                options={[
                  { value: '', label: 'Unassigned' },
                  ...team.map((m) => ({ value: m.username, label: m.display_name })),
                  ...(t.assignee && !team.some((m) => m.username === t.assignee) ? [{ value: t.assignee, label: t.assignee }] : []),
                ]}
              />
            </label>
            {teams.length > 0 && (
              <label className="space-y-1 min-w-0">
                <span className="block text-[11px] text-zinc-500">Team</span>
                <DarkSelect
                  ariaLabel="Ticket team"
                  align="right"
                  value={teams.some((x) => x.id === t.team_id) ? String(t.team_id) : ''}
                  onChange={(v) => void patch({ team_id: v ? Number(v) : null })}
                  options={[
                    { value: '', label: 'No team' },
                    ...teams.map((x) => ({ value: String(x.id), label: x.name, icon: <TeamIcon team={x} size="xs" /> })),
                  ]}
                />
              </label>
            )}
            <label className="space-y-1 min-w-0">
              <span className="block text-[11px] text-zinc-500">Category</span>
              <DarkSelect
                ariaLabel="Ticket category"
                align={teams.length ? 'left' : 'right'}
                value={t.category}
                onChange={(v) => void patch({ category: v })}
                options={CATEGORIES.map((c) => ({ value: c, label: c[0].toUpperCase() + c.slice(1) }))}
              />
            </label>
          </div>
          {detail && fields.length > 0 && (
            <div className="mt-3 space-y-2 text-xs">
              {fields.map((f) => (
                <FieldInput key={f.id} field={f} value={t.fields?.[f.id]} onSave={(v) => saveField(f.id, v)} />
              ))}
            </div>
          )}
        </Section>

        {(insights?.similar.length ?? 0) > 0 && (
          <Section title="Similar tickets, last 7 days">
            <ul className="space-y-1.5">
              {insights!.similar.map((s) => (
                <li key={s.id}>
                  <button type="button" onClick={() => onPick(s.id)} className="w-full flex items-center justify-between gap-2 text-left text-[12.5px] text-zinc-300 hover:text-white">
                    <span className="truncate">#{s.number} · {s.subject}</span>
                    <span className={`shrink-0 px-1.5 py-px rounded-full text-[10px] ${statusPill(s.status)}`}>{STATUS_LABEL[s.status]}</span>
                  </button>
                </li>
              ))}
            </ul>
          </Section>
        )}

        {t.rating != null && (
          <Section title="Customer rating">
            <p className="text-[13px] text-amber-300">★ {t.rating}/5</p>
            {t.rating_comment && <p className="mt-1 text-[12.5px] text-zinc-300 break-words">{t.rating_comment}</p>}
          </Section>
        )}

        <Section title="History">
          <form onSubmit={saveNote} className="mb-3">
            <textarea
              value={note}
              onChange={(e) => typeNote(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) void saveNote(e);
              }}
              maxLength={2000}
              rows={note ? 3 : 1}
              aria-label="Private note"
              placeholder="Add a private note for the team"
              className="block w-full resize-none rounded-xl bg-white/[0.05] border border-white/[0.07] px-3 py-2 text-base md:text-[13px] text-white placeholder:text-zinc-500 focus:outline-none focus:border-white/[0.18]"
            />
            {note.trim() && (
              <button disabled={busy} className={`${plain} mt-2`}>
                Save note
              </button>
            )}
          </form>
          {!detail ? (
            state === 'failed' ? (
              <button type="button" onClick={() => void load()} className="text-[12.5px] text-sky-300 hover:text-sky-200">
                Couldn’t load the history. Try again
              </button>
            ) : (
              <Bones label="Loading the history" className="space-y-2">
                <Bone className="h-4 w-3/4" />
                <Bone className="h-4 w-1/2" />
              </Bones>
            )
          ) : (
            <ol className="space-y-3">
              {events.map((e, i) => (
                <li key={`${e.created_at_ms}-${e.kind}-${i}`} className="flex gap-2.5 text-[12.5px]">
                  {e.kind === 'note' ? (
                    <StickyNote className="w-3.5 h-3.5 mt-0.5 shrink-0 text-amber-300" />
                  ) : (
                    <CircleDot className="w-3.5 h-3.5 mt-0.5 shrink-0 text-zinc-600" />
                  )}
                  <div className="min-w-0">
                    <div className="text-zinc-200 break-words">{say(e)}</div>
                    {e.kind === 'note' && (
                      <div className="mt-1 rounded-lg bg-amber-500/[0.08] px-2.5 py-1.5 text-zinc-200 whitespace-pre-wrap break-words">{String(e.data.text ?? '')}</div>
                    )}
                    <div className="mt-0.5 text-[11.5px] text-zinc-500">{fullTime(e.created_at_ms)}</div>
                  </div>
                </li>
              ))}
            </ol>
          )}
          {!allEvents && history.length > FIRST_EVENTS && (
            <button type="button" onClick={() => setAllEvents(true)} className="mt-3 text-[12.5px] text-sky-300 hover:text-sky-200">
              Show all {history.length}
            </button>
          )}
        </Section>
        {!phone && <OverlayScrollbar />}
      </div>
    </>
  );
}

const reopens = (e: TicketEvent) =>
  e.kind === 'reopened' ||
  (e.kind === 'status' && ['resolved', 'closed'].includes(String(e.data.old)) && ['open', 'pending'].includes(String(e.data.new)));

/** One line of the history in plain words. */
function sentence(
  e: TicketEvent,
  { customer, nameOf, teams }: { customer: string; nameOf: (username: string) => string; teams: InboxTeam[] },
): string {
  const person = e.actor.startsWith('agent:') ? e.actor.slice(6) : null;
  const who = person !== null ? nameOf(person) : e.actor === 'customer' ? customer : e.actor === 'bot' ? 'The bot' : 'HelpAssist';
  const to = e.data.new;
  switch (e.kind) {
    case 'created':
      return `${who} ${e.actor === 'customer' ? 'raised' : 'created'} this ticket`;
    case 'first_reply':
      return e.data.again ? 'The team replied after it was opened again' : 'The team replied for the first time';
    case 'assigned':
      if (!to) return `${who} removed the assigned person`;
      return to === person ? `${who} took this ticket` : `${who} assigned this to ${nameOf(String(to))}`;
    case 'team': {
      if (to == null) return `${who} took it out of its team`;
      const name = teams.find((x) => x.id === to)?.name;
      return name ? `${who} gave this to the team ${name}` : `${who} gave this to a team that was deleted since`;
    }
    case 'category':
      return `${who} changed the category to ${to}`;
    case 'status':
      if (to === 'resolved') return `${who} marked this as resolved`;
      if (to === 'pending') return `${who} marked this as waiting on the customer`;
      if (to === 'closed') return `${who} closed this ticket`;
      return e.actor === 'customer' ? `${who} answered, so it is open again` : `${who} opened this again`;
    case 'reopened':
      return `${who} reopened this ticket`;
    case 'rated':
      return `${who} rated this ${e.data.rating}/5`;
    case 'note':
      return `${who} added a private note`;
    case 'not_sent':
      return `${customer} was not told in the chat: ${e.data.reason ?? 'the message couldn’t be sent'}`;
    default:
      return `${who} updated this ticket`;
  }
}
