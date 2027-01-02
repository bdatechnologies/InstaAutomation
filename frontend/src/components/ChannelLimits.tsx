import { useEffect, useSyncExternalStore } from 'react';
import { Minus, Plus } from 'lucide-react';
import { jsonBody, problemText, tryApi } from '../api';
import { workKey } from '../keptWork';
import { useLiveReload } from '../live';

/** How often the bot may answer, on the channel's own card in Settings → Channels. */

type LimitedChannel = 'whatsapp' | 'instagram' | 'email';
type LimitKey = 'whatsapp_person_hour' | 'instagram_person_hour' | 'instagram_hour' | 'email_person_hour' | 'email_day';
interface Limit {
  value: number;
  default: number;
  min: number;
  max: number;
}
interface View {
  limits: Record<LimitKey, Limit>;
  channels: Record<LimitedChannel, { reached: number; sent?: number }>;
}
interface State {
  view: View | null;
  /** Couldn't be loaded. Not for someone who may not see them: they are told nothing. */
  failed: boolean;
  /** What is typed and not saved yet, as typed. */
  draft: Partial<Record<LimitKey, string>>;
  errors: Partial<Record<LimitKey, string>>;
  /** Just saved. */
  saved: LimitKey[];
}

const FIELDS: Record<LimitedChannel, { key: LimitKey; label: string; note?: (sent: string, gmail: boolean) => string }[]> = {
  whatsapp: [{ key: 'whatsapp_person_hour', label: 'Bot answers per person, each hour' }],
  instagram: [
    { key: 'instagram_person_hour', label: 'Bot answers per person, each hour' },
    { key: 'instagram_hour', label: 'Bot messages per hour, whole account', note: (sent) => `${sent} sent this hour` },
  ],
  email: [
    { key: 'email_person_hour', label: 'Bot emails per person, each hour' },
    {
      key: 'email_day',
      label: 'Bot emails per day, whole mailbox',
      note: (sent, gmail) => `${sent} sent today.${gmail ? ' Gmail allows about 500 emails a day.' : ''}`,
    },
  ],
};

const REFRESH_MS = 60_000;
/** A teammate saved something in a project: maybe these numbers. */
const NEWS = /^(projects|reconnected)$/;
const SAVE_AFTER_MS = 600;
const SAVED_FOR_MS = 2500;

/** Why this can't be saved, or nothing. */
function wrong(typed: string, { min, max }: Limit): string {
  const n = Number(typed);
  if (!typed) return 'Write a number.';
  return n < min || n > max ? `Between ${min} and ${max.toLocaleString()}.` : '';
}

function without<T>(from: Partial<Record<LimitKey, T>>, keys: LimitKey[]): Partial<Record<LimitKey, T>> {
  return Object.fromEntries(Object.entries(from).filter(([k]) => !keys.includes(k as LimitKey)));
}

/**
 * The limits of one project. It outlives the page, so a change made just before leaving is still
 * saved, to the project it was made in. It saves one request at a time: an older answer can never
 * come after a newer one.
 */
class LimitStore {
  state: State = { view: null, failed: false, draft: {}, errors: {}, saved: [] };
  private readonly listeners = new Set<() => void>();
  /** To be saved now; typing again takes a number out until it rests. */
  private ready = new Set<LimitKey>();
  /** Sent without a clear answer: the server may have them, so its last known number proves nothing. */
  private readonly unsure = new Set<LimitKey>();
  private busy = false;
  private turn = 0;
  private timer = 0;
  private savedTimer = 0;

  constructor(private readonly projectId: number) {}

  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  readonly read = () => this.state;

  private set(change: Partial<State>) {
    this.state = { ...this.state, ...change };
    this.listeners.forEach((tell) => tell());
  }

  private ask(init: RequestInit = {}) {
    const headers = { ...(init.headers as Record<string, string>), 'X-Project-Id': String(this.projectId) };
    return tryApi(`/api/projects/${this.projectId}/limits`, { ...init, headers });
  }

  private patch(keys: LimitKey[]) {
    const { view, draft } = this.state;
    const body = Object.fromEntries(
      keys.map((k) => {
        const n = Number(draft[k]);
        return [k, n === view!.limits[k].default ? null : n]; // null: the usual one, also if that changes one day
      }),
    );
    return this.ask({ method: 'PATCH', ...jsonBody(body), keepalive: true }); // it finishes when the tab is closed
  }

  readonly load = async () => {
    if (this.busy) return;
    const mine = ++this.turn;
    const res = await this.ask();
    const view = res.ok ? ((await res.json().catch(() => null)) as View | null) : null;
    if (mine !== this.turn) return; // saved meanwhile: this answer is older
    if (view) {
      this.unsure.clear();
      const same = this.typed().filter((k) => this.state.draft[k] === String(view.limits[k]?.value));
      this.set({
        view,
        failed: false,
        draft: without(this.state.draft, same),
        errors: without(this.state.errors, same),
      });
    } else if (res.status === 403) this.set({ view: null, failed: false, draft: {}, errors: {} });
    else this.set({ failed: true });
  };

  private typed() {
    return Object.keys(this.state.draft) as LimitKey[];
  }

  /** What is typed, may be saved, and isn't what the server already has. */
  private unsaved(): LimitKey[] {
    const { view, draft } = this.state;
    if (!view) return [];
    return this.typed().filter(
      (k) => !wrong(draft[k]!, view.limits[k]) && (this.unsure.has(k) || Number(draft[k]) !== view.limits[k].value),
    );
  }

  change(key: LimitKey, value: string) {
    this.ready.delete(key);
    this.set({
      draft: { ...this.state.draft, [key]: value },
      errors: without(this.state.errors, [key]),
      saved: this.state.saved.filter((k) => k !== key),
    });
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(this.save, SAVE_AFTER_MS);
  }

  /** Left the field: an emptied box shows the saved number again. */
  leave(key: LimitKey) {
    if (this.state.draft[key] === '') this.set({ draft: without(this.state.draft, [key]) });
    this.save();
  }

  readonly save = () => {
    window.clearTimeout(this.timer);
    const { view, draft } = this.state;
    // Back at the saved number: kept as typed, it would hide what a teammate saves later.
    const same = this.typed().filter((k) => !this.unsure.has(k) && draft[k] === String(view?.limits[k].value));
    if (same.length) this.set({ draft: without(draft, same) });
    this.unsaved().forEach((k) => this.ready.add(k));
    if (!this.busy) void this.run();
  };

  /** The tab is closing: nothing can wait for its turn any more. */
  readonly closing = () => {
    if (!this.busy) return this.save();
    const keys = this.unsaved();
    if (keys.length) void this.patch(keys);
  };

  private async run() {
    this.busy = true;
    try {
      for (;;) {
        const keys = this.unsaved().filter((k) => this.ready.has(k));
        this.ready.clear();
        if (!keys.length) return;
        await this.send(keys);
      }
    } finally {
      this.busy = false;
    }
  }

  private async send(keys: LimitKey[]) {
    const sent = { ...this.state.draft };
    this.turn++;
    keys.forEach((k) => this.unsure.add(k));
    const res = await this.patch(keys);
    const view = res.ok ? ((await res.json().catch(() => null)) as View | null) : null;
    // Typed again meanwhile: that number is saved next, and says how it went.
    const settled = keys.filter((k) => this.state.draft[k] === sent[k]);
    if (view) {
      keys.forEach((k) => this.unsure.delete(k));
      this.set({
        view,
        draft: without(this.state.draft, settled),
        errors: without(this.state.errors, settled),
        saved: settled,
      });
      window.clearTimeout(this.savedTimer);
      this.savedTimer = window.setTimeout(() => this.set({ saved: [] }), SAVED_FOR_MS);
      return;
    }
    if (res.status >= 400 && res.status < 500) keys.forEach((k) => this.unsure.delete(k)); // refused
    const problem = res.ok ? 'Not saved.' : await problemText(res, 'Not saved.');
    const failed = keys.filter((k) => this.state.draft[k] === sent[k]);
    this.set({ errors: { ...this.state.errors, ...Object.fromEntries(failed.map((k) => [k, problem])) } });
  }
}

const stores = new Map<string, LimitStore>();
function storeOf(projectId: number): LimitStore {
  const key = workKey('limits', projectId); // also names the person: the next one here starts fresh
  let store = stores.get(key);
  if (!store) stores.set(key, (store = new LimitStore(projectId)));
  return store;
}

/** Loaded once for all the cards. */
export function useLimits(projectId: number): LimitStore {
  const store = storeOf(projectId);
  useLiveReload(store.load, { gap: 1000, when: NEWS });
  useEffect(() => {
    void store.load();
    const look = () => (document.hidden ? store.save() : void store.load());
    const every = window.setInterval(() => !document.hidden && void store.load(), REFRESH_MS);
    document.addEventListener('visibilitychange', look);
    window.addEventListener('pagehide', store.closing);
    return () => {
      window.clearInterval(every);
      document.removeEventListener('visibilitychange', look);
      window.removeEventListener('pagehide', store.closing);
      store.save();
    };
  }, [store]);
  return store;
}

/** For a connected channel only. Nothing for people who may not change the limits. */
export function ChannelLimits({
  channel,
  limits: store,
  gmail = false,
  className = '',
}: {
  channel: LimitedChannel;
  limits: LimitStore;
  gmail?: boolean;
  className?: string;
}) {
  const { view, failed, draft, errors, saved } = useSyncExternalStore(store.subscribe, store.read);
  if (!view) {
    if (!failed) return null;
    return (
      <p className={`text-[11px] max-md:text-xs text-zinc-500 ${className}`}>
        The bot’s limits couldn’t be loaded.{' '}
        <button type="button" onClick={() => void store.load()} className="text-zinc-300 underline underline-offset-2 hover:text-white">
          Try again
        </button>
      </p>
    );
  }
  const { reached, sent } = view.channels[channel];
  return (
    <section aria-label="Bot limits" className={`space-y-3 ${className}`}>
      <div>
        <div className="flex items-center justify-between gap-3">
          <h4 className="text-[13px] text-zinc-100">Bot limits</h4>
          <span role="status" className="text-[11px] max-md:text-xs text-emerald-400">
            {FIELDS[channel].some((f) => saved.includes(f.key)) ? 'Saved' : ''}
          </span>
        </div>
        <p className="text-[11px] max-md:text-xs text-zinc-500">
          At the limit the bot stops, the chat is marked Needs reply and your team takes over.
        </p>
        {reached > 0 && (
          <p className="mt-0.5 text-[11px] max-md:text-xs text-amber-300">
            Reached {reached === 1 ? 'once' : `${reached.toLocaleString()} times`} in the last 24 hours
          </p>
        )}
      </div>
      {FIELDS[channel].map(({ key, label, note }) => (
        <LimitField
          key={key}
          id={`limit-${key}`}
          label={label}
          note={note?.((sent ?? 0).toLocaleString(), gmail)}
          limit={view.limits[key]}
          typed={draft[key] ?? String(view.limits[key].value)}
          error={errors[key]}
          onChange={(v) => store.change(key, v)}
          onSave={store.save}
          onLeave={() => store.leave(key)}
        />
      ))}
    </section>
  );
}

function LimitField({
  id,
  label,
  note,
  limit,
  typed,
  error,
  onChange,
  onSave,
  onLeave,
}: {
  id: string;
  label: string;
  note?: string;
  limit: Limit;
  typed: string;
  error?: string;
  onChange: (value: string) => void;
  onSave: () => void;
  onLeave: () => void;
}) {
  const outside = typed ? wrong(typed, limit) : ''; // emptied to type another one
  const problem = outside || error;
  const now = typed ? Number(typed) : limit.value;
  const by = limit.default >= 100 ? 10 : 1;
  const step = (way: 1 | -1) => {
    const next = Math.max(limit.min, Math.min(limit.max, now + way * by));
    if (next !== now) onChange(String(next));
  };
  // aria-disabled, not disabled: at the last number the keyboard would lose its place.
  const round =
    'apple-press w-8 h-8 max-md:w-10 max-md:h-10 flex items-center justify-center rounded-full text-zinc-400 hover:text-white hover:bg-white/[0.08] aria-disabled:opacity-30 aria-disabled:cursor-default';
  return (
    <div onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && onLeave()}>
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <label htmlFor={id} className="block text-[12.5px] leading-snug text-zinc-300">
            {label}
          </label>
          <p id={`${id}-help`} className="text-[11px] max-md:text-xs text-zinc-500">
            {problem ? (
              <span role="alert" className="text-rose-300">
                {problem}{' '}
                {!outside && (
                  <button
                    type="button"
                    onClick={() => {
                      onSave();
                      document.getElementById(id)?.focus(); // this button goes away
                    }}
                    className="underline underline-offset-2"
                  >
                    Save again
                  </button>
                )}
              </span>
            ) : now !== limit.default ? (
              <button
                type="button"
                onClick={() => {
                  onChange(String(limit.default));
                  document.getElementById(id)?.focus(); // this button goes away
                }}
                className="text-left underline decoration-white/20 underline-offset-2 hover:text-zinc-200"
              >
                Back to the usual {limit.default}
              </button>
            ) : (
              `Usually ${limit.default}`
            )}
          </p>
        </div>
        <div
          className={`shrink-0 flex items-center rounded-full bg-black/20 border ${problem ? 'border-rose-400/50' : 'border-white/[0.08] focus-within:border-white/[0.2]'}`}
        >
          <button type="button" aria-label={`Less: ${label}`} aria-disabled={now <= limit.min} onClick={() => step(-1)} className={round}>
            <Minus className="w-3.5 h-3.5" />
          </button>
          <input
            id={id}
            type="text"
            inputMode="numeric"
            autoComplete="off"
            maxLength={5}
            value={typed}
            aria-invalid={!!problem}
            aria-describedby={note ? `${id}-help ${id}-note` : `${id}-help`}
            onChange={(e) => onChange(e.target.value.replace(/\D/g, '').replace(/^0+(?=\d)/, ''))}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onSave();
              else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
                e.preventDefault();
                step(e.key === 'ArrowUp' ? 1 : -1);
              }
            }}
            className="w-11 bg-transparent text-center text-base md:text-[13px] font-semibold tabular-nums text-white focus:outline-none"
          />
          <button type="button" aria-label={`More: ${label}`} aria-disabled={now >= limit.max} onClick={() => step(1)} className={round}>
            <Plus className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
      {note && (
        <p id={`${id}-note`} className="mt-1 text-[11px] max-md:text-xs text-zinc-500">
          {note}
        </p>
      )}
    </div>
  );
}
