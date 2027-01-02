import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Bot, Camera, Check, CircleAlert, FileText, HardDrive, Minus, Plus, Video, X } from 'lucide-react';
import { api } from '../api';

export type AskKind = 'photo' | 'pdf' | 'video';

/** What a teammate can ask a website visitor for. */
export const ASK_KINDS: { kind: AskKind; label: string; hint: string; icon: typeof Camera }[] = [
  { kind: 'photo', label: 'Ask for a photo', hint: 'Up to 5, 10 MB each', icon: Camera },
  { kind: 'pdf', label: 'Ask for a PDF', hint: 'One, under 10 MB', icon: FileText },
  { kind: 'video', label: 'Ask for a video', hint: 'One, under 50 MB', icon: Video },
];

const ASKED = { photo: 'Asked for a photo', pdf: 'Asked for a PDF', video: 'Asked for a video' };

export function askedFor(kind?: string): string {
  return ASKED[kind as AskKind] ?? 'Asked for a file';
}

/** The request as the team sees it in the chat. `by`: the bot asked for it by itself. */
export function AskedCard({ kind, received, spaced }: { kind?: string; received: boolean; spaced: boolean }) {
  const Icon = received ? Check : (ASK_KINDS.find((k) => k.kind === kind)?.icon ?? Camera);
  return (
    <div className={`flex items-center gap-3 min-w-[200px] max-w-[300px] px-2.5 py-2 rounded-xl bg-white/[0.06] ${spaced ? 'mt-2' : ''}`}>
      <span className={`w-9 h-9 rounded-[10px] text-white flex items-center justify-center shrink-0 ${received ? 'bg-emerald-600' : 'bg-sky-600'}`}>
        <Icon className="w-4 h-4" />
      </span>
      <span className="min-w-0">
        <span className="block text-[13px] font-medium text-zinc-100 truncate">{askedFor(kind)}</span>
        <span className="block text-[11px] text-zinc-400">{received ? 'Received' : 'Waiting for the visitor'}</span>
      </span>
    </div>
  );
}

export interface PhotoState {
  on: boolean;
  used: number;
  limit: number;
  today: number;
  day_limit: number;
  /** The project's number, and whether this chat has its own instead. */
  usual: number;
  custom: boolean;
  left: number;
}

/** 0 B, 340 KB, 2.4 MB, 1.2 GB. */
export function sizeText(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${Math.round(bytes / 1024)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

export interface BotLimit {
  used: number;
  limit: number;
  resets_in_s: number;
  /** When that is; set by the Inbox as the answer arrives. */
  until_ms?: number;
  why: 'person' | 'mailbox' | 'connection';
}

function waitText(ms: number): string {
  const min = Math.ceil(ms / 60_000);
  return min < 60 ? `${min} min` : min < 120 ? 'about an hour' : `about ${Math.round(min / 60)} hours`;
}

/** Only while the bot is stopped in this chat because it answered as often as its channel
 *  allows. Gone by itself when the time is over. */
export function BotLimitRow({ chat, stop, onFree }: { chat: string; stop: BotLimit; onFree: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const until = stop.until_ms ?? 0;
  const [left, setLeft] = useState(until - Date.now());
  useEffect(() => {
    const tick = () => setLeft(until - Date.now());
    tick();
    const every = window.setInterval(tick, 15_000);
    return () => window.clearInterval(every);
  }, [until]);
  if (left <= 0) return null;
  const free = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await api(`/api/inbox/threads/${encodeURIComponent(chat)}/bot-limit/reset`, { method: 'POST' });
      if (!res.ok) throw new Error();
      onFree();
    } catch {
      setError('Not saved. Try again.');
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="px-3 py-2 flex items-center justify-between gap-2">
      <span className="flex items-center gap-2 min-w-0">
        <Bot className="w-3.5 h-3.5 text-amber-300 shrink-0" />
        <span className="min-w-0">
          <span className="block text-amber-300">
            {stop.why === 'mailbox'
              ? 'Daily email limit reached'
              : stop.why === 'connection'
                ? 'Connection limit reached'
                : 'Bot limit reached'}
          </span>
          <span className={`block text-[11px] ${error ? 'text-rose-300' : 'text-zinc-400'}`} role={error ? 'alert' : undefined}>
            {error || `${stop.limit} ${stop.why === 'mailbox' ? 'a day' : 'an hour'}, back in ${waitText(left)}`}
          </span>
        </span>
      </span>
      {stop.why === 'person' && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void free()}
          title="The bot may answer in this chat again, now"
          className="apple-press shrink-0 px-2 py-0.5 rounded-full text-[11px] text-zinc-200 bg-white/[0.08] hover:bg-white/[0.14] hover:text-white disabled:opacity-50"
        >
          Let it answer
        </button>
      )}
    </div>
  );
}

/** The highest photo limit one chat can get, as on the server. */
const MOST_PHOTOS = 100;

/** − or +. One step per click; held down, it keeps going until let go. */
function StepButton({ label, off, onStep, icon: Icon }: { label: string; off: boolean; onStep: () => void; icon: typeof Plus }) {
  const timer = useRef(0);
  const held = useRef(false);
  const latest = useRef(onStep); // held down while a teammate saves: go on from their number
  latest.current = onStep;
  const stop = () => window.clearTimeout(timer.current);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const repeat = () => {
    held.current = true;
    latest.current();
    timer.current = window.setTimeout(repeat, 80);
  };
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-disabled={off}
      onPointerDown={(e) => {
        stop();
        held.current = false;
        if (e.button === 0) timer.current = window.setTimeout(repeat, 400);
      }}
      onPointerUp={stop}
      onPointerLeave={stop}
      onPointerCancel={stop}
      onClick={(e) => {
        stop();
        // Letting go after holding is a click too, but it already counted. (detail 0: the keyboard.)
        if (e.detail === 0 || !held.current) onStep();
        held.current = false;
      }}
      className="apple-press relative before:absolute before:-inset-y-1.5 before:inset-x-0 w-6 h-6 max-md:w-9 max-md:h-9 shrink-0 flex items-center justify-center rounded-full touch-manipulation select-none text-zinc-400 hover:text-white hover:bg-white/[0.08] aria-disabled:opacity-30 aria-disabled:cursor-default"
    >
      <Icon className="w-3.5 h-3.5" />
    </button>
  );
}

type LimitSaved = 'saved' | 'failed' | 'gone';

/** Numbers that couldn't be saved, per chat: still there after a look at another chat. */
const unsaved = new Map<string, string>();

/** Photos used in this chat, and how many may be sent: − 5 +. The number at the right edge never
 *  moves; once it is changed, ✓ (save) and ✕ (put it back) take the place of the words. */
function PhotoRow({ chat, photos, onLimit }: { chat: string; photos: PhotoState; onLimit: (limit: number) => Promise<LimitSaved> }) {
  // What is typed or stepped to but not saved. null: the saved number shows.
  const [draft, setDraft] = useState<string | null>(() => unsaved.get(chat) ?? null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(() => (unsaved.has(chat) ? 'Not saved. Try again.' : ''));
  const [done, setDone] = useState(false); // for screen readers
  const group = useRef<HTMLDivElement>(null);
  const onTick = useRef(false);
  const saved = photos.limit;
  // Back at the saved number, or a teammate saved the same one: nothing left to save.
  if (draft && Number(draft) === saved) {
    unsaved.delete(chat);
    setDraft(null);
  }
  const editing = draft !== null;

  // ✓ or ✕ had the focus and is gone now: stay in the row instead of at the top of the page.
  useLayoutEffect(() => {
    if (!editing && onTick.current) {
      onTick.current = false;
      group.current?.focus({ preventScroll: true });
    }
  }, [editing]);

  const touched = () => {
    unsaved.delete(chat);
    setError('');
    setDone(false);
  };
  const change = (next: string | null) => {
    if (saving) return;
    touched();
    setDraft(next);
  };
  const step = (by: number) => {
    if (saving) return;
    touched();
    setDraft((cur) => {
      const next = Math.max(0, Math.min(MOST_PHOTOS, Number(cur || saved) + by));
      return next === saved ? null : String(next);
    });
  };
  const save = async () => {
    if (saving || !draft) return;
    setSaving(true);
    touched();
    const how = await onLimit(Number(draft));
    setSaving(false);
    if (how === 'saved') {
      setDraft(null);
      setDone(true);
    } else {
      if (how === 'failed') unsaved.set(chat, draft);
      setError(how === 'gone' ? 'This chat was deleted.' : 'Not saved. Try again.');
    }
  };

  const now = draft ? Number(draft) : saved;
  const byDay = !photos.custom && photos.today >= photos.day_limit;
  const line = byDay ? `${photos.today} of ${photos.day_limit} today` : `Photos: ${photos.used} used`;
  const why = byDay
    ? `Daily limit reached: ${photos.today} of ${photos.day_limit} photos today. Set another number to allow more in this chat.`
    : `${photos.used} of ${saved} photos used. ${photos.custom ? `Limit for this chat only, usually ${photos.usual}.` : 'The usual limit.'}`;
  const failed = editing && error !== '';
  const round =
    'apple-press relative before:absolute before:-inset-y-1.5 before:inset-x-0 w-6 h-6 max-md:w-9 max-md:h-9 shrink-0 flex items-center justify-center rounded-full aria-disabled:opacity-40 aria-disabled:cursor-default';
  return (
    <div
      className="@container px-3 h-[37px] max-md:h-[45px] flex items-center justify-between gap-1.5 text-zinc-300"
      onKeyDown={(e) => {
        if (e.key !== 'Escape' || !editing) return;
        e.preventDefault();
        e.stopPropagation();
        change(null);
      }}
    >
      {failed ? (
        <span title={error} className="min-w-0 text-[11px] leading-[13px] text-rose-300">
          <CircleAlert className="w-4 h-4 @min-[200px]:hidden" />
          <span role="alert" className="sr-only @min-[200px]:not-sr-only">
            {error}
          </span>
        </span>
      ) : (
        <span className="flex items-center gap-2 min-w-0" title={photos.on ? why : undefined}>
          <Camera className={`w-3.5 h-3.5 text-zinc-500 shrink-0 ${editing ? 'hidden @min-[200px]:block' : ''}`} />
          <span className={`truncate tabular-nums ${photos.on && photos.left === 0 ? 'text-amber-300' : 'text-zinc-200'}`}>
            {!photos.on ? 'Photos are off' : editing ? `${photos.used} used` : line}
          </span>
        </span>
      )}
      <span role="status" className="sr-only">
        {editing ? (failed || !draft ? '' : `${draft} photos, not saved yet`) : done ? `Saved: ${saved} photos` : ''}
      </span>
      {photos.on && (
        <span className="flex items-center gap-1.5 shrink-0">
          {editing && (
            <span
              className="flex items-center gap-1 max-md:gap-2"
              onFocus={() => {
                onTick.current = true;
              }}
              onBlur={() => {
                onTick.current = false;
              }}
            >
              <button type="button" aria-label="Save for this chat" title="Save for this chat" aria-disabled={saving || !draft} onClick={() => void save()} className={`${round} text-white bg-emerald-600 hover:bg-emerald-500`}>
                <Check className="w-3.5 h-3.5" />
              </button>
              <button type="button" aria-label="Cancel" title="Cancel" aria-disabled={saving} onClick={() => change(null)} className={`${round} text-zinc-300 hover:text-white bg-white/[0.08] hover:bg-white/[0.14]`}>
                <X className="w-3.5 h-3.5" />
              </button>
            </span>
          )}
          <div ref={group} role="group" tabIndex={-1} aria-label="Photo limit in this chat" className="flex items-center rounded-full bg-black/20 border border-white/[0.08] focus-within:border-white/[0.2] focus:outline-none">
            <StepButton label="One photo fewer" off={saving || now <= 0} onStep={() => step(-1)} icon={Minus} />
            <input
              type="text"
              inputMode="numeric"
              autoComplete="off"
              aria-label="Photos allowed in this chat"
              value={draft ?? saved}
              readOnly={saving}
              onFocus={(e) => e.target.select()}
              onChange={(e) => {
                const typed = e.target.value.replace(/^\D+/, '').replace(/\D.*$/, ''); // "5.5" is 5, not 55
                change(typed && String(Math.min(MOST_PHOTOS, Number(typed))));
              }}
              // Left empty: the saved number comes back.
              onBlur={() => draft === '' && change(null)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void save();
                else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
                  e.preventDefault();
                  step(e.key === 'ArrowUp' ? 1 : -1);
                }
              }}
              className="w-8 md:w-7 bg-transparent text-center text-base md:text-xs font-medium tabular-nums text-zinc-100 focus:outline-none"
            />
            <StepButton label="One photo more" off={saving || now >= MOST_PHOTOS} onStep={() => step(1)} icon={Plus} />
          </div>
        </span>
      )}
    </div>
  );
}

/** The last lines of the details card: the room this chat's files take, and its photo limit. */
export function ChatFileRows({
  chat,
  storage,
  photos,
  onLimit,
}: {
  chat: string;
  storage?: { files: number; bytes: number };
  photos?: PhotoState | null;
  onLimit: (limit: number) => Promise<LimitSaved>;
}) {
  return (
    <>
      {storage && (photos || storage.files > 0) && (
        <div className="px-3 py-2.5 flex items-center gap-2 text-zinc-300">
          <HardDrive className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
          <span className={storage.files ? 'text-zinc-200' : 'text-zinc-500'}>
            {storage.files
              ? `Storage: ${storage.bytes ? `${sizeText(storage.bytes)}, ` : ''}${storage.files} ${storage.files === 1 ? 'file' : 'files'}`
              : 'No files stored'}
          </span>
        </div>
      )}
      {photos && <PhotoRow chat={chat} photos={photos} onLimit={onLimit} />}
    </>
  );
}
