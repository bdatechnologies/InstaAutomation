import { useCallback, useEffect, useRef, useState } from 'react';
import { useFileDrop } from '../fileDrop';
import { useKeptState } from '../reloadMemory';
import { readWork, useKeepOnLeave, workKey } from '../keptWork';
import { PageShapes } from './Skeleton';
import { ListBlocks } from './ListBlocks';
import { Check, ChevronDown, ClipboardPaste, Clock, FileText, Globe, LayoutTemplate, Loader2, Lock, MessageCircleQuestion, Pencil, Plus, RefreshCw, Search, ThumbsDown, ThumbsUp, Trash2, Upload, Users, X } from 'lucide-react';
import { useAi } from '../aiSwitches';
import { jsonBody, problemText as errorText, tryApi as api, type ProjectDetail } from '../api';
import { parseQaBulk, type ParsedQA } from '../utils/parseQaBulk';
import { EmptyState } from './EmptyState';
import { KnowledgeTemplates, type KeptAnswers } from './KnowledgeTemplates';
import { UnansweredQuestions } from './UnansweredQuestions';
import { BatchTestCard, BotRulesCard } from './BotGuidance';
import { FormattedText } from './FormattedText';
import { InfoTip } from './SettingsUi';
import { PageTour, TourButton, useTour, type TourStep } from './PageTour';
import { ConfirmDialog } from './ConfirmDialog';
import { Toast } from './Toast';
import { Unfold } from './Unfold';
import { HoverTips } from './HoverTips';
import OverlayScrollbar from './OverlayScrollbar';
import { SearchHints } from './SearchHints';
import { searchQas } from '../utils/searchQas';

interface QA {
  id: number;
  question: string;
  alt_questions: string[];
  answer: string;
  audience: Audience;
  indexed: boolean;
  updated_at_ms: number;
  uses?: number;
  solved?: number;
  not_solved?: number;
  last_used_at_ms?: number;
  stale?: number;
}

type Audience = 'everyone' | 'signed_in' | 'team';

const AUDIENCES: { value: Audience; label: string; hint: string }[] = [
  { value: 'everyone', label: 'Everyone', hint: 'The bot can tell anyone.' },
  { value: 'signed_in', label: 'Signed-in customers', hint: 'Only customers your website has signed in.' },
  { value: 'team', label: 'Team only', hint: 'Never sent to customers. Used in reply drafts for your team.' },
];

/** Rated often enough, and customers said "not solved" at least 3 times in 10. */
const isUnhelpful = (q: QA) => {
  const rated = (q.solved ?? 0) + (q.not_solved ?? 0);
  return rated >= 3 && (q.not_solved ?? 0) / rated >= 0.3;
};
const unhappyShare = (q: QA) => {
  const rated = (q.solved ?? 0) + (q.not_solved ?? 0);
  return rated ? (q.not_solved ?? 0) / rated : 0;
};

interface Doc {
  id: number;
  filename: string;
  source_url: string | null;
  status: 'processing' | 'ready' | 'failed';
  chunk_count: number;
  error: string | null;
  last_synced_at_ms: number | null;
  whole_site?: boolean;
  pages?: SitePage[];
  skipped_pages?: string[];
}

interface SitePage {
  id: number;
  title: string;
  url: string;
  status: 'processing' | 'ready' | 'failed';
  chunk_count: number;
  error: string | null;
}

/** A whole-site link is busy while it or any of its pages is still being read. */
/** The files the bot can read (app/services/bot/file_text.py). */
const FILE_TYPES = '.pdf,.docx,.xlsx,.pptx,.csv,.txt,.md,.html,.htm';
const MAX_AT_ONCE = 20;

/** Why the bot can't read this file, or null. The server checks the same again. */
function wontRead(file: File): string | null {
  const ending = /\.[^.]+$/.exec(file.name.toLowerCase())?.[0] ?? '';
  if (/^\.(doc|xls|ppt)$/.test(ending)) return `it’s an old Office file. Save it as ${ending}x first.`;
  if (!FILE_TYPES.split(',').includes(ending)) return 'use a PDF, Word, Excel, PowerPoint, CSV, text or web page file.';
  if (!file.size) return 'the file is empty.';
  return file.size > 10 * 1024 * 1024 ? 'it’s bigger than 10 MB.' : null;
}

/** Its own component, so dragging never redraws the page. */
function DropDocuments({ onFiles }: { onFiles: (files: File[], folders: number) => void }) {
  return useFileDrop('knowledge', onFiles) ? <Toast text="Drop to add to your documents" /> : null;
}

const siteBusy = (d: Doc) => d.status === 'processing' || (d.pages ?? []).some((p) => p.status === 'processing');

interface TestResult {
  kind: string;
  source?: string;
  text: string;
  score: number;
  matches: { kind: string; question: string | null; text: string; score: number }[];
}

const card = 'bg-white/[0.04] border border-white/[0.03] rounded-[22px] p-5 space-y-4';
const input =
  'w-full min-h-[44px] md:min-h-0 bg-black/20 border border-white/[0.08] rounded-xl px-3 py-2 text-base md:text-sm text-white placeholder-zinc-500 focus:outline-none focus:border-white/[0.2]';
const primaryBtn =
  'inline-flex items-center gap-2 min-h-[44px] md:min-h-0 bg-white hover:bg-zinc-200 text-[#0a0a0a] font-medium text-sm px-5 py-2 rounded-full disabled:opacity-50';
const iconBtn =
  'p-2 rounded-full text-zinc-400 hover:text-white hover:bg-white/[0.13] active:bg-white/[0.18] transition-colors duration-150';

const KNOWLEDGE_TOUR: TourStep[] = [
  {
    title: 'This is what your bot knows',
    body: 'Your chatbot answers customers only from what you add on this page (plus your published Help Center articles). If it can\'t find an answer, it hands the chat to your team instead of guessing. Here is a 1-minute tour.',
  },
  {
    target: 'qa',
    title: 'Questions & answers',
    body: 'The quickest way to teach the bot. Add a question and the exact answer you want. When a customer asks something similar, the bot replies with your answer. Templates gives you common questions to fill in, and Bulk paste adds many at once.',
  },
  {
    target: 'docs',
    title: 'Documents & URLs',
    body: 'Upload a PDF or Word file, or add a link to your website or docs. The bot reads them and answers in its own words. When you change the page or file, click Sync now or Update file.',
  },
  {
    target: 'unanswered',
    title: 'Unanswered questions',
    body: 'Questions the bot couldn\'t answer and passed to your team, most-asked first. Answer one once and the bot knows it next time. Checking this every few days is the best way to make the bot smarter.',
  },
  {
    target: 'test',
    title: 'Test the bot',
    body: 'Ask a question the way a customer would. You see the reply and where it came from. Nothing is sent to anyone, so test as much as you like.',
  },
  {
    target: 'rules',
    title: 'Bot rules',
    body: 'Tell the bot how to behave, like briefing a new teammate: its tone, topics to avoid, when to hand over to a person. Prices and other facts still come only from your knowledge.',
  },
  {
    target: 'batch',
    title: 'Test many questions',
    body: 'Paste a list of real customer questions, one per line, to check all the answers at once.',
  },
  {
    target: 'tour-button',
    title: 'Need this again?',
    body: 'Click "Take a tour" any time to replay this guide.',
  },
];

const SOURCE_LABEL: Record<string, string> = {
  qa: 'Answered from your knowledge',
  ai: 'Answered from your knowledge, worded by AI',
  greeting: 'A polite reply. No knowledge needed.',
  handoff: 'Not in your knowledge. This would go to your team.',
  none: 'Your knowledge is empty, so this would go to your team.',
};

const SEARCH_HINTS = ['Questions', 'Other wordings', 'Answers'];
/** Short, so they fit on a phone. */
const TEST_HINTS = ['Ask like a customer…', 'Is delivery free?', 'What are your hours?', 'Can I get a refund?', 'Do you offer discounts?'];
const TEST_AGAIN = ['Ask another question…'];
/** A shorter list is seen at a glance. */
const SEARCH_FROM = 6;

const qaId = (qa: { id: number }) => qa.id;
const docId = (d: { id: number }) => d.id;

interface KeptQa {
  editingId?: number | 'new' | null;
  question?: string;
  alts?: string;
  answer?: string;
  audience?: Audience;
  seenMs?: number | null;
  opened?: string;
  bulkText?: string;
  bulkItems?: ParsedQA[];
}
const qaForm = (question: string, alts: string, answer: string, audience: Audience) =>
  JSON.stringify([question.trim(), alts.trim(), answer.trim(), audience]);

export function KnowledgePage({
  projectId,
  onOpenHelpArticle,
}: {
  projectId: number;
  /** Admins only: opens a help article (e.g. one started from an unanswered question). */
  onOpenHelpArticle?: (articleId: number) => void;
}) {
  const ai = useAi();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [templatesOpen, setTemplatesOpen] = useState(() => readWork<KeptAnswers>(workKey('template', projectId))?.open ?? false);
  const [qasExpanded, setQasExpanded] = useKeptState('knowledge.open', false);
  const [docsExpanded, setDocsExpanded] = useKeptState('knowledge.docsOpen', false);
  const [qas, setQas] = useState<QA[]>([]);
  const tour = useTour('knowledge', project != null);
  const [docs, setDocs] = useState<Doc[]>([]);
  const [error, setError] = useState<string | null>(null);

  // Half-typed Q&As that weren't saved when the page was left are there on coming back.
  const [kept] = useState(() => readWork<KeptQa>(workKey('qa', projectId)));
  const [editingId, setEditingId] = useState<number | 'new' | null>(kept?.editingId ?? null);
  const [question, setQuestion] = useState(kept?.question ?? '');
  const [alts, setAlts] = useState(kept?.alts ?? '');
  const [answer, setAnswer] = useState(kept?.answer ?? '');
  const [audience, setAudience] = useState<Audience>(kept?.audience ?? 'everyone');
  const [stillHere, setStillHere] = useState(kept !== null);
  /** The form as it was opened. */
  const opened = useRef(kept?.opened ?? '');
  const [qaFilter, setQaFilter] = useKeptState<'all' | 'unhelpful' | 'stale'>('knowledge.filter', 'all');
  const [qaSearch, setQaSearch] = useState('');
  const qaListRef = useRef<HTMLDivElement>(null);
  const searchFor = (typed: string) => {
    setQaSearch(typed);
    if (typed.trim()) setQasExpanded(true); // a closed list would hide what was found
    qaListRef.current?.scrollTo({ top: 0 }); // the best matches are at the top
  };
  const [confirmDel, setConfirmDel] = useState<{ kind: 'qa'; qa: QA } | { kind: 'doc'; doc: Doc } | null>(null);
  const [pageBusy, setPageBusy] = useState<string | null>(null);

  /** When the Q&A being edited was last saved, as this screen knew it. */
  const [seenMs, setSeenMs] = useState<number | null>(kept?.seenMs ?? null);
  const [saving, setSaving] = useState(false);

  const [bulkOpen, setBulkOpen] = useState(Boolean(kept?.bulkText));
  const [bulkText, setBulkText] = useState(kept?.bulkText ?? '');
  const [bulkItems, setBulkItems] = useState<ParsedQA[]>(kept?.bulkItems ?? []);
  const [bulkSaving, setBulkSaving] = useState(false);
  const whileSaving = useKeepOnLeave<KeptQa>(workKey('qa', projectId), () => {
    const typing = editingId !== null && qaForm(question, alts, answer, audience) !== opened.current;
    const pasting = bulkOpen && Boolean(bulkText.trim());
    if (!typing && !pasting) return null;
    return {
      ...(typing ? { editingId, question, alts, answer, audience, seenMs, opened: opened.current } : {}),
      ...(pasting ? { bulkText, bulkItems } : {}),
    };
  });

  const [testQuestion, setTestQuestion] = useState('');
  const [testing, setTesting] = useState(false);
  /** The test conversation, so a follow-up ("how do I set that up?") can be tested too. */
  const [turns, setTurns] = useState<{ question: string; result: TestResult }[]>([]);
  const [notice, setNotice] = useState<string | null>(null);

  /** How far it is, while files are being added. */
  const [uploading, setUploading] = useState<string | null>(null);
  const [addedNote, setAddedNote] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [urlInput, setUrlInput] = useState('');
  const [addingUrl, setAddingUrl] = useState(false);
  const [wholeSite, setWholeSite] = useState(true);
  const [openSites, setOpenSites] = useState<Set<number>>(new Set());
  const docsRef = useRef<HTMLElement>(null);
  const qaRef = useRef<HTMLElement>(null);

  // The cards show together, once each knows its size: one by one they pushed each other down.
  const [rulesIn, setRulesIn] = useState(false);
  const [missesIn, setMissesIn] = useState(false);
  const [waitedEnough, setWaitedEnough] = useState(false);
  useEffect(() => {
    const t = window.setTimeout(() => setWaitedEnough(true), 4000);
    return () => window.clearTimeout(t);
  }, []);
  const rulesReady = useCallback(() => setRulesIn(true), []);
  const missesReady = useCallback(() => setMissesIn(true), []);

  const load = useCallback(async () => {
    try {
      const res = await Promise.all([
        api(`/api/projects/${projectId}`),
        api('/api/knowledge/qa'),
        api('/api/knowledge/docs'),
      ]);
      if (res.some((r) => !r.ok)) throw new Error('load');
      const [p, q, d] = await Promise.all(res.map((r) => r.json()));
      setProject(p);
      // Keep what's on screen if the server sent something unexpected.
      if (Array.isArray(q)) setQas(q);
      if (Array.isArray(d)) setDocs(d);
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  // Poll while documents are being processed or Q&As are being indexed: every 3s at first,
  // every 15s after 2 minutes, and not after 35 (the server gives up on a job by then).
  const busy = docs.some(siteBusy) || qas.some((q) => !q.indexed);
  useEffect(() => {
    if (!busy) return;
    const since = Date.now();
    let tick = 0;
    const t = setInterval(() => {
      const age = Date.now() - since;
      tick += 1;
      if (age > 35 * 60_000) return clearInterval(t);
      if (age > 2 * 60_000 && tick % 5 !== 0) return;
      void load();
    }, 3000);
    return () => clearInterval(t);
  }, [busy, load]);

  const openEditor = (qa: QA | null, prefillQuestion = '') => {
    setStillHere(false);
    setBulkOpen(false);
    setEditingId(qa ? qa.id : 'new');
    setQuestion(qa?.question ?? prefillQuestion);
    setAlts(qa?.alt_questions.join('\n') ?? '');
    setAnswer(qa?.answer ?? '');
    setAudience(qa?.audience ?? 'everyone');
    setSeenMs(qa?.updated_at_ms ?? null);
    opened.current = qaForm(qa?.question ?? prefillQuestion, qa?.alt_questions.join('\n') ?? '', qa?.answer ?? '', qa?.audience ?? 'everyone');
  };

  const [askDiscard, setAskDiscard] = useState<QA | null>(null);
  /** Opens a Q&A from the list, asking first if something else is half written. */
  const editQa = (qa: QA) => {
    const typing = editingId !== null && qaForm(question, alts, answer, audience) !== opened.current;
    if (typing || (bulkOpen && bulkText.trim())) setAskDiscard(qa);
    else openEditor(qa);
  };

  const openBulk = (initialText = '') => {
    setStillHere(false);
    setEditingId(null);
    setBulkOpen(true);
    setBulkText(initialText);
    setBulkItems(initialText ? parseQaBulk(initialText) : []);
  };

  const handleBulkTextChange = (text: string) => {
    setBulkText(text);
    setBulkItems(parseQaBulk(text));
  };

  const handleQuestionPaste = (e: React.ClipboardEvent<HTMLInputElement>) => {
    if (editingId !== 'new') return;
    const pasted = e.clipboardData.getData('text');
    if (!pasted.includes('\n')) return;
    const parsed = parseQaBulk(pasted);
    if (
      parsed.length >= 2 ||
      (parsed.length === 1 && /^\s*(?:topics\s*:|-\s+(?:id|topic)|(?:Q|Question)\s*:|\[|\{)/im.test(pasted))
    ) {
      e.preventDefault();
      openBulk(pasted);
    }
  };

  const saveBulk = async (): Promise<boolean> => {
    setError(null);
    setNotice(null);
    setBulkSaving(true);
    let created = 0;
    const skipped: { question: string; same_answer: boolean }[] = [];
    for (let i = 0; i < bulkItems.length; i += 200) {
      const batch = bulkItems.slice(i, i + 200);
      const res = await api('/api/knowledge/qa/bulk', {
        method: 'POST',
        ...jsonBody({ items: batch }),
      });
      if (!res.ok) {
        setBulkSaving(false);
        setError(await errorText(res));
        void load();
        return false;
      }
      const done = await res.json();
      created += done.created;
      skipped.push(...(done.skipped ?? []));
    }
    if (!skipped.length) setNotice(`Added ${created.toLocaleString()} ${created === 1 ? 'Q&A' : 'Q&As'}.`);
    else {
      const differ = skipped.filter((s) => !s.same_answer);
      setNotice(
        `Added ${created}. Skipped ${skipped.length} already saved${
          differ.length
            ? `, ${differ.length} of them with a different answer (edit the saved one if yours is newer): ${differ
                .slice(0, 3)
                .map((s) => `“${s.question}”`)
                .join(', ')}${differ.length > 3 ? '…' : ''}`
            : ''
        }.`,
      );
    }
    setBulkSaving(false);
    setBulkOpen(false);
    setBulkText('');
    setBulkItems([]);
    void load();
    return true;
  };

  const saveQa = async (): Promise<boolean> => {
    setError(null);
    setSaving(true);
    const body = jsonBody({
      question,
      alt_questions: alts.split('\n').map((s) => s.trim()).filter(Boolean),
      answer,
      audience,
      seen_ms: seenMs,
    });
    const res =
      editingId === 'new'
        ? await api('/api/knowledge/qa', { method: 'POST', ...body })
        : await api(`/api/knowledge/qa/${editingId}`, { method: 'PATCH', ...body });
    setSaving(false);
    if (!res.ok) {
      setError(await errorText(res));
      void load(); // the list shows what a teammate changed; the form keeps this text
      return false;
    }
    if (editingId === 'new') setQaSearch(''); // the new one is there to see
    setEditingId(null);
    void load();
    return true;
  };

  const deleteQa = (qa: QA) => setConfirmDel({ kind: 'qa', qa });

  const doDeleteQa = async (qa: QA) => {
    setError(null);
    try {
      const res = await api(`/api/knowledge/qa/${qa.id}`, { method: 'DELETE' });
      if (!res.ok) setError(await errorText(res));
    } catch {
      setError("Couldn't reach the server. Check your connection and try again.");
    }
    await load();
  };

  /** One after the other. More can be dropped meanwhile: they join the line. */
  const queue = useRef<File[]>([]);
  const count = useRef({ total: 0, done: 0 });
  const problemsNow = useRef<string[]>([]); // one list, also for files dropped while others are added
  const projectNow = useRef(projectId);
  projectNow.current = projectId;
  const upload = async (picked: File[], folders = 0) => {
    if (!uploading) problemsNow.current = [];
    const problems = problemsNow.current;
    if (folders) problems.push('Folders can’t be added. Open the folder and pick the files in it.');
    const good = picked.filter((file) => {
      const why = wontRead(file);
      if (why) problems.push(`${file.name}: ${why}`);
      return !why;
    });
    if (good.length > MAX_AT_ONCE) {
      problems.unshift(`You can add ${MAX_AT_ONCE} files at a time. The first ${MAX_AT_ONCE} are being added.`);
      good.length = MAX_AT_ONCE;
    }
    const tell = () => {
      const more = problems.length - 5;
      setError(problems.length ? [...problems.slice(0, 5), ...(more > 0 ? [`And ${more} more.`] : [])].join('\n') : null);
    };
    tell();
    if (!good.length) return;
    queue.current.push(...good);
    count.current.total += good.length;
    if (uploading) {
      setUploading(`Adding ${count.current.done + 1} of ${count.current.total}…`);
      return;
    }
    const project = projectId; // files go here, also when another project is opened meanwhile
    let added = 0;
    for (let file = queue.current.shift(); file; file = queue.current.shift()) {
      const { done, total } = count.current;
      setUploading(total > 1 ? `Adding ${done + 1} of ${total}…` : 'Adding your file…');
      const form = new FormData();
      form.append('file', file);
      const res = await api('/api/knowledge/docs', {
        method: 'POST',
        body: form,
        headers: { 'X-Project-Id': String(project) },
      });
      if (res.ok) added += 1;
      else {
        const why = await errorText(res);
        problems.push(count.current.total > 1 && !why.includes(file.name) ? `${file.name}: ${why}` : why);
      }
      count.current.done += 1;
    }
    const several = count.current.total > 1;
    count.current = { total: 0, done: 0 };
    setUploading(null);
    if (projectNow.current !== project) return;
    if (problems.length) tell();
    if (several && added) {
      setAddedNote(`${added} ${added === 1 ? 'file' : 'files'} added`);
      window.setTimeout(() => setAddedNote(null), 4000);
    }
    await load();
  };
  // Leaving would drop the files still in line.
  useEffect(() => {
    if (!uploading) return;
    const ask = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', ask);
    return () => window.removeEventListener('beforeunload', ask);
  }, [uploading]);

  const toggleSite = (id: number) =>
    setOpenSites((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const deleteDoc = (doc: Doc) => setConfirmDel({ kind: 'doc', doc });

  const docName = (doc: Doc) =>
    doc.whole_site && doc.source_url ? doc.source_url.replace(/^https?:\/\//, '') : doc.filename;

  /** Untick a page of a whole-site link (the bot forgets it, re-syncs skip it), or tick it back. */
  const setPage = async (doc: Doc, url: string, include: boolean) => {
    setError(null);
    setPageBusy(url);
    try {
      const res = await api(`/api/knowledge/docs/${doc.id}/pages`, {
        method: 'POST',
        ...jsonBody({ url, include }),
      });
      if (!res.ok) setError(await errorText(res));
    } catch {
      setError("Couldn't reach the server. Check your connection and try again.");
    } finally {
      setPageBusy(null);
    }
    await load();
  };

  const doDeleteDoc = async (doc: Doc) => {
    setError(null);
    try {
      const res = await api(`/api/knowledge/docs/${doc.id}`, { method: 'DELETE' });
      if (!res.ok) setError(await errorText(res));
    } catch {
      setError("Couldn't reach the server. Check your connection and try again.");
    }
    await load();
  };

  const addUrl = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!urlInput.trim()) return;
    setError(null);
    setAddingUrl(true);
    let res: Response;
    try {
      res = await api('/api/knowledge/urls', {
        method: 'POST',
        ...jsonBody({ url: urlInput.trim(), whole_site: wholeSite }),
      });
    } catch {
      setError("Couldn't reach the server. Check your connection and try again.");
      return;
    } finally {
      setAddingUrl(false);
    }
    if (!res.ok) {
      setError(await errorText(res));
      return;
    }
    setUrlInput('');
    await load();
  };

  const syncDocNow = async (doc: Doc) => {
    setError(null);
    const res = await api(`/api/knowledge/docs/${doc.id}/sync`, { method: 'POST' });
    if (!res.ok) setError(await errorText(res));
    await load();
  };

  const replaceDoc = async (doc: Doc, file: File) => {
    setError(null);
    const form = new FormData();
    form.append('file', file);
    const res = await api(`/api/knowledge/docs/${doc.id}/replace`, { method: 'POST', body: form });
    if (!res.ok) setError(await errorText(res));
    await load();
  };

  const runTest = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!testQuestion.trim()) return;
    const asked = testQuestion.trim();
    const earlier = turns
      .flatMap((t) => [
        { role: 'lead', text: t.question },
        { role: 'bot', text: t.result.text.slice(0, 4000) }, // the most the server takes
      ])
      .slice(-10);
    setTesting(true);
    setError(null);
    try {
      const res = await api('/api/knowledge/test', { method: 'POST', ...jsonBody({ question: asked, earlier }) });
      if (res.ok) {
        const result: TestResult = await res.json();
        setTurns((prev) => [...prev, { question: asked, result }]);
        setTestQuestion('');
      } else setError(await errorText(res));
    } catch {
      setError("Couldn't reach the server. Check your connection and try again.");
    } finally {
      setTesting(false);
    }
  };

  const testResult = turns.length ? turns[turns.length - 1].result : null;
  const learning = qas.filter((q) => !q.indexed).length;

  const testAnswer = (r: TestResult) => (
    <div className="space-y-2">
      <div className="bg-[#141416] border border-white/[0.06] rounded-xl p-3 text-sm text-white">
        {r.text ? <FormattedText text={r.text} /> : <span className="text-zinc-500">(no reply)</span>}
      </div>
      <div className="text-[11px] text-zinc-400">
        {SOURCE_LABEL[r.source ?? r.kind] ?? r.kind}
      </div>
      {r.matches.length > 0 && (
        <details className="text-[11px] text-zinc-500">
          <summary className="cursor-pointer select-none">What it looked at</summary>
          <ul className="mt-1 space-y-1">
            {r.matches.map((m, i) => (
              <li key={i}>
                <span className="font-mono">{m.score.toFixed(2)}</span>{' '}
                {m.kind === 'qa' ? `Q&A: ${m.question}` : `Document: ${m.text.slice(0, 120)}…`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );

  const testCard = (
    <form onSubmit={runTest} className={`${card} @container`} data-tour="test">
      {/* One line, as tall as the Q&A card beside it. In a narrow card the question gets its own. */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2.5">
        <div className="flex items-center gap-1.5 min-h-[36px] shrink-0">
          <div className="text-[15px] font-semibold tracking-[-0.015em] text-white">Test the bot</div>
          <InfoTip
            text={
              ai.chatbot
                ? 'See what a customer would get. Nothing is sent to anyone.'
                : 'AI is off in the chatbot, so this answers only from your knowledge, like the real bot. Nothing is sent to anyone.'
            }
          />
        </div>
        <div className="flex items-center gap-2 w-full @sm:w-auto @sm:flex-1 @sm:min-w-0">
          <div className="relative flex-1 min-w-0">
          <input
            value={testQuestion}
            onChange={(e) => setTestQuestion(e.target.value)}
            aria-label="A question to test the bot with"
            maxLength={1000}
            className="w-full min-h-[36px] bg-black/20 border border-white/[0.08] rounded-full px-4 py-1.5 text-base md:text-sm text-white focus:outline-none focus:border-white/[0.2]"
          />
          {!testQuestion && (
            <SearchHints
              key={turns.length ? 'again' : 'first'}
              words={turns.length ? TEST_AGAIN : TEST_HINTS}
              className="left-[17px] right-3 text-base md:text-sm"
            />
          )}
          </div>
          <button
            disabled={testing}
            className="inline-flex items-center justify-center min-w-[60px] min-h-[36px] px-4 rounded-full bg-white hover:bg-zinc-200 text-[#0a0a0a] font-medium text-sm shrink-0 disabled:opacity-50"
          >
            {testing ? <Loader2 className="w-4 h-4 animate-spin" aria-label="Asking" /> : 'Ask'}
          </button>
        </div>
      </div>
      {testResult && (
        <div className="space-y-2">
          <div className="flex items-start justify-between gap-3">
            <div className="text-sm font-medium text-white break-words min-w-0">{turns[turns.length - 1].question}</div>
            <button
              type="button"
              onClick={() => setTurns([])}
              disabled={testing}
              className="text-xs px-3 py-1.5 -my-1 -mr-2 shrink-0 rounded-full text-zinc-300 hover:bg-white/[0.07] disabled:opacity-50"
            >
              Start over
            </button>
          </div>
          {testAnswer(testResult)}
        </div>
      )}
      {turns.length > 1 && (
        <div className="max-h-60 overflow-y-auto no-scrollbar space-y-3 border-t border-white/[0.06] pt-3">
          {turns.slice(0, -1).reverse().map((t, i) => (
            <div key={i} className="text-xs space-y-1">
              <div className="text-zinc-200 break-words">{t.question}</div>
              <div className="text-zinc-400 line-clamp-2 break-words">
                {t.result.text.replace(/\*\*/g, '').replace(/^\s*[*-]\s+/gm, '• ') || '(no reply)'}
              </div>
            </div>
          ))}
        </div>
      )}
    </form>
  );

  // Never before the Q&As and documents are here: "Q&A (0)" looked as if they were gone.
  const loaded = project !== null;
  const ready = (loaded || loadFailed) && ((rulesIn && missesIn) || waitedEnough);
  const isOpen = qasExpanded || typeof editingId === 'number';
  const unhelpfulCount = qas.filter(isUnhelpful).length;
  const staleCount = qas.filter((q) => q.stale).length;
  const filter = (qaFilter === 'unhelpful' && unhelpfulCount === 0) || (qaFilter === 'stale' && staleCount === 0) ? 'all' : qaFilter;
  const searching = qaSearch.trim() !== '';
  const hasSearch = qas.length >= SEARCH_FROM || searching;
  // In a narrow card the buttons keep only their icons, so the search fits beside them.
  const buttonWords = hasSearch ? 'hidden @min-[40rem]:inline' : 'hidden sm:inline';
  const shownQas = searchQas(
    filter === 'unhelpful'
      ? qas.filter(isUnhelpful).sort((a, b) => unhappyShare(b) - unhappyShare(a))
      : filter === 'stale'
        ? qas.filter((q) => q.stale)
        : qas,
    qaSearch,
  );

  return (
    <div className="space-y-4" data-files-here="knowledge">
      <DropDocuments onFiles={(files, folders) => void upload(files, folders)} />
      {uploading ? <Toast text={uploading} /> : addedNote && <Toast text={addedNote} />}
      <PageTour steps={KNOWLEDGE_TOUR} open={tour.open} onClose={tour.close} />
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="page-title text-white">
          Knowledge <span className="text-zinc-500 font-normal">· {project?.name}</span>
        </h2>
        {/* The project's name comes in before it. */}
        <div className={project === null && !loadFailed ? 'invisible' : ''}>
          <TourButton onClick={tour.start} />
        </div>
      </div>

      {loadFailed && (
        <div className="text-xs text-rose-300 bg-rose-950/40 border border-rose-900/50 p-2.5 rounded-lg flex justify-between gap-3">
          <span>{loaded ? "Couldn't load your knowledge. What you see may be out of date." : "Couldn't load your knowledge. It is still saved: check your internet and try again."}</span>
          <button onClick={() => void load()} className="font-medium underline underline-offset-2">
            Try again
          </button>
        </div>
      )}
      {/* Stays in view: Save and Upload can be far down the page. */}
      {error && (
        <div role="alert" className="sticky top-2 z-30 backdrop-blur-xl text-xs text-rose-300 bg-rose-950/40 border border-rose-900/50 p-2.5 rounded-lg flex justify-between gap-3">
          <span className="whitespace-pre-line [overflow-wrap:anywhere]">{error}</span>
          <button onClick={() => setError(null)} aria-label="Dismiss">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {notice && (
        <div role="status" className="sticky top-2 z-30 backdrop-blur-xl text-xs text-amber-300 bg-amber-950/30 border border-amber-900/50 p-2.5 rounded-lg flex justify-between gap-3">
          <span>{notice}</span>
          <button onClick={() => setNotice(null)} aria-label="Dismiss">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      <div className="relative">
      {!ready && (
        <div className="absolute inset-x-0 top-0">
          <PageShapes look="knowledge" label="Loading knowledge" />
        </div>
      )}
      <div className={`grid grid-cols-1 lg:grid-cols-2 gap-4 items-start ${ready ? '' : 'invisible'}`}>
        <div className="space-y-4">
      {templatesOpen && (
        <KnowledgeTemplates
          projectId={projectId}
          projectName={project?.name ?? 'your project'}
          existingQuestions={qas.map((q) => q.question)}
          onClose={() => setTemplatesOpen(false)}
          onAdded={load}
          onOpenBulkPaste={() => {
            setTemplatesOpen(false);
            openBulk();
          }}
        />
      )}
      <section ref={qaRef} className={`${card} @container`} data-tour="qa">
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2.5">
          {qas.length > 0 ? (
            <button
              type="button"
              onClick={() => setQasExpanded((v) => !v)}
              aria-expanded={qasExpanded}
              className="flex items-center gap-1.5 text-[15px] font-semibold tracking-[-0.015em] text-white min-w-0 text-left group"
            >
              <span className="truncate" aria-live="polite">
                Q&amp;A ({searching ? `${shownQas.length.toLocaleString()} of ${qas.length.toLocaleString()}` : qas.length.toLocaleString()})
              </span>
              <span className="w-6 h-6 rounded-full bg-white/[0.06] group-hover:bg-white/[0.12] flex items-center justify-center shrink-0 transition-colors">
                <ChevronDown
                  className={`w-3.5 h-3.5 text-zinc-300 transition-transform duration-200 ${qasExpanded ? 'rotate-180' : ''}`}
                />
              </span>
            </button>
          ) : (
            <div className="text-[15px] font-semibold tracking-[-0.015em] text-white min-w-0 truncate">Q&amp;A{loaded && ` (${qas.length})`}</div>
          )}
          {hasSearch && (
            /* Beside the buttons; only on a phone on a line of its own. */
            <div className="relative order-last w-full @sm:order-none @sm:w-auto @sm:min-w-0 @sm:flex-1 @sm:max-w-64 @sm:ml-auto">
              <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
              <input
                value={qaSearch}
                onChange={(e) => searchFor(e.target.value)}
                onKeyDown={(e) => e.key === 'Escape' && searchFor('')}
                spellCheck={false}
                aria-label="Search questions and answers"
                className="w-full min-h-[36px] bg-black/20 border border-white/[0.08] rounded-full pl-8 pr-9 py-1.5 text-base md:text-sm text-white focus:outline-none focus:border-white/[0.2]"
              />
              {!qaSearch && <SearchHints words={SEARCH_HINTS} className="left-[33px] text-base md:text-sm" />}
              {qaSearch && (
                <button
                  type="button"
                  onClick={() => searchFor('')}
                  aria-label="Clear search"
                  className="absolute right-1 top-1/2 -translate-y-1/2 p-1.5 rounded-full text-zinc-400 hover:text-white"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          )}
          {editingId === null && !bulkOpen && (
            <div className="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                aria-label="Templates"
                data-tip="Templates: common questions to fill in"
                onClick={() => setTemplatesOpen(true)}
                className="inline-flex items-center justify-center gap-1.5 text-xs min-w-[36px] min-h-[36px] px-2.5 sm:px-3 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100"
              >
                <LayoutTemplate className="w-3.5 h-3.5" />
                <span className={buttonWords}>Templates</span>
              </button>
              <button
                type="button"
                aria-label="Bulk paste"
                data-tip="Bulk paste: add many at once"
                onClick={() => openBulk()}
                className="inline-flex items-center justify-center gap-1.5 text-xs min-w-[36px] min-h-[36px] px-2.5 sm:px-3 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100"
              >
                <ClipboardPaste className="w-3.5 h-3.5" />
                <span className={buttonWords}>Bulk paste</span>
              </button>
              <button
                type="button"
                aria-label="Add Q&A"
                data-tip="Add Q&A"
                onClick={() => openEditor(null)}
                className="inline-flex items-center justify-center gap-1.5 text-xs min-w-[36px] min-h-[36px] px-2.5 sm:px-3 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100"
              >
                <Plus className="w-3.5 h-3.5" />
                <span className={buttonWords}>Add Q&amp;A</span>
              </button>
            </div>
          )}
        </div>

        {learning > 1 && (
          <div role="status" className="text-xs text-amber-400">
            Learning your Q&amp;As: {(qas.length - learning).toLocaleString()} of {qas.length.toLocaleString()} ready.
          </div>
        )}

        <Unfold open={bulkOpen}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!bulkSaving && bulkItems.length) void whileSaving(saveBulk);
            }} className="space-y-3 border border-white/[0.06] rounded-xl p-3">
            <div className="text-xs text-zinc-400">
              Paste multiple Q&amp;As at once—supports <span className="text-zinc-200">Q: / Also: / A:</span> blocks,
              YAML <span className="text-zinc-200">topics:</span> files, or JSON.
            </div>
            <textarea
              value={bulkText}
              onChange={(e) => handleBulkTextChange(e.target.value)}
              rows={7}
              placeholder={'Q: What is a Locked PDF?\nAlso: locked pdf kya hai, how does a locked pdf work\nA: A Locked PDF lets you share a PDF that people unlock with their email.\n\nQ: What are your opening hours?\nA: Mon–Sat, 9 AM to 7 PM.'}
              className={`${input} font-mono text-xs`}
            />
            {bulkText.trim() && (
              <div className="space-y-1.5">
                <div className="text-xs text-zinc-300 font-medium">
                  {bulkItems.length > 0
                    ? `Ready to import ${bulkItems.length} Q&A${bulkItems.length === 1 ? '' : 's'}`
                    : 'No Q&As detected yet—check the format above.'}
                </div>
                {bulkItems.some((i) => i.shortened) && (
                  <div role="status" className="text-xs text-amber-400">
                    Too long, so the end will be cut off:{' '}
                    {bulkItems
                      .filter((i) => i.shortened)
                      .slice(0, 3)
                      .map((i) => `“${i.question.slice(0, 80)}”`)
                      .join(', ')}
                    . An answer can have 4,000 characters, a question 500.
                  </div>
                )}
                {bulkItems.length > 0 && (
                  <div className="max-h-56 overflow-y-auto no-scrollbar relative divide-y divide-[#262629] inset-lines [--line:10px] [--line-end:10px] border border-[#262629] rounded-lg bg-[#141416]">
                    {bulkItems.map((item, idx) => (
                      <div key={idx} className="p-2.5 flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="text-xs font-medium text-white truncate">{item.question}</div>
                          {item.alt_questions.length > 0 && (
                            <div className="text-[11px] text-zinc-500 truncate">
                              +{item.alt_questions.length} variant{item.alt_questions.length === 1 ? '' : 's'}: {item.alt_questions.join(' · ')}
                            </div>
                          )}
                          <div className="text-[11px] text-zinc-400 mt-0.5 line-clamp-2">{item.answer}</div>
                        </div>
                        <button
                          type="button"
                          aria-label="Remove item"
                          onClick={() => setBulkItems((prev) => prev.filter((_, i) => i !== idx))}
                          className="p-1 rounded text-zinc-500 hover:text-rose-400 shrink-0"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    ))}
                  <OverlayScrollbar />
                  </div>
                )}
              </div>
            )}
            <div className="flex gap-2">
              <button disabled={bulkSaving || bulkItems.length === 0} className={primaryBtn}>
                {bulkSaving ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" /> Importing…
                  </>
                ) : (
                  `Import ${bulkItems.length} Q&A${bulkItems.length === 1 ? '' : 's'}`
                )}
              </button>
              <button
                type="button"
                onClick={() => {
                  setBulkOpen(false);
                  setBulkText('');
                  setBulkItems([]);
                }}
                className="text-xs px-3 py-2 rounded-full text-zinc-300 hover:bg-white/[0.07]"
              >
                Cancel
              </button>
            </div>
          </form>
        </Unfold>

        {stillHere && (editingId !== null || bulkOpen) && (
          <p role="status" className="text-xs text-amber-300">
            {editingId !== null ? 'Your unsaved Q&A is still here. Press Save to keep it.' : 'The text you pasted is still here. Press Import to add it.'}
          </p>
        )}
        <Unfold open={editingId !== null}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!saving) void whileSaving(saveQa);
            }} className="space-y-2 border border-white/[0.06] rounded-xl p-3">
            <input value={question} onChange={(e) => setQuestion(e.target.value)} onPaste={handleQuestionPaste} aria-label="Question" placeholder="Question, e.g. What are your opening hours? (or paste multiple Q&As)" maxLength={500} required className={input} />
            <textarea value={alts} onChange={(e) => setAlts(e.target.value)} rows={3} placeholder={'Other ways people ask it (one per line), e.g.\nwhen are you open\naap kab khulte ho'} className={input} />
            <textarea value={answer} onChange={(e) => setAnswer(e.target.value)} rows={3} placeholder="Answer" maxLength={4000} required className={input} />
            <div className="space-y-1.5">
              <div className="text-[11px] text-zinc-400">Who can get this answer</div>
              <div role="radiogroup" aria-label="Who can get this answer" className="flex flex-wrap gap-1.5">
                {AUDIENCES.map((a) => (
                  <button
                    key={a.value}
                    type="button"
                    role="radio"
                    aria-checked={audience === a.value}
                    data-tip={a.hint}
                    onClick={() => setAudience(a.value)}
                    className={`inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-full border transition-colors ${
                      audience === a.value
                        ? 'bg-white text-black border-white'
                        : 'bg-white/[0.04] text-zinc-300 border-white/[0.08] hover:bg-white/[0.09]'
                    }`}
                  >
                    {a.value === 'signed_in' && <Lock className="w-3 h-3" />}
                    {a.value === 'team' && <Users className="w-3 h-3" />}
                    {a.label}
                  </button>
                ))}
              </div>
              <div className="text-[11px] text-zinc-500">{AUDIENCES.find((a) => a.value === audience)?.hint}</div>
            </div>
            <div className="flex gap-2">
              <button disabled={saving} className={primaryBtn}>{saving ? 'Saving…' : 'Save'}</button>
              <button type="button" onClick={() => { setEditingId(null); setError(null); }} className="text-xs px-3 py-2 rounded-full text-zinc-300 hover:bg-white/[0.07]">
                Cancel
              </button>
            </div>
          </form>
        </Unfold>

        {qas.length > 0 && (() => {
          return (
            <div
              ref={(el) => el?.toggleAttribute('inert', !isOpen)} // folded: the Tab key skips it too
              style={{ transitionTimingFunction: 'var(--fold)' }}
              className={`grid -mt-4 transition-[grid-template-rows,opacity] duration-300 motion-reduce:transition-none ${
                isOpen ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0 pointer-events-none'
              }`}
            >
              <div className="overflow-hidden min-h-0">
                <div className="pt-4">
                {(unhelpfulCount > 0 || staleCount > 0) && (
                  <div className="flex flex-wrap items-center gap-1.5 pb-2">
                    {(
                      [
                        ['all', `All ${qas.length}`],
                        ['unhelpful', `Often unhelpful ${unhelpfulCount}`],
                        ['stale', `Not used lately ${staleCount}`],
                      ] as const
                    ).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        aria-pressed={qaFilter === key}
                        onClick={() => setQaFilter(key)}
                        className={`text-[11px] px-2.5 py-1 rounded-full border transition-colors ${
                          qaFilter === key
                            ? 'bg-white text-black border-white'
                            : 'bg-white/[0.04] text-zinc-300 border-white/[0.08] hover:bg-white/[0.09]'
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                )}
                <div ref={qaListRef} data-zoom-scroll className="qa-list lined max-h-[420px] overflow-y-auto no-scrollbar relative pr-1">
                  {shownQas.length === 0 && (
                    <div className="py-4 text-xs text-zinc-500 break-words">
                      {searching ? `No Q&A has “${qaSearch.trim()}”. Try fewer words.` : 'Nothing here right now.'}
                    </div>
                  )}
                  <ListBlocks name="questions" items={shownQas} idOf={qaId} list={`${filter} ${qaSearch.trim().toLowerCase()}`} row={(qa) => (
                    <div key={qa.id} className="py-2.5 flex gap-3 justify-between border-t border-[#262629]">
                      <div className="min-w-0">
                        <div className="text-sm text-white">{qa.question}</div>
                        {qa.alt_questions.length > 0 && (
                          <div className="text-[11px] text-zinc-500 truncate">also: {qa.alt_questions.join(' · ')}</div>
                        )}
                        <div className="text-xs text-zinc-300 mt-1 whitespace-pre-wrap">{qa.answer}</div>
                        {!qa.indexed && <div className="text-[11px] text-amber-400 mt-1">Indexing…</div>}
                        <QaStats qa={qa} />
                      </div>
                      <div className="flex shrink-0 items-start">
                        <button aria-label="Edit" data-tip="Edit" onClick={() => editQa(qa)} className={iconBtn}>
                          <Pencil className="w-4 h-4" />
                        </button>
                        <button aria-label="Delete" data-tip="Delete" onClick={() => deleteQa(qa)} className={`${iconBtn} hover:text-rose-400`}>
                          <Trash2 className="w-4 h-4" />
                        </button>
                      </div>
                    </div>
                  )} />
                <OverlayScrollbar keep="knowledge.qa" />
                </div>
                </div>
              </div>
            </div>
          );
        })()}
        {loaded && qas.length === 0 && editingId === null && !templatesOpen && (
          <EmptyState
            small
            icon={MessageCircleQuestion}
            title="No Q&As yet"
            text="Add the questions customers usually ask, and the chatbot answers them for you."
            action={{ label: 'Start from a template', onClick: () => setTemplatesOpen(true) }}
          />
        )}
        <HoverTips within={qaRef} />
      </section>

      <section ref={docsRef} className={card} data-tour="docs">
        {(() => {
          const docsOpen = docsExpanded || Boolean(uploading) || addingUrl || Boolean(urlInput.trim()) || openSites.size > 0;
          return (
            <>
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 min-w-0">
                  <button
                    type="button"
                    onClick={() => setDocsExpanded((v) => !v)}
                    aria-expanded={docsOpen}
                    className="flex items-center gap-1.5 text-[15px] font-semibold tracking-[-0.015em] text-white min-w-0 text-left group"
                  >
                    <span className="truncate" aria-live="polite">
                      Documents &amp; URLs{loaded && ` (${docs.length.toLocaleString()})`}
                    </span>
                    <span className="w-6 h-6 rounded-full bg-white/[0.06] group-hover:bg-white/[0.12] flex items-center justify-center shrink-0 transition-colors">
                      <ChevronDown
                        className={`w-3.5 h-3.5 text-zinc-300 transition-transform duration-200 motion-reduce:transition-none ${docsOpen ? 'rotate-180' : ''}`}
                        aria-hidden="true"
                      />
                    </span>
                  </button>
                  <InfoTip text="Upload PDF, Word, Excel, PowerPoint, CSV, text or web page files (.pdf, .docx, .xlsx, .pptx, .csv, .txt, .md, .html), up to 10 MB each, or add a public URL. Use Update file or Sync now whenever you edit them." />
                </div>
                <label
                  data-tip="Add files for the bot to read, or drop them on this page"
                  className={`relative inline-flex items-center justify-center gap-1.5 text-xs min-w-[36px] min-h-[36px] px-2.5 sm:px-3 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100 cursor-pointer shrink-0 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-white/40 ${uploading ? 'opacity-50 pointer-events-none' : ''}`}
                >
                  {uploading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                  <span className="hidden sm:inline">Upload</span>
                  <input
                    type="file"
                    multiple
                    accept={FILE_TYPES}
                    aria-label="Upload files"
                    className="sr-only"
                    onChange={(e) => {
                      setDocsExpanded(true);
                      void upload(Array.from(e.target.files ?? []));
                      e.target.value = '';
                    }}
                  />
                </label>
              </div>
              <div
                ref={(el) => el?.toggleAttribute('inert', !docsOpen)}
                style={{ transitionTimingFunction: 'var(--fold)' }}
                className={`grid -mt-4 transition-[grid-template-rows,opacity] duration-300 motion-reduce:transition-none ${
                  docsOpen ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0 pointer-events-none'
                }`}
              >
                <div className="overflow-hidden min-h-0">
                  <div className="pt-4 space-y-4">
        <form onSubmit={addUrl} className="space-y-1.5">
          <div className="flex items-center gap-2">
            <input
              value={urlInput}
              aria-label="Link to a web page or help site"
              onChange={(e) => setUrlInput(e.target.value)}
              placeholder="https://yoursite.com/help"
              maxLength={1024}
              className={`${input} min-w-0 flex-1`}
            />
            <button
              disabled={addingUrl || !urlInput.trim()}
              aria-label="Add URL"
              title="Add URL"
              className={`${primaryBtn} shrink-0 inline-flex items-center justify-center min-w-[40px] px-3 sm:px-5`}
            >
              {addingUrl ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <>
                  <Plus className="w-4 h-4 sm:hidden" />
                  <span className="hidden sm:inline">Add URL</span>
                </>
              )}
            </button>
          </div>
          <div className="flex items-center gap-1.5">
            <label className="flex items-center gap-2 text-[12px] text-zinc-300 cursor-pointer select-none w-fit">
              <input
                type="checkbox"
                checked={wholeSite}
                onChange={(e) => setWholeSite(e.target.checked)}
                className="accent-sky-500 w-3.5 h-3.5 shrink-0"
              />
              Include every page under this link (for help sites and docs)
            </label>
            <InfoTip text="Works on public HTML pages or .txt/.md files. Pages behind a login or 100% client-side JS can’t be read—upload a file or paste Q&As for those." />
          </div>
        </form>
        <div data-zoom-scroll className="doc-list lined inset-lines [--line:26px] [--line-end:0px] max-h-[420px] overflow-y-auto no-scrollbar relative pr-1">
          <ListBlocks name="documents" items={docs} idOf={docId} list="all" row={(d) => (
            <div key={d.id} className="py-2.5 border-t border-[#262629]">
            <div className="flex items-center gap-3 justify-between">
              <div className="flex items-center gap-2.5 min-w-0">
                {d.source_url ? (
                  <Globe className="w-4 h-4 text-sky-400 shrink-0" />
                ) : (
                  <FileText className="w-4 h-4 text-zinc-500 shrink-0" />
                )}
                <div className="min-w-0">
                  <div className="text-sm text-white truncate">
                    {d.whole_site && d.source_url ? d.source_url.replace(/^https?:\/\//, '') : d.filename}
                  </div>
                  {d.source_url && !d.whole_site && (
                    <div className="text-[11px] text-zinc-500 truncate">{d.source_url}</div>
                  )}
                  {d.whole_site ? (
                    <SiteStatus doc={d} open={openSites.has(d.id)} onToggle={() => toggleSite(d.id)} />
                  ) : (
                  <div className="text-[11px]">
                    {d.status === 'processing' && <span className="text-amber-400">Syncing…</span>}
                    {d.status === 'ready' && (
                      <span className="text-emerald-400">
                        Ready · {d.chunk_count} {d.chunk_count === 1 ? 'section' : 'sections'}
                        {d.last_synced_at_ms ? ` · synced ${new Date(d.last_synced_at_ms).toLocaleDateString()}` : ''}
                      </span>
                    )}
                    {d.status === 'ready' && d.error && (
                      <span className="block text-amber-400">{d.error}</span>
                    )}
                    {d.status === 'failed' && <span className="text-rose-400">Failed: {d.error}</span>}
                  </div>
                  )}
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                {d.source_url ? (
                  <button
                    type="button"
                    aria-label={`Sync ${d.filename}`}
                    data-tip="Read the latest version of the link"
                    disabled={siteBusy(d)}
                    onClick={() => void syncDocNow(d)}
                    className="inline-flex items-center justify-center gap-1.5 text-xs min-w-[34px] min-h-[34px] px-2 sm:px-2.5 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100 disabled:opacity-40"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${siteBusy(d) ? 'animate-spin' : ''}`} />
                    <span className="hidden sm:inline">Sync now</span>
                  </button>
                ) : (
                  <label
                    data-tip="Upload a newer version"
                    className="relative inline-flex items-center justify-center gap-1.5 text-xs min-w-[34px] min-h-[34px] px-2 sm:px-2.5 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100 cursor-pointer has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-white/40"
                  >
                    <Upload className="w-3.5 h-3.5" />
                    <span className="hidden sm:inline">Update file</span>
                    <input
                      type="file"
                      accept={FILE_TYPES}
                      aria-label={`Update file ${d.filename}`}
                      className="sr-only"
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        e.target.value = '';
                        if (f) void replaceDoc(d, f);
                      }}
                    />
                  </label>
                )}
                <button aria-label={`Remove ${d.filename}`} data-tip="Remove" onClick={() => deleteDoc(d)} className={`${iconBtn} hover:text-rose-400`}>
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            </div>
            {d.whole_site && openSites.has(d.id) && (
              <SitePages
                pages={d.pages ?? []}
                skipped={d.skipped_pages ?? []}
                ownUrl={d.source_url}
                busyUrl={pageBusy}
                onSet={(url, include) => void setPage(d, url, include)}
              />
            )}
            </div>
          )} />
          <OverlayScrollbar keep="knowledge.docs" />
        </div>
                  </div>
                </div>
              </div>
        <HoverTips within={docsRef} />
            </>
          );
        })()}
      </section>
          <div data-tour="unanswered">
            <UnansweredQuestions key={`unanswered-${projectId}`} projectId={projectId} onReady={missesReady} learned={project === null ? null : qas.length - learning} onAdded={load} onOpenHelpArticle={onOpenHelpArticle} />
          </div>
        </div>

        <div className="space-y-4">
          {testCard}
          <div data-tour="rules">
            <BotRulesCard key={`rules-${projectId}`} projectId={projectId} onReady={rulesReady} />
          </div>
          <div data-tour="batch">
            <BatchTestCard key={`batch-${projectId}`} projectId={projectId} />
          </div>
        </div>
      </div>
      </div>
      <ConfirmDialog
        open={askDiscard !== null}
        title="Leave this text?"
        message="What you're writing isn't saved yet. It will be lost."
        confirmLabel="Leave it"
        onConfirm={() => {
          if (askDiscard) openEditor(askDiscard);
          setAskDiscard(null);
        }}
        onCancel={() => setAskDiscard(null)}
      />
      <ConfirmDialog
        open={confirmDel !== null}
        title={confirmDel?.kind === 'qa' ? 'Delete this Q&A?' : 'Remove this source?'}
        message={
          confirmDel?.kind === 'qa'
            ? `“${confirmDel.qa.question}” will be deleted. The bot stops using it right away.`
            : confirmDel?.kind === 'doc'
              ? `“${docName(confirmDel.doc)}”${
                  confirmDel.doc.whole_site && confirmDel.doc.pages?.length ? ` (all ${confirmDel.doc.pages.length + 1} pages)` : ''
                } will be removed from the bot’s knowledge.`
              : undefined
        }
        confirmLabel={confirmDel?.kind === 'qa' ? 'Delete' : 'Remove'}
        onCancel={() => setConfirmDel(null)}
        onConfirm={() => {
          const target = confirmDel;
          setConfirmDel(null);
          if (target?.kind === 'qa') void doDeleteQa(target.qa);
          else if (target?.kind === 'doc') void doDeleteDoc(target.doc);
        }}
      />
    </div>
  );
}

/** "Whole site · 27 pages · 92 sections · synced 14/12" with a Show pages toggle. */
function SiteStatus({ doc, open, onToggle }: { doc: Doc; open: boolean; onToggle: () => void }) {
  const pages = doc.pages ?? [];
  const total = pages.length + 1; // the link's own page too
  const reading = (doc.status === 'processing' ? 1 : 0) + pages.filter((p) => p.status === 'processing').length;
  const failed = (doc.status === 'failed' ? 1 : 0) + pages.filter((p) => p.status === 'failed').length;
  return (
    <div className="text-[11px] flex flex-wrap items-center gap-x-1.5">
      {reading > 0 ? (
        <span className="text-amber-400">
          {pages.length === 0 && doc.status === 'processing' ? 'Finding pages…' : `Reading pages… ${total - reading} of ${total}`}
        </span>
      ) : doc.status === 'failed' && !doc.chunk_count ? (
        <span className="text-rose-400">Failed: {doc.error}</span>
      ) : (
        <span className="text-emerald-400">
          Whole site · {total} {total === 1 ? 'page' : 'pages'} · {doc.chunk_count} sections
          {doc.last_synced_at_ms ? ` · synced ${new Date(doc.last_synced_at_ms).toLocaleDateString()}` : ''}
        </span>
      )}
      {doc.status === 'ready' && doc.error && <span className="basis-full text-amber-400">{doc.error}</span>}
      {failed > 0 && doc.chunk_count > 0 && <span className="text-rose-400">· {failed} couldn’t be read</span>}
      {(doc.skipped_pages?.length ?? 0) > 0 && <span className="text-zinc-500">· {doc.skipped_pages?.length} left out</span>}
      {(pages.length > 0 || (doc.skipped_pages?.length ?? 0) > 0) && (
        <button type="button" onClick={onToggle} className="inline-flex items-center gap-0.5 text-sky-400 hover:text-sky-300">
          {open ? 'Hide pages' : 'Show pages'}
          <ChevronDown className={`w-3 h-3 transition-transform ${open ? 'rotate-180' : ''}`} />
        </button>
      )}
    </div>
  );
}

/** One Q&A's use and ratings over the last 90 days, plus who can get it. */
function QaStats({ qa }: { qa: QA }) {
  const uses = qa.uses ?? 0;
  const badges = [];
  if (qa.audience === 'signed_in')
    badges.push(
      <span key="a" className="inline-flex items-center gap-1 px-1.5 py-px rounded bg-sky-950 border border-sky-900 text-sky-300">
        <Lock className="w-2.5 h-2.5" /> Signed-in customers
      </span>,
    );
  if (qa.audience === 'team')
    badges.push(
      <span key="a" className="inline-flex items-center gap-1 px-1.5 py-px rounded bg-violet-950 border border-violet-900 text-violet-300">
        <Users className="w-2.5 h-2.5" /> Team only
      </span>,
    );
  if (isUnhelpful(qa))
    badges.push(
      <span key="u" className="px-1.5 py-px rounded bg-rose-950 border border-rose-900 text-rose-300">
        Often unhelpful · {Math.round(unhappyShare(qa) * 100)}% said not solved
      </span>,
    );
  if (qa.stale)
    badges.push(
      <span key="s" className="inline-flex items-center gap-1 px-1.5 py-px rounded bg-white/[0.05] border border-white/[0.08] text-zinc-400">
        <Clock className="w-2.5 h-2.5" /> Not used in 90 days
      </span>,
    );
  return (
    <div className="flex flex-wrap items-center gap-1.5 mt-1.5 text-[10.5px]">
      {badges}
      {uses > 0 ? (
        <span className="inline-flex items-center gap-2 text-zinc-500" title="Last 90 days">
          <span>
            Used {uses}× · last {new Date(qa.last_used_at_ms ?? 0).toLocaleDateString()}
          </span>
          {(qa.solved ?? 0) + (qa.not_solved ?? 0) > 0 && (
            <>
              <span className="inline-flex items-center gap-0.5 text-emerald-400/90" aria-label={`${qa.solved} said solved`}>
                <ThumbsUp className="w-3 h-3" /> {qa.solved}
              </span>
              <span className="inline-flex items-center gap-0.5 text-rose-400/90" aria-label={`${qa.not_solved} said not solved`}>
                <ThumbsDown className="w-3 h-3" /> {qa.not_solved}
              </span>
            </>
          )}
        </span>
      ) : (
        !qa.stale && <span className="text-zinc-600">Not used yet</span>
      )}
    </div>
  );
}

/** A whole site's pages. Untick one to leave it out (the bot forgets it, re-syncs skip it). */
function SitePages({
  pages,
  skipped,
  ownUrl,
  busyUrl,
  onSet,
}: {
  pages: SitePage[];
  skipped: string[];
  ownUrl: string | null;
  busyUrl: string | null;
  onSet: (url: string, include: boolean) => void;
}) {
  const box = (checked: boolean, url: string, label: string) => (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      aria-label={label}
      data-tip={checked ? 'Leave this page out' : 'Read this page again'}
      disabled={busyUrl !== null}
      onClick={() => onSet(url, !checked)}
      className={`w-4 h-4 shrink-0 rounded-[5px] border flex items-center justify-center disabled:opacity-50 ${
        checked ? 'bg-sky-500 border-sky-500 text-white' : 'border-zinc-600 hover:border-zinc-400'
      }`}
    >
      {busyUrl === url ? <Loader2 className="w-2.5 h-2.5 animate-spin" /> : checked && <Check className="w-3 h-3" strokeWidth={3} />}
    </button>
  );
  return (
    <div className="mt-2 ml-6 rounded-xl bg-white/[0.03] border border-white/[0.05]">
      <div className="px-3 pt-2 pb-1 text-[10.5px] text-zinc-500">
        Untick a page to leave it out. The bot forgets it, and syncing won’t add it back.
      </div>
      <div className="max-h-72 overflow-y-auto no-scrollbar relative divide-y divide-white/[0.04] inset-lines [--line:38px] [--line-end:12px]">
        {pages.map((p) => (
          <div key={p.id} className="flex items-center gap-2.5 px-3 py-2 hover:bg-white/[0.04]">
            {p.url !== ownUrl && box(true, p.url, `Include ${p.title}`)}
            <a href={p.url} target="_blank" rel="noopener noreferrer" className="min-w-0 flex-1">
              <span className="block text-[12.5px] text-zinc-100 truncate">{p.title}</span>
              <span className="block text-[10.5px] text-zinc-500 truncate">{p.url.replace(/^https?:\/\//, '')}</span>
            </a>
            <span className="text-[10.5px] shrink-0">
              {p.status === 'processing' && <span className="text-amber-400">Reading…</span>}
              {p.status === 'ready' && (
                <span className={p.error ? 'text-amber-400' : 'text-zinc-400'} title={p.error ?? ''}>
                  {p.error ? 'Older version' : `${p.chunk_count} ${p.chunk_count === 1 ? 'section' : 'sections'}`}
                </span>
              )}
              {p.status === 'failed' && (
                <span className="text-rose-400" title={p.error ?? ''}>
                  Couldn’t read
                </span>
              )}
            </span>
          </div>
        ))}
        {skipped.map((url) => (
          <div key={url} className="flex items-center gap-2.5 px-3 py-2 hover:bg-white/[0.04]">
            {box(false, url, `Include ${url}`)}
            <a href={url} target="_blank" rel="noopener noreferrer" className="min-w-0 flex-1">
              <span className="block text-[12.5px] text-zinc-500 truncate line-through decoration-zinc-600">
                {url.replace(/^https?:\/\//, '')}
              </span>
            </a>
            <span className="text-[10.5px] text-zinc-500 shrink-0">Left out</span>
          </div>
        ))}
      <OverlayScrollbar />
      </div>
    </div>
  );
}
