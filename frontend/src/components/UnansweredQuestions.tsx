import { useCallback, useEffect, useRef, useState } from 'react';
import { BookOpen, ChevronDown, EyeOff, Loader2, MoreHorizontal, Pencil, Search, Sparkles, X } from 'lucide-react';
import { useAi } from '../aiSwitches';
import { tryApi as api, jsonBody, problemText } from '../api';
import { readWork, useKeepOnLeave, workKey } from '../keptWork';
import { useKeptState } from '../reloadMemory';
import { useLiveReload } from '../live';
import { MobileBottomSheet, SheetGroup, SheetRow } from './MobileBottomSheet';
import { ListBlocks, useNearEnd } from './ListBlocks';
import { ConfirmDialog } from './ConfirmDialog';
import OverlayScrollbar from './OverlayScrollbar';
import { HoverTips } from './HoverTips';
import { SearchHints } from './SearchHints';
import { InfoTip } from './SettingsUi';

interface MissGroup {
  key: string;
  /** Every wording's own key: cleared or hidden together. */
  keys?: string[];
  question: string;
  phrasings: string[];
  count: number;
  channels: string[];
  last_at_ms: number;
}

interface Draft {
  key: string;
  question: string;
  alts: string;
  answer: string;
  status: 'loading' | 'ready' | 'not_found' | 'no_ai' | 'error' | 'manual';
}

const card = 'bg-white/[0.04] border border-white/[0.03] rounded-[22px] p-4 sm:p-5 space-y-4';
const field =
  'w-full bg-black/20 border border-white/[0.08] rounded-xl px-3 py-2 text-base md:text-sm text-white placeholder-zinc-600 focus:outline-none focus:border-white/[0.2]';
const smallBtn =
  'inline-flex items-center gap-1 text-xs px-2.5 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100';
const iconBtn =
  'w-8 h-8 inline-flex items-center justify-center rounded-full text-zinc-400 hover:text-white hover:bg-white/[0.13] active:bg-white/[0.18] transition-colors duration-150';

/** Asked for at a time; more come while scrolling. */
const PAGE = 100;
const groupId = (g: MissGroup) => g.key;
const SEARCH_HINTS = ['Questions', 'Other wordings'];
/** Fewer than this can be read at a glance. */
const SEARCH_FROM = 6;
const CHANNELS: Record<string, string> = {
  web: 'Website',
  instagram: 'Instagram',
  whatsapp: 'WhatsApp',
  telegram: 'Telegram',
  email: 'Email',
};

const NOTES: Partial<Record<Draft['status'], string>> = {
  not_found: 'Your knowledge doesn’t cover this yet. Write the answer below and the bot will know it next time.',
  no_ai: 'Suggestions need a Gemini API key on the server. You can still write the answer below.',
  error: 'Couldn’t draft an answer right now (the AI may be busy). Try again, or write it below.',
};

/** The suggested answer (plain text, maybe with **bold** and "- " lists) as article HTML. */
function answerToHtml(text: string): string {
  const esc = (s: string) =>
    s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const inline = (s: string) => esc(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  return text
    .trim()
    .split(/\n\s*\n/)
    .map((block) => {
      const lines = block.split('\n').map((l) => l.trim()).filter(Boolean);
      if (lines.length && lines.every((l) => /^[-•*]\s+/.test(l))) {
        return `<ul>${lines.map((l) => `<li><p>${inline(l.replace(/^[-•*]\s+/, ''))}</p></li>`).join('')}</ul>`;
      }
      return `<p>${lines.map(inline).join('<br>')}</p>`;
    })
    .join('');
}

/** A tidy article title from how a customer typed the question. */
function titleFrom(question: string): string {
  const t = question.trim().replace(/\s+/g, ' ').slice(0, 200);
  return t.charAt(0).toUpperCase() + t.slice(1);
}

function uniqueAlts(question: string, candidates: string[]): string[] {
  const seen = new Set([question.trim().toLowerCase()]);
  const out: string[] = [];
  for (const c of candidates) {
    const t = c.trim();
    if (t && !seen.has(t.toLowerCase())) {
      seen.add(t.toLowerCase());
      out.push(t);
    }
  }
  return out;
}

/** An answer typed but not saved, with its question: that may be far down the list by now. */
interface KeptAnswer {
  draft: Draft;
  group: MissGroup;
}
const draftText = (d: Draft | null) => d && JSON.stringify([d.question.trim(), d.alts.trim(), d.answer.trim()]);

export function UnansweredQuestions({
  projectId,
  learned,
  onAdded,
  onReady,
  onOpenHelpArticle,
}: {
  projectId: number;
  /** How many Q&As the bot has learned: a new one may answer some of these. null: not known yet. */
  learned: number | null;
  onAdded: () => Promise<void>;
  /** The questions are in, or won't come. */
  onReady: () => void;
  /** Admins only: set when the Help Center is available, to start an article from a question. */
  onOpenHelpArticle?: (articleId: number) => void;
}) {
  const ai = useAi();
  const [groups, setGroups] = useState<MissGroup[]>([]);
  /** All there are, and how many the search found. null: not loaded yet. */
  const [counts, setCounts] = useState<{ total: number; found: number } | null>(null);
  const [expanded, setExpanded] = useKeptState('knowledge.unansweredOpen', false);
  const [want, setWant] = useState(PAGE);
  const [articleKey, setArticleKey] = useState<string | null>(null);
  const storeKey = workKey('unanswered', projectId);
  const [kept] = useState(() => readWork<KeptAnswer>(storeKey));
  const [stillHere, setStillHere] = useState(kept !== null);
  const [draft, setDraft] = useState<Draft | null>(kept?.draft ?? null);
  /** The question being answered: at the top of the list if a new list doesn't have it. */
  const answered = useRef<MissGroup | null>(kept?.group ?? null);
  const opened = useRef<string | null>(null); // the form as it was opened
  const whileSaving = useKeepOnLeave<KeptAnswer>(storeKey, () =>
    draft && draft.status !== 'loading' && answered.current && draftText(draft) !== opened.current
      ? { draft, group: answered.current }
      : null,
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  /** Phone: whose dots were tapped. */
  const [menuKey, setMenuKey] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const [words, setWords] = useState('');
  useEffect(() => {
    const typed = query.trim().toLowerCase();
    if (typed === words) return;
    const t = window.setTimeout(() => {
      setWords(typed);
      setWant(PAGE);
      listRef.current?.scrollTo({ top: 0 }); // the most asked are at the top
    }, typed ? 200 : 0);
    return () => window.clearTimeout(t);
  }, [query, words]);
  const menuGroup = groups.find((g) => g.key === menuKey);
  const fromMenu = (run: () => void) => {
    setMenuKey(null);
    run();
  };

  // The answer form opens inside the list: bring its question to the top, so the form fits below.
  const draftKey = draft?.key;
  useEffect(() => {
    const list = listRef.current;
    const row = draftKey ? list?.querySelector<HTMLElement>('[data-answering]') : null;
    if (!list || !row) return;
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const top = list.scrollTop + row.getBoundingClientRect().top - list.getBoundingClientRect().top;
    list.scrollTo({ top, behavior: calm ? 'auto' : 'smooth' });
  }, [draftKey, draft?.status]);

  const asked = useRef(0);
  const drafting = useRef(false);
  drafting.current = draft !== null;
  const load = useCallback(async () => {
    const mine = ++asked.current;
    const res = await api(`/api/knowledge/misses/groups?limit=${want}&q=${encodeURIComponent(words)}`);
    if (!res.ok) {
      onReady();
      return;
    }
    const next: MissGroup[] = await res.json();
    if (mine !== asked.current) return; // a newer search or a change overtook it
    // Back to a half-written answer: its question comes first.
    const mineFirst = drafting.current ? answered.current : null;
    setGroups(mineFirst ? [next.find((g) => g.key === mineFirst.key) ?? mineFirst, ...next.filter((g) => g.key !== mineFirst.key)] : next);
    setCounts({
      total: Number(res.headers.get('X-Total-Count') ?? next.length),
      found: Number(res.headers.get('X-Found-Count') ?? next.length),
    });
    onReady();
  }, [want, words, onReady]);

  const answering = draft !== null && counts !== null; // the first list always loads
  const loadedWords = useRef(words);
  const knownLearned = useRef(learned);
  useEffect(() => {
    const firstCount = knownLearned.current === null && learned !== null;
    knownLearned.current = learned;
    if (firstCount) return; // the page's Q&As came in: these were asked for at the same time
    if (answering && loadedWords.current === words) return;
    loadedWords.current = words;
    void load();
  }, [load, learned, answering, words]);
  const endRef = useNearEnd<HTMLDivElement>(
    () => setWant((n) => Math.max(n, groups.length + PAGE)),
    (counts?.found ?? 0) > groups.length,
    groups.length,
  );
  useLiveReload(load, { gap: 5000, on: draft === null }); // the question being answered stays put

  const groupAction = async (g: MissGroup, action: 'dismiss' | 'ignore') => {
    const res = await api(`/api/knowledge/misses/groups/${action}`, { method: 'POST', ...jsonBody({ key: g.key, keys: g.keys ?? [] }) });
    if (!res.ok) {
      setError(await problemText(res));
      return;
    }
    if (draft?.key === g.key) setDraft(null);
    asked.current++; // a list asked for before this would bring it back
    setGroups((prev) => prev.filter((x) => x.key !== g.key));
    setCounts((c) => c && { total: Math.max(0, c.total - 1), found: Math.max(0, c.found - 1) });
  };

  const [askDiscard, setAskDiscard] = useState<(() => void) | null>(null);
  /** Opens a question, asking first if the answer to another one is half written. */
  const answer = (g: MissGroup, suggest: boolean) => {
    const open = () => void startDraft(g, suggest);
    if (draft && draft.status !== 'loading' && draftText(draft) !== opened.current) setAskDiscard(() => open);
    else open();
  };

  const startDraft = async (g: MissGroup, suggest: boolean) => {
    setError(null);
    const base: Draft = {
      key: g.key,
      question: g.question,
      alts: uniqueAlts(g.question, g.phrasings).join('\n'),
      answer: '',
      status: suggest ? 'loading' : 'manual',
    };
    answered.current = g;
    opened.current = draftText(base);
    setStillHere(false);
    setDraft(base);
    if (!suggest) return;
    const res = await api('/api/knowledge/suggest', { method: 'POST', ...jsonBody({ question: g.question }) });
    const data = res.ok ? await res.json() : { status: 'error' };
    setDraft((current) => {
      if (!current || current.key !== g.key) return current;
      if (data.status !== 'ok') return { ...current, status: data.status in NOTES ? data.status : 'error' };
      return {
        ...current,
        answer: data.answer,
        alts: uniqueAlts(current.question, [...current.alts.split('\n'), ...(data.alternates ?? [])]).join('\n'),
        status: 'ready',
      };
    });
  };

  // A draft help article for the question. If the knowledge now covers it, the AI's answer
  // (from that knowledge only) fills it in; otherwise it starts empty for the team to write.
  const startArticle = async (g: MissGroup) => {
    if (!onOpenHelpArticle) return;
    setError(null);
    setArticleKey(g.key);
    try {
      const sug = ai.writing
        ? await api('/api/knowledge/suggest', { method: 'POST', ...jsonBody({ question: g.question }) })
        : null;
      const data = sug?.ok ? await sug.json().catch(() => null) : null;
      if (data?.status === 'ok' && data.answer) {
        // Turn the one-customer answer into a general article (no amounts or details from this customer).
        const general = await api('/api/help/articles/from-answer', {
          method: 'POST',
          ...jsonBody({ question: g.question, answer: String(data.answer) }),
        });
        if (general.ok) {
          const article: { id: number } = await general.json();
          await groupAction(g, 'dismiss');
          onOpenHelpArticle(article.id);
          return;
        }
      }
      // Not covered by the knowledge (or the AI is busy): start it for the team to write.
      const created = await api('/api/help/articles', { method: 'POST', ...jsonBody({ title: titleFrom(g.question) }) });
      if (!created.ok) {
        const d = await created.json().catch(() => null);
        setError(typeof d?.detail === 'string' ? d.detail : 'Could not create the article.');
        return;
      }
      const article: { id: number } = await created.json();
      if (data?.status === 'ok' && data.answer) {
        await api(`/api/help/articles/${article.id}`, {
          method: 'PATCH',
          ...jsonBody({ body_html: answerToHtml(String(data.answer)) }),
        });
      }
      await groupAction(g, 'dismiss');
      onOpenHelpArticle(article.id);
    } finally {
      setArticleKey(null);
    }
  };

  const saveDraft = async (): Promise<boolean> => {
    if (!draft) return false;
    setSaving(true);
    setError(null);
    const res = await api('/api/knowledge/qa', {
      method: 'POST',
      ...jsonBody({
        question: draft.question.trim(),
        alt_questions: draft.alts.split('\n').map((s) => s.trim()).filter(Boolean),
        answer: draft.answer.trim(),
      }),
    });
    setSaving(false);
    if (!res.ok) {
      setError(await problemText(res));
      return false;
    }
    const group = groups.find((g) => g.key === draft.key);
    setDraft(null);
    void (async () => {
      if (group) await groupAction(group, 'dismiss');
      await onAdded();
    })();
    return true;
  };

  const isOpen = expanded || draft !== null;

  return (
    <section className={card}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2.5 md:min-h-[34px]">
        <div className="flex-1 flex items-center gap-1.5 whitespace-nowrap min-w-0">
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={isOpen}
            className="flex items-center gap-1.5 text-[15px] font-semibold tracking-[-0.015em] text-white min-w-0 text-left group"
          >
            <span className="truncate" aria-live="polite">
              Unanswered questions{counts && ` (${counts.total.toLocaleString()})`}
            </span>
            <span className="w-6 h-6 rounded-full bg-white/[0.06] group-hover:bg-white/[0.12] flex items-center justify-center shrink-0 transition-colors">
              <ChevronDown
                className={`w-3.5 h-3.5 text-zinc-300 transition-transform duration-200 motion-reduce:transition-none ${isOpen ? 'rotate-180' : ''}`}
                aria-hidden="true"
              />
            </span>
          </button>
          <InfoTip text="Questions the bot handed to your team, most-asked first. Answer them once and the bot knows them next time." />
        </div>
        {((counts?.total ?? 0) >= SEARCH_FROM || query) && (
          <div className="relative max-md:w-full">
            <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
            <input
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                if (e.target.value.trim()) setExpanded(true);
              }}
              aria-label="Search unanswered questions"
              className="w-48 max-md:w-full bg-black/20 border border-white/[0.08] rounded-full pl-8 pr-3 py-1.5 text-base md:text-sm text-white focus:outline-none focus:border-white/[0.2]"
            />
            {!query && <SearchHints words={SEARCH_HINTS} className="left-[33px] text-base md:text-sm" />}
          </div>
        )}
      </div>
      <div
        ref={(el) => el?.toggleAttribute('inert', !isOpen)}
        style={{ transitionTimingFunction: 'var(--fold)' }}
        className={`grid -mt-4 transition-[grid-template-rows,opacity] duration-300 motion-reduce:transition-none ${
          isOpen ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0 pointer-events-none'
        }`}
      >
        <div className="overflow-hidden min-h-0">
          <div className="pt-4 space-y-4">
      {error && (
        <div className="text-xs text-rose-300 bg-rose-950/40 border border-rose-900/50 p-2.5 rounded-lg">{error}</div>
      )}
      <ConfirmDialog
        open={askDiscard !== null}
        title="Leave this answer?"
        message="The answer you're writing isn't saved. Its text will be lost."
        confirmLabel="Leave it"
        onConfirm={() => {
          askDiscard?.();
          setAskDiscard(null);
        }}
        onCancel={() => setAskDiscard(null)}
      />
      <div
        ref={listRef}
        data-tall={draft ? '' : undefined}
        data-zoom-scroll
        className="unanswered-list relative overflow-y-auto no-scrollbar -mr-3 pr-3"
      >
        <div className="lined">
        <ListBlocks name="unanswered" items={groups} idOf={groupId} list={words} row={(g) => (
          <div key={g.key} data-answering={draft?.key === g.key || undefined} className="group py-2.5 space-y-2 border-t border-[#262629]">
            <div className="flex items-start gap-3 justify-between">
              <div className="min-w-0">
                <div className="text-sm text-white break-words">
                  {g.question}
                  {g.count > 1 && (
                    <span className="ml-2 align-middle text-[10px] font-medium px-1.5 py-px rounded bg-amber-950 border border-amber-900 text-amber-300">
                      asked {g.count}×
                    </span>
                  )}
                </div>
                <div className="text-[11px] text-zinc-500">
                  {g.channels.map((c) => CHANNELS[c] ?? c).join(' · ')} · last{' '}
                  {new Date(g.last_at_ms).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}
                </div>
                {g.phrasings.length > 1 && (
                  <div className="text-[11px] text-zinc-500 truncate" title={g.phrasings.join(' · ')}>
                    Also asked as: {g.phrasings.slice(1).join(' · ')}
                  </div>
                )}
              </div>
              <div className="flex items-center shrink-0 -my-0.5">
                {/* The rest shows when the row is pointed at; on a phone it is behind the dots. */}
                <span className="max-md:hidden flex items-center opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity duration-150">
                  {ai.writing && (
                    <button type="button" onClick={() => answer(g, false)} data-tip="Write answer" aria-label="Write answer" className={iconBtn}>
                      <Pencil className="w-4 h-4" />
                    </button>
                  )}
                  {onOpenHelpArticle && (
                    <button
                      type="button"
                      onClick={() => void startArticle(g)}
                      disabled={articleKey !== null}
                      data-tip="Start a help article"
                      aria-label="Start a help article"
                      className={`${iconBtn} disabled:opacity-50`}
                    >
                      <BookOpen className="w-4 h-4" />
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => void groupAction(g, 'ignore')}
                    data-tip="Not relevant: hide it for good"
                    aria-label="Mark as not relevant"
                    className={iconBtn}
                  >
                    <EyeOff className="w-4 h-4" />
                  </button>
                  <button
                    type="button"
                    onClick={() => void groupAction(g, 'dismiss')}
                    data-tip="Clear: comes back if asked again"
                    aria-label="Clear"
                    className={iconBtn}
                  >
                    <X className="w-4 h-4" />
                  </button>
                </span>
                <button
                  type="button"
                  onClick={() => answer(g, ai.writing)}
                  disabled={articleKey === g.key}
                  data-tip={ai.writing ? 'Draft an answer from your knowledge' : 'Write answer'}
                  aria-label={ai.writing ? 'Suggest answer' : 'Write answer'}
                  className={`${smallBtn} ml-1.5 max-md:w-9 max-md:h-9 max-md:justify-center max-md:px-0`}
                >
                  {articleKey === g.key ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : ai.writing ? (
                    <Sparkles className="w-3.5 h-3.5 text-violet-300" />
                  ) : (
                    <Pencil className="w-3.5 h-3.5" />
                  )}
                  <span className="max-md:hidden">{articleKey === g.key ? 'Starting…' : ai.writing ? 'Suggest' : 'Answer'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setMenuKey(g.key)}
                  aria-label="More options"
                  aria-haspopup="dialog"
                  className="md:hidden apple-press w-10 h-10 -mr-2 rounded-full inline-flex items-center justify-center text-zinc-400"
                >
                  <MoreHorizontal className="w-4 h-4" />
                </button>
              </div>
            </div>

            {draft?.key === g.key && (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!saving) void whileSaving(saveDraft);
                }}
                className="space-y-2 border border-white/[0.06] rounded-xl p-3 bg-[#18181b]">
                {draft.status === 'loading' ? (
                  <div className="flex items-center gap-2 text-xs text-zinc-400 py-2">
                    <Loader2 className="w-4 h-4 animate-spin" /> Drafting an answer from your knowledge…
                  </div>
                ) : (
                  <>
                    {stillHere && <p role="status" className="text-[11px] text-amber-300">Your answer is still here. Press Add as Q&amp;A to keep it.</p>}
                    {!stillHere && NOTES[draft.status] && <p className="text-[11px] text-amber-300">{NOTES[draft.status]}</p>}
                    {draft.status === 'ready' && (
                      <p className="text-[11px] text-violet-300">Drafted from your knowledge. Check it before adding.</p>
                    )}
                    <input
                      value={draft.question}
                      onChange={(e) => setDraft({ ...draft, question: e.target.value })}
                      maxLength={500}
                      required
                      aria-label="Question"
                      className={field}
                    />
                    <textarea
                      value={draft.alts}
                      onChange={(e) => setDraft({ ...draft, alts: e.target.value })}
                      rows={3}
                      placeholder="Other ways people ask it (one per line)"
                      aria-label="Other ways people ask it"
                      className={field}
                    />
                    <textarea
                      value={draft.answer}
                      onChange={(e) => setDraft({ ...draft, answer: e.target.value })}
                      rows={3}
                      maxLength={4000}
                      required
                      placeholder="Answer"
                      aria-label="Answer"
                      className={field}
                    />
                    <div className="flex gap-2">
                      <button
                        disabled={saving || !draft.answer.trim()}
                        className="inline-flex items-center gap-2 bg-white hover:bg-zinc-200 text-[#0a0a0a] font-medium text-sm px-5 py-2 rounded-full disabled:opacity-40"
                      >
                        {saving && <Loader2 className="w-4 h-4 animate-spin" />} Add as Q&amp;A
                      </button>
                      <button type="button" onClick={() => setDraft(null)} className="text-xs px-3 py-2 rounded-full text-zinc-300 hover:bg-white/[0.07]">
                        Cancel
                      </button>
                    </div>
                  </>
                )}
              </form>
            )}
          </div>
        )} />
        {counts?.total === 0 && <div className="py-4 text-xs text-zinc-500">Nothing to answer. Nice!</div>}
        {counts !== null && counts.total > 0 && counts.found === 0 && (
          <div className="py-4 text-xs text-zinc-500">No question matches “{words}”.</div>
        )}
        </div>
        <div ref={endRef} />
        <OverlayScrollbar topInset={2} bottomInset={2} />
        <HoverTips within={listRef} />
      </div>
          </div>
        </div>
      </div>
      <MobileBottomSheet open={menuKey !== null} onClose={() => setMenuKey(null)} title={menuGroup?.question}>
        {menuGroup && (
          <div className="px-2 pt-1 pb-2 space-y-3">
            <SheetGroup>
              {ai.writing && (
                <SheetRow icon={<Sparkles className="w-[18px] h-[18px] text-violet-300" />} label="Suggest answer" onClick={() => fromMenu(() => answer(menuGroup, true))} />
              )}
              <SheetRow icon={<Pencil className="w-[18px] h-[18px] text-zinc-400" />} label="Write answer" onClick={() => fromMenu(() => answer(menuGroup, false))} />
              {onOpenHelpArticle && (
                <SheetRow icon={<BookOpen className="w-[18px] h-[18px] text-zinc-400" />} label="Start a help article" disabled={articleKey !== null} onClick={() => fromMenu(() => void startArticle(menuGroup))} />
              )}
            </SheetGroup>
            <SheetGroup>
              <SheetRow icon={<EyeOff className="w-[18px] h-[18px] text-zinc-400" />} label="Not relevant" onClick={() => fromMenu(() => void groupAction(menuGroup, 'ignore'))} />
              <SheetRow icon={<X className="w-[18px] h-[18px] text-zinc-400" />} label="Clear" onClick={() => fromMenu(() => void groupAction(menuGroup, 'dismiss'))} />
            </SheetGroup>
          </div>
        )}
      </MobileBottomSheet>
    </section>
  );
}
