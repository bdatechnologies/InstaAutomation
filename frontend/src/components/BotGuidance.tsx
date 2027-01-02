import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  CircleSlash,
  Hand,
  ListChecks,
  Loader2,
  Pencil,
  Play,
  Plus,
  ScrollText,
  Square,
  Trash2,
  X,
} from 'lucide-react';
import { useAi } from '../aiSwitches';
import { tryApi as api, jsonBody, problemText as errorText } from '../api';
import { readWork, useKeepOnLeave, workKey } from '../keptWork';
import { useKeptState } from '../reloadMemory';
import { FormattedText } from './FormattedText';
import { HoverTips } from './HoverTips';
import OverlayScrollbar from './OverlayScrollbar';
import { InfoTip, Switch } from './SettingsUi';

/* Bot rules ("guidance"): plain-English instructions for how the bot behaves, and
   "Test many questions": run a list of questions through the bot at once. */

interface Rule {
  id: string;
  text: string;
  enabled: boolean;
  /** Set by the server's check: the rule seems to disagree with the knowledge (bot skips it). */
  conflict?: string;
  conflict_source?: string;
  /** The team keeps the rule despite the warning. */
  use_anyway?: boolean;
}

interface RuleCheck {
  status: 'checking' | 'ok' | 'conflict' | 'no_ai' | 'ai_off' | 'error';
  message?: string;
  source?: string;
}

interface BatchResult {
  question: string;
  kind: string;
  source: string;
  text: string;
  sources: string[];
}

interface BatchRun {
  id: string;
  state: 'running' | 'done' | 'stopped';
  total: number;
  questions: string[];
  results: BatchResult[];
}

const card = 'bg-white/[0.04] border border-white/[0.03] rounded-[22px] p-5 space-y-4';
const input =
  'w-full bg-black/20 border border-white/[0.08] rounded-xl px-3 py-2 text-base md:text-sm text-white placeholder-zinc-500 focus:outline-none focus:border-white/[0.2]';
const primaryBtn =
  'inline-flex items-center justify-center gap-2 min-h-[44px] md:min-h-0 bg-white hover:bg-zinc-200 text-[#0a0a0a] font-medium text-sm px-5 py-2 rounded-full disabled:opacity-50';
const ghostBtn =
  'inline-flex items-center justify-center gap-1.5 min-h-[44px] md:min-h-0 text-sm text-zinc-300 hover:text-white px-4 py-2 rounded-full border border-white/[0.1] hover:bg-white/[0.06] disabled:opacity-50';
const iconBtn =
  'p-2 rounded-full text-zinc-400 hover:text-white hover:bg-white/[0.13] active:bg-white/[0.18] transition-colors duration-150';

const EXAMPLES = [
  'Ask for the order number before talking about refunds or returns.',
  'Never promise an exact delivery date.',
  'If the customer sounds upset, apologise first.',
  'Don’t talk about other brands or competitors.',
];

const MAX_RULE = 300;

/* ------------------------------------------------------------------------------------------- */

/** Rules typed but not saved: a new one, and the change of one that is there. */
interface KeptRules {
  draft: string;
  editingId: string | null;
  editText: string;
}

export function BotRulesCard({ projectId, onReady }: { projectId: number; /** The rules are in, or won't come. */ onReady: () => void }) {
  const ai = useAi();
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [expanded, setExpanded] = useKeptState('knowledge.rulesOpen', false);
  const [maxRules, setMaxRules] = useState(30);
  const [kept] = useState(() => readWork<KeptRules>(workKey('rules', projectId)));
  const [draft, setDraft] = useState(kept?.draft ?? '');
  const [editingId, setEditingId] = useState<string | null>(kept?.editingId ?? null);
  const [editText, setEditText] = useState(kept?.editText ?? '');
  const whileSaving = useKeepOnLeave<KeptRules>(workKey('rules', projectId), () => {
    const was = latest.current?.find((r) => r.id === editingId)?.text;
    const editing = editingId !== null && editText.trim() !== '' && editText.trim() !== was;
    if (!draft.trim() && !editing) return null;
    return { draft, editingId: editing ? editingId : null, editText: editing ? editText : '' };
  });
  const [checks, setChecks] = useState<Record<string, RuleCheck>>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** The list as last shown, with switches moved but not saved yet. */
  const latest = useRef<Rule[] | null>(null);
  latest.current = rules;
  const switching = useRef(Promise.resolve());
  const listRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    const res = await api('/api/knowledge/guidance');
    if (res.ok) {
      const data = await res.json();
      setRules(data.rules);
      // The rule being changed was deleted meanwhile: its text goes to the box for a new one.
      if (kept?.editingId && !data.rules.some((r: Rule) => r.id === kept.editingId)) {
        setEditingId(null);
        setDraft((d) => d || kept.editText);
      }
      setMaxRules(data.max_rules ?? 30);
    }
    onReady();
  }, [onReady, kept]);
  useEffect(() => {
    void load();
  }, [load]);

  const save = async (next: Rule[]): Promise<Rule[] | null> => {
    const before = rules ?? [];
    setSaving(true);
    setError(null);
    await switching.current; // a switch still being saved goes first
    const res = await api('/api/knowledge/guidance', { method: 'PUT', ...jsonBody({ rules: next, before }) });
    setSaving(false);
    if (!res.ok) {
      setError(await errorText(res));
      return null;
    }
    const saved: Rule[] = (await res.json()).rules;
    setRules(saved);
    return saved;
  };

  /** Ask the AI whether the rule states a fact that the knowledge contradicts. */
  const check = async (rule: Rule) => {
    setChecks((c) => ({ ...c, [rule.id]: { status: 'checking' } }));
    const res = await api('/api/knowledge/guidance/check', {
      method: 'POST',
      ...jsonBody({ id: rule.id, text: rule.text }),
    });
    const data: RuleCheck & { rules?: Rule[] } = res.ok ? await res.json() : { status: 'error' };
    if (data.rules) setRules(data.rules);
    // A clash is shown from the saved rule itself; only the other outcomes need a note.
    setChecks((c) => (data.status === 'conflict' ? omit(c, rule.id) : { ...c, [rule.id]: data }));
    if (data.status === 'ok') {
      // "No clash" only needs a moment on screen.
      window.setTimeout(
        () => setChecks((c) => (c[rule.id]?.status === 'ok' ? omit(c, rule.id) : c)),
        4000,
      );
    }
  };

  const add = async (text: string): Promise<boolean> => {
    const clean = text.trim();
    if (!clean || !rules) return false;
    const saved = await save([...rules, { id: '', text: clean, enabled: true }]);
    if (!saved) return false;
    setDraft('');
    void check(saved[saved.length - 1]);
    // It joins at the end: bring that into view.
    window.setTimeout(() => listRef.current?.scrollTo({ top: listRef.current.scrollHeight, behavior: 'smooth' }), 50);
    return true;
  };

  const saveEdit = async (): Promise<boolean> => {
    if (!rules || !editingId) return false;
    const clean = editText.trim();
    if (!clean) return false;
    const saved = await save(rules.map((r) => (r.id === editingId ? { ...r, text: clean } : r)));
    if (!saved) return false;
    const rule = saved.find((r) => r.id === editingId);
    setEditingId(null);
    if (rule) void check(rule);
    return true;
  };

  const remove = async (id: string) => {
    if (!rules) return;
    if (await save(rules.filter((r) => r.id !== id))) setChecks((c) => omit(c, id));
  };

  /** Moves at once and saves behind it, so the other switches never wait for this one. */
  const toggle = (id: string, enabled: boolean) => {
    const before = latest.current;
    if (!before) return;
    const next = before.map((r) => (r.id === id ? { ...r, enabled } : r));
    latest.current = next;
    setRules(next);
    setError(null);
    switching.current = switching.current.then(async () => {
      try {
        const res = await api('/api/knowledge/guidance', { method: 'PUT', ...jsonBody({ rules: next, before }) });
        if (res.ok) return;
        setError(await errorText(res));
      } catch {
        setError("Couldn't reach the server, so this wasn't saved. Try again.");
      }
      setRules(before);
      await load(); // back to what is saved
    });
  };

  const useAnyway = async (id: string, value: boolean) => {
    if (!rules) return;
    await save(rules.map((r) => (r.id === id ? { ...r, use_anyway: value } : r)));
  };

  const full = (rules?.length ?? 0) >= maxRules;
  const isOpen = expanded || editingId !== null || Boolean(draft.trim());

  return (
    <section className={card}>
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <div className="w-9 h-9 shrink-0 rounded-xl bg-violet-500/15 text-violet-300 flex items-center justify-center">
            <ScrollText className="w-[18px] h-[18px]" />
          </div>
          <div className="flex items-center gap-1.5 min-w-0">
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              aria-expanded={isOpen}
              className="flex items-center gap-1.5 text-[15px] font-semibold tracking-[-0.015em] text-white min-w-0 text-left group"
            >
              <span className="truncate" aria-live="polite">
                Bot rules{rules !== null && ` (${rules.length})`}
              </span>
              <span className="w-6 h-6 rounded-full bg-white/[0.06] group-hover:bg-white/[0.12] flex items-center justify-center shrink-0 transition-colors">
                <ChevronDown
                  className={`w-3.5 h-3.5 text-zinc-300 transition-transform duration-200 motion-reduce:transition-none ${isOpen ? 'rotate-180' : ''}`}
                  aria-hidden="true"
                />
              </span>
            </button>
            <InfoTip text="Tell the bot how to behave, like you’d brief a new teammate. Facts (prices, policies, times) still come only from your knowledge." />
          </div>
        </div>
        {rules && rules.length > 0 && (
          <span className="text-[11px] text-zinc-500 shrink-0">
            {rules.length}/{maxRules}
          </span>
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
        <div className="text-xs text-rose-300 bg-rose-950/40 border border-rose-900/50 p-2.5 rounded-lg flex justify-between gap-3">
          <span>{error}</span>
          <button onClick={() => setError(null)} aria-label="Dismiss">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {!ai.chatbot && (
        <p className="text-xs text-amber-300">
          Not used right now, because AI is off in the chatbot. You can still edit your rules; they work again when you turn it on in Settings → Bot and AI.
        </p>
      )}

      {rules === null ? (
        <div className="flex justify-center py-4">
          <Loader2 className="w-4 h-4 animate-spin text-zinc-500" />
        </div>
      ) : (
        <>
          {rules.length > 0 && (
            <div ref={listRef} className="max-h-[420px] overflow-y-auto no-scrollbar relative -mr-3 pr-3">
            <ul className="space-y-2">
              {rules.map((r, i) => {
                const c = checks[r.id];
                return (
                  <li key={r.id} className="rounded-xl bg-black/20 border border-white/[0.06] p-3">
                    {editingId === r.id ? (
                      <div className="space-y-2">
                        <textarea
                          value={editText}
                          onChange={(e) => setEditText(e.target.value)}
                          maxLength={MAX_RULE}
                          rows={2}
                          autoFocus
                          className={`${input} resize-none`}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' && !e.shiftKey) {
                              e.preventDefault();
                              void whileSaving(saveEdit);
                            }
                            if (e.key === 'Escape') setEditingId(null);
                          }}
                        />
                        <div className="flex justify-end gap-2">
                          <button type="button" onClick={() => setEditingId(null)} className={ghostBtn}>
                            Cancel
                          </button>
                          <button
                            type="button"
                            onClick={() => void whileSaving(saveEdit)}
                            disabled={saving || !editText.trim()}
                            className={primaryBtn}
                          >
                            Save
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div className="flex flex-col sm:flex-row sm:items-start gap-1 sm:gap-3">
                        <div className="flex items-start gap-3 flex-1 min-w-0">
                        <span className="text-[11px] text-zinc-500 font-mono mt-0.5 w-4 shrink-0 text-right">{i + 1}</span>
                        <p
                          className={`flex-1 min-w-0 text-sm leading-relaxed break-words ${
                            !r.enabled
                              ? 'text-zinc-500 line-through decoration-zinc-600'
                              : r.conflict && !r.use_anyway
                                ? 'text-zinc-400'
                                : 'text-zinc-100'
                          }`}
                        >
                          {r.text}
                          {r.enabled && r.conflict && !r.use_anyway && (
                            <span className="ml-2 align-middle inline-flex items-center text-[10px] font-medium uppercase tracking-wider text-amber-300 bg-amber-500/10 border border-amber-500/20 rounded-full px-2 py-0.5">
                              Paused
                            </span>
                          )}
                        </p>
                        </div>
                        <div className="flex items-center justify-end gap-0.5 shrink-0 sm:-mt-1 -mb-1 sm:mb-0">
                          <button
                            type="button"
                            className={iconBtn}
                            data-tip="Edit rule"
                            aria-label="Edit rule"
                            onClick={() => {
                              setEditingId(r.id);
                              setEditText(r.text);
                            }}
                          >
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            className={`${iconBtn} hover:text-rose-300`}
                            data-tip="Delete rule"
                            aria-label="Delete rule"
                            onClick={() => void remove(r.id)}
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                          <div className="ml-1 flex" data-tip={r.enabled ? 'Turn off' : 'Turn on'}>
                            <Switch
                              checked={r.enabled}
                              onChange={(v) => toggle(r.id, v)}
                              label={r.enabled ? 'Turn this rule off' : 'Turn this rule on'}
                              disabled={saving}
                            />
                          </div>
                        </div>
                      </div>
                    )}
                    {editingId !== r.id &&
                      (c?.status === 'checking' ? (
                        <CheckNote check={c} onDismiss={() => undefined} />
                      ) : r.conflict ? (
                        <ConflictNote
                          rule={r}
                          busy={saving}
                          onCheckAgain={() => void check(r)}
                          onUseAnyway={(v) => void useAnyway(r.id, v)}
                        />
                      ) : (
                        c && <CheckNote check={c} onDismiss={() => setChecks((x) => omit(x, r.id))} />
                      ))}
                  </li>
                );
              })}
            </ul>
            <OverlayScrollbar keep="knowledge.rules" />
            <HoverTips within={listRef} />
            </div>
          )}

          {rules.length === 0 && (
            <div className="space-y-2">
              <div className="text-[11px] uppercase tracking-wider text-zinc-500">Examples, tap to add</div>
              <div className="flex flex-wrap gap-2">
                {EXAMPLES.map((ex) => (
                  <button
                    key={ex}
                    type="button"
                    onClick={() => void add(ex)}
                    disabled={saving}
                    className="text-left text-xs text-zinc-300 bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.08] rounded-xl px-3 py-2 disabled:opacity-50"
                  >
                    <Plus className="w-3 h-3 inline -mt-0.5 mr-1 text-zinc-500" />
                    {ex}
                  </button>
                ))}
              </div>
            </div>
          )}

          {!full && (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void whileSaving(() => add(draft));
              }}
              className="flex flex-col sm:flex-row gap-2"
            >
              <textarea aria-label="New rule"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                maxLength={MAX_RULE}
                rows={2}
                placeholder="Add a rule, e.g. “Always reply in Hinglish if the customer does.”"
                className={`${input} resize-none overflow-hidden leading-relaxed min-h-[64px]`}
                ref={(el) => {
                  if (!el) return;
                  el.style.height = 'auto';
                  el.style.height = `${Math.max(64, el.scrollHeight + 2)}px`;
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    void whileSaving(() => add(draft));
                  }
                }}
              />
              <button disabled={saving || !draft.trim()} className={`${primaryBtn} shrink-0 sm:self-end`}>
                {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Plus className="w-4 h-4" />}
                Add rule
              </button>
            </form>
          )}
          {full && <p className="text-xs text-zinc-500">You’ve reached {maxRules} rules. Delete one to add another.</p>}
        </>
      )}
          </div>
        </div>
      </div>
    </section>
  );
}

function CheckNote({ check, onDismiss }: { check: RuleCheck; onDismiss: () => void }) {
  if (check.status === 'checking') {
    return (
      <div className="mt-2 ml-7 text-[11px] text-zinc-500 flex items-center gap-1.5">
        <Loader2 className="w-3 h-3 animate-spin" /> Checking it against your knowledge…
      </div>
    );
  }
  if (check.status === 'ok') {
    return (
      <div className="mt-2 ml-7 text-[11px] text-emerald-400 flex items-center gap-1.5">
        <Check className="w-3 h-3" /> No clash with your knowledge
      </div>
    );
  }
  // no_ai / error: say it briefly, the rule is saved either way.
  return (
    <div className="mt-2 ml-7 text-[11px] text-zinc-500 flex items-center gap-1.5">
      <span>
        {check.status === 'ai_off'
          ? 'Saved. It will be used when AI is on in the chatbot.'
          : check.status === 'no_ai'
          ? 'Saved. Checking for clashes needs a Gemini key on the server.'
          : 'Saved, but couldn’t check it against your knowledge right now.'}
      </span>
      <button type="button" onClick={onDismiss} aria-label="Dismiss" className="hover:text-zinc-300">
        <X className="w-3 h-3" />
      </button>
    </div>
  );
}

function ConflictNote({
  rule,
  busy,
  onCheckAgain,
  onUseAnyway,
}: {
  rule: Rule;
  busy: boolean;
  onCheckAgain: () => void;
  onUseAnyway: (value: boolean) => void;
}) {
  const link = 'text-amber-200 hover:text-white underline-offset-2 hover:underline disabled:opacity-50';
  return (
    <div className="mt-2.5 ml-7 text-xs text-amber-200 bg-amber-950/30 border border-amber-800/50 rounded-lg p-2.5 flex gap-2">
      <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5 text-amber-400" />
      <div className="flex-1 min-w-0 space-y-1.5">
        <p className="leading-relaxed">{rule.conflict}</p>
        {rule.conflict_source && <p className="text-amber-300/70">Your knowledge: {rule.conflict_source}</p>}
        <p className="text-amber-300/70 leading-relaxed">
          {rule.use_anyway
            ? 'You chose to use this rule anyway, so the bot follows it.'
            : 'The bot skips this rule until it’s fixed. Edit the rule, or correct your knowledge and check again.'}
        </p>
        <div className="flex flex-wrap gap-x-4 gap-y-1 pt-0.5">
          <button type="button" onClick={onCheckAgain} disabled={busy} className={link}>
            Check again
          </button>
          <button type="button" onClick={() => onUseAnyway(!rule.use_anyway)} disabled={busy} className={link}>
            {rule.use_anyway ? 'Pause it again' : 'Use anyway'}
          </button>
        </div>
      </div>
    </div>
  );
}

function omit<T>(obj: Record<string, T>, key: string): Record<string, T> {
  const next = { ...obj };
  delete next[key];
  return next;
}

/* ------------------------------------------------------------------------------------------- */

type Filter = 'all' | 'answered' | 'handoff';

const answered = (r: BatchResult) => r.kind === 'answer' || r.kind === 'greeting';

export function BatchTestCard({ projectId }: { projectId: number }) {
  const ai = useAi();
  const [kept] = useState(() => readWork<string>(workKey('test-list', projectId)));
  const [text, setText] = useState(kept ?? '');
  const saved = useRef<string | null>(null); // the list as the server has it; null: not loaded yet
  useKeepOnLeave<string>(workKey('test-list', projectId), () =>
    text.trim() && text !== saved.current && (saved.current !== null || kept !== null) ? text : null,
  );
  const [maxQuestions, setMaxQuestions] = useState(30);
  const [run, setRun] = useState<BatchRun | null>(null);
  const [expanded, setExpanded] = useKeptState('knowledge.batchOpen', false);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [addingMisses, setAddingMisses] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  /** Questions already tested on this visit, so "Add unanswered" moves on to the next ones. */
  const tested = useRef(new Set<string>());
  const timer = useRef<number | null>(null);

  const questions = text
    .split('\n')
    .map((q) => q.trim())
    .filter(Boolean);
  const unique = Array.from(new Map(questions.map((q) => [q.toLowerCase().replace(/\s+/g, ' '), q])).values());
  const tooMany = unique.length > maxQuestions;

  const poll = useCallback(async () => {
    const res = await api('/api/knowledge/batch-test');
    if (!res.ok) {
      timer.current = window.setTimeout(() => void poll(), 5000); // a short break: keep following
      return;
    }
    const data: { run: BatchRun | null } = await res.json();
    setRun(data.run);
    data.run?.results.forEach((r) => tested.current.add(r.question.toLowerCase()));
    if (data.run?.state === 'running') timer.current = window.setTimeout(() => void poll(), 2000);
  }, []);

  useEffect(() => {
    void (async () => {
      const res = await api('/api/knowledge/guidance');
      if (res.ok) {
        const data = await res.json();
        saved.current = (data.test_questions ?? []).join('\n');
        if (kept === null) setText(saved.current ?? '');
        setMaxQuestions(data.max_questions ?? 30);
      }
    })();
    void poll();
    return () => {
      if (timer.current) window.clearTimeout(timer.current);
    };
  }, [poll, kept]);

  const start = async () => {
    if (!unique.length || tooMany) return;
    setStarting(true);
    setError(null);
    setNote(null);
    setFilter('all');
    const res = await api('/api/knowledge/batch-test', { method: 'POST', ...jsonBody({ questions: unique }) });
    setStarting(false);
    if (!res.ok) {
      setError(await errorText(res));
      return;
    }
    saved.current = text;
    setRun((await res.json()).run);
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => void poll(), 1500);
  };

  const stop = async () => {
    if (timer.current) window.clearTimeout(timer.current);
    const res = await api('/api/knowledge/batch-test/stop', { method: 'POST' });
    if (res.ok) setRun((await res.json()).run);
    else {
      setError(await errorText(res));
      void poll();
    }
  };

  /** Fill in the questions the bot couldn't answer recently, as many as one test can take. */
  const addUnanswered = async () => {
    setAddingMisses(true);
    setError(null);
    setNote(null);
    const res = await api('/api/knowledge/misses/groups?limit=1000');
    setAddingMisses(false);
    if (!res.ok) {
      setError(await errorText(res));
      return;
    }
    const groups: { question: string }[] = await res.json();
    const have = new Set(unique.map((q) => q.toLowerCase()));
    const extra = groups
      .map((g) => g.question)
      .filter((q) => !have.has(q.toLowerCase()) && !tested.current.has(q.toLowerCase()));
    if (!extra.length) {
      setError('No new unanswered questions to add.');
      return;
    }
    // A list that was just tested makes room for the next questions; one that wasn't stays.
    const keep = unique.every((q) => tested.current.has(q.toLowerCase())) ? [] : unique;
    const added = extra.slice(0, Math.max(0, maxQuestions - keep.length));
    if (!added.length) {
      setError(`The list is full (${maxQuestions}). Run this test first, or remove some questions.`);
      return;
    }
    setText([...keep, ...added].join('\n'));
    const left = extra.length - added.length;
    if (left) setNote(`Added ${added.length}. ${left} more left: run this test, then add again.`);
  };

  const running = run?.state === 'running';
  const results = run?.results ?? [];
  const okCount = results.filter(answered).length;
  const handoffCount = results.filter((r) => r.kind === 'handoff').length;
  const otherCount = results.length - okCount - handoffCount;
  const shown = results.filter((r) =>
    filter === 'all' ? true : filter === 'answered' ? answered(r) : !answered(r),
  );
  const remaining = running ? (run?.total ?? 0) - results.length : 0;
  const isOpen = expanded || running || Boolean(error);

  return (
    <section className={card}>
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <div className="w-9 h-9 shrink-0 rounded-xl bg-sky-500/15 text-sky-300 flex items-center justify-center">
            <ListChecks className="w-[18px] h-[18px]" />
          </div>
          <div className="flex items-center gap-1.5 min-w-0">
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              aria-expanded={isOpen}
              className="flex items-center gap-1.5 text-[15px] font-semibold tracking-[-0.015em] text-white min-w-0 text-left group"
            >
              <span className="truncate" aria-live="polite">
                Test many questions{unique.length > 0 && ` (${unique.length})`}
              </span>
              <span className="w-6 h-6 rounded-full bg-white/[0.06] group-hover:bg-white/[0.12] flex items-center justify-center shrink-0 transition-colors">
                <ChevronDown
                  className={`w-3.5 h-3.5 text-zinc-300 transition-transform duration-200 motion-reduce:transition-none ${isOpen ? 'rotate-180' : ''}`}
                  aria-hidden="true"
                />
              </span>
            </button>
            <InfoTip text="Paste questions customers ask, one per line, and see how the bot answers each. Nothing is sent to customers." />
          </div>
        </div>
        {running && (
          <span className="inline-flex items-center gap-1.5 text-[11px] text-sky-300 shrink-0">
            <Loader2 className="w-3 h-3 animate-spin" /> Running
          </span>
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
        <div className="text-xs text-rose-300 bg-rose-950/40 border border-rose-900/50 p-2.5 rounded-lg flex justify-between gap-3">
          <span>{error}</span>
          <button onClick={() => setError(null)} aria-label="Dismiss">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      <div className="space-y-2">
        <textarea aria-label="Questions to test, one per line"
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={6}
          disabled={running}
          placeholder={'Is delivery free?\nHow do I return an item?\nDo you sell gift cards?'}
          className={`${input} resize-y font-[inherit] leading-relaxed disabled:opacity-60`}
        />
        {note && (
          <p role="status" className="text-xs text-zinc-400">
            {note}
          </p>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-3 text-[11px]">
            <span className={tooMany ? 'text-rose-300' : 'text-zinc-500'}>
              {unique.length}/{maxQuestions} questions
              {tooMany && ' · remove some to run'}
            </span>
            {!running && (
              <button
                type="button"
                onClick={() => void addUnanswered()}
                disabled={addingMisses}
                className="text-sky-400 hover:text-sky-300 disabled:opacity-50 max-md:min-h-[36px]"
              >
                + Add unanswered questions
              </button>
            )}
          </div>
          {running ? (
            <button type="button" onClick={() => void stop()} className={ghostBtn}>
              <Square className="w-3.5 h-3.5" /> Stop
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void start()}
              disabled={starting || !unique.length || tooMany}
              className={primaryBtn}
            >
              {starting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Play className="w-4 h-4" />}
              Run test
            </button>
          )}
        </div>
      </div>

      {run && (
        <div className="space-y-3 pt-1">
          {running && (
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs text-zinc-400">
                <span className="flex items-center gap-1.5">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  Testing {Math.min(results.length + 1, run.total)} of {run.total}…
                </span>
                <span className="text-zinc-500">{ai.chatbot ? `about ${Math.max(5, remaining * 5)}s left` : 'a few seconds left'}</span>
              </div>
              <div className="h-1.5 rounded-full bg-white/[0.06] overflow-hidden">
                <div
                  className="h-full bg-sky-400 rounded-full transition-[width] duration-500"
                  style={{ width: `${(results.length / Math.max(1, run.total)) * 100}%` }}
                />
              </div>
            </div>
          )}

          {results.length > 0 && (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <FilterChip active={filter === 'all'} onClick={() => setFilter('all')}>
                  All {results.length}
                </FilterChip>
                <FilterChip active={filter === 'answered'} onClick={() => setFilter('answered')} tone="emerald">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Answered {okCount}
                </FilterChip>
                <FilterChip active={filter === 'handoff'} onClick={() => setFilter('handoff')} tone="amber">
                  <Hand className="w-3.5 h-3.5" /> Not answered {handoffCount + otherCount}
                </FilterChip>
                {run.state === 'stopped' && (
                  <span className="text-[11px] text-zinc-500">Stopped after {results.length} of {run.total}</span>
                )}
              </div>

              {/* A filter starts at its own top. */}
              <div key={filter} className="max-h-[420px] overflow-y-auto no-scrollbar relative -mr-3 pr-3">
                <ul className="space-y-2">
                  {shown.map((r, i) => (
                    <ResultRow key={`${r.question}-${i}`} result={r} />
                  ))}
                  {shown.length === 0 && <li className="text-xs text-zinc-500 py-2">Nothing here.</li>}
                </ul>
                <OverlayScrollbar keep="knowledge.batch" />
              </div>
              {run.state === 'done' && handoffCount > 0 && (
                <p className="text-[11px] text-zinc-500 leading-relaxed">
                  “Not answered” means the bot would hand the chat to your team. Add the missing answers as Q&amp;A on
                  the left, then run the test again.
                </p>
              )}
            </>
          )}
        </div>
      )}
          </div>
        </div>
      </div>
    </section>
  );
}

function FilterChip({
  active,
  onClick,
  tone,
  children,
}: {
  active: boolean;
  onClick: () => void;
  tone?: 'emerald' | 'amber';
  children: React.ReactNode;
}) {
  const color = tone === 'emerald' ? 'text-emerald-300' : tone === 'amber' ? 'text-amber-300' : 'text-zinc-200';
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={`inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-full border transition-colors ${color} ${
        active ? 'bg-white/[0.1] border-white/[0.16]' : 'bg-transparent border-white/[0.06] hover:bg-white/[0.05]'
      }`}
    >
      {children}
    </button>
  );
}

const RESULT_LABEL: Record<string, string> = {
  qa: 'Answered from your knowledge',
  ai: 'Answered from your knowledge, worded by AI',
  greeting: 'A polite reply. No knowledge needed.',
  handoff: 'Handed to your team',
  none: 'Bot would stay silent',
};

function ResultRow({ result }: { result: BatchResult }) {
  const [open, setOpen] = useState(false);
  const ok = answered(result);
  const icon = ok ? (
    <CheckCircle2 className="w-4 h-4 text-emerald-400" />
  ) : result.kind === 'handoff' ? (
    <Hand className="w-4 h-4 text-amber-400" />
  ) : (
    <CircleSlash className="w-4 h-4 text-zinc-500" />
  );
  const label =
    result.kind === 'error' ? 'Couldn’t test this one' : RESULT_LABEL[result.source] ?? RESULT_LABEL[result.kind] ?? result.kind;
  return (
    <li className="rounded-xl bg-black/20 border border-white/[0.06]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full text-left p-3 flex items-start gap-2.5"
      >
        <span className="mt-0.5 shrink-0">{icon}</span>
        <span className="flex-1 min-w-0">
          <span className="block text-sm font-medium text-white break-words">{result.question}</span>
          {!open && result.text && ok && (
            <span className="block text-xs text-zinc-400 mt-1 line-clamp-2 break-words">
              {result.text.replace(/\*\*/g, '').replace(/^\s*[*-]\s+/gm, '• ').replace(/\[(\d+)\]/g, '')}
            </span>
          )}
          <span className={`block text-[11px] mt-1 ${ok ? 'text-zinc-500' : 'text-amber-300/80'}`}>{label}</span>
        </span>
      </button>
      {open && (
        <div className="px-3 pb-3 pl-[38px] space-y-2">
          {result.text ? (
            <div className="bg-[#141416] border border-white/[0.06] rounded-xl p-3 text-sm text-white">
              <FormattedText text={result.text.replace(/\s?\[(\d+)\]/g, '')} />
            </div>
          ) : (
            <div className="text-xs text-zinc-500">(no reply)</div>
          )}
          {result.sources.length > 0 && (
            <div className="text-[11px] text-zinc-500">From: {result.sources.join(' · ')}</div>
          )}
        </div>
      )}
    </li>
  );
}
