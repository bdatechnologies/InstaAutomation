import { useCallback, useEffect, useMemo, useRef, useState, type ComponentType } from 'react';
import {
  Activity,
  AlertCircle,
  Calendar,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Download,
  Folder,
  Globe,
  Loader2,
  LogIn,
  RotateCcw,
  Search,
  Shield,
  SlidersHorizontal,
  Trash2,
  UserCog,
  X,
} from 'lucide-react';
import { api, downloadFile } from '../api';
import { DarkSelect, type DarkSelectOption } from './DarkSelect';

/* Admins: who signed in and who changed, exported, or deleted what. */

export type AuditCategory = 'changes' | 'deletes' | 'team' | 'exports' | 'signins' | 'other';
export type AuditRole = 'main_admin' | 'admin' | 'pm' | 'agent' | 'system' | 'unknown' | string;
export type AuditSeverity = 'info' | 'warn' | 'danger';

interface AuditEntry {
  id: number;
  at_ms: number;
  username: string;
  display_name?: string | null;
  role: AuditRole;
  role_label?: string | null;
  category: AuditCategory;
  severity: AuditSeverity;
  action: string;
  detail: string;
  project: string;
  ip: string;
}

interface AuditCounts {
  all: number;
  changes: number;
  deletes: number;
  team: number;
  exports: number;
  signins: number;
  other: number;
  danger: number;
  warn: number;
}

interface RoleFacet {
  value: string;
  label: string;
  count: number;
}

interface PersonFacet {
  username: string;
  display_name: string;
  role: string;
  role_label: string;
  count: number;
}

interface ProjectFacet {
  name: string;
  count: number;
}

interface AuditFeedResponse {
  items: AuditEntry[];
  next_before: number | null;
  has_more: boolean;
  total_matched: number;
  counts: AuditCounts;
  facets: {
    roles: RoleFacet[];
    people: PersonFacet[];
    projects: ProjectFacet[];
  };
}

interface CollapsedGroup {
  key: string;
  entries: AuditEntry[];
}

interface DayGroup {
  dayKey: string;
  label: string;
  totalEvents: number;
  rows: CollapsedGroup[];
}

type CategoryFilter = 'all' | AuditCategory;

type DatePreset = 'all' | 'today' | 'yesterday' | '7' | '30' | '180' | 'custom';

interface DateFilterState {
  preset: DatePreset;
  fromDate: string; // YYYY-MM-DD
  toDate: string;   // YYYY-MM-DD
}

const DEFAULT_DATE_FILTER: DateFilterState = { preset: 'all', fromDate: '', toDate: '' };

const DATE_PRESETS: { value: Exclude<DatePreset, 'custom'>; label: string }[] = [
  { value: 'all', label: 'All time' },
  { value: 'today', label: 'Today' },
  { value: 'yesterday', label: 'Yesterday' },
  { value: '7', label: 'Last 7 days' },
  { value: '30', label: 'Last 30 days' },
  { value: '180', label: 'Last 180 days' },
];

const PAGE_SIZE = 50;
const SEARCH_DEBOUNCE_MS = 220;

const CATEGORY_META: Record<
  AuditCategory,
  {
    label: string;
    icon: ComponentType<{ className?: string }>;
    badge: string;
  }
> = {
  changes: {
    label: 'Changes',
    icon: SlidersHorizontal,
    badge: 'bg-amber-950 text-amber-300',
  },
  deletes: {
    label: 'Deletes',
    icon: Trash2,
    badge: 'bg-rose-950 text-rose-300',
  },
  team: {
    label: 'Team',
    icon: UserCog,
    badge: 'bg-violet-950 text-violet-300',
  },
  exports: {
    label: 'Exports',
    icon: Download,
    badge: 'bg-sky-950 text-sky-300',
  },
  signins: {
    label: 'Sign-ins',
    icon: LogIn,
    badge: 'bg-emerald-950 text-emerald-300',
  },
  other: {
    label: 'Other',
    icon: Activity,
    badge: 'bg-white/[0.06] text-zinc-300',
  },
};

const CATEGORY_ORDER: CategoryFilter[] = ['all', 'changes', 'deletes', 'team', 'exports', 'signins'];

const ROLE_META: Record<string, { short: string; full: string; cls: string }> = {
  main_admin: { short: 'Main admin', full: 'Main admin', cls: 'bg-indigo-950 text-indigo-300' },
  admin: { short: 'Admin', full: 'Admin', cls: 'bg-sky-950 text-sky-300' },
  pm: { short: 'PM', full: 'Project manager', cls: 'bg-violet-950 text-violet-300' },
  agent: { short: 'Agent', full: 'Agent', cls: 'bg-emerald-950 text-emerald-300' },
  system: { short: 'System', full: 'System', cls: 'bg-white/[0.06] text-zinc-300' },
  unknown: { short: 'Former user', full: 'Former user', cls: 'bg-white/[0.06] text-zinc-400' },
};

const DEFAULT_ROLE_OPTIONS: { value: string; label: string }[] = [
  { value: 'main_admin', label: 'Main admin' },
  { value: 'admin', label: 'Admin' },
  { value: 'pm', label: 'Project manager' },
  { value: 'agent', label: 'Agent' },
];

function roleInfo(role: string, roleLabel?: string | null) {
  const known = ROLE_META[role];
  if (known) return known;
  const label = roleLabel || role || 'Unknown';
  return { short: label, full: label, cls: 'bg-white/[0.06] text-zinc-300' };
}

function personName(entry: AuditEntry, names: Record<string, string>) {
  return entry.display_name?.trim() || names[entry.username]?.trim() || entry.username || 'System';
}

function initialsOf(name: string) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '?';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function localDayKey(ms: number) {
  const d = new Date(ms);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function startOfLocalDayMs(dateStr: string): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr);
  if (!m) return null;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0, 0);
  return Number.isNaN(d.getTime()) ? null : d.getTime();
}

function endOfLocalDayMs(dateStr: string): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr);
  if (!m) return null;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59, 999);
  return Number.isNaN(d.getTime()) ? null : d.getTime();
}

function formatShortDate(dateStr: string): string {
  const ms = startOfLocalDayMs(dateStr);
  if (ms == null) return dateStr;
  const d = new Date(ms);
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    ...(sameYear ? {} : { year: 'numeric' }),
  });
}

function resolveDateParams(df: DateFilterState): { days?: string; from_ms?: number; to_ms?: number } {
  if (df.preset === 'today') {
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0, 0).getTime();
    const end = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59, 59, 999).getTime();
    return { from_ms: start, to_ms: end };
  }
  if (df.preset === 'yesterday') {
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 0, 0, 0, 0).getTime();
    const end = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 23, 59, 59, 999).getTime();
    return { from_ms: start, to_ms: end };
  }
  if (df.preset === '7' || df.preset === '30' || df.preset === '180') {
    return { days: df.preset };
  }
  if (df.preset === 'custom') {
    const f = df.fromDate.trim();
    const t = df.toDate.trim();
    if (f && t) {
      const [lo, hi] = f <= t ? [f, t] : [t, f];
      const fromMs = startOfLocalDayMs(lo);
      const toMs = endOfLocalDayMs(hi);
      if (fromMs != null && toMs != null) return { from_ms: fromMs, to_ms: toMs };
    } else if (f) {
      const fromMs = startOfLocalDayMs(f);
      const toMs = endOfLocalDayMs(f);
      if (fromMs != null && toMs != null) return { from_ms: fromMs, to_ms: toMs };
    } else if (t) {
      const fromMs = startOfLocalDayMs(t);
      const toMs = endOfLocalDayMs(t);
      if (fromMs != null && toMs != null) return { from_ms: fromMs, to_ms: toMs };
    }
  }
  return {};
}

function dateFilterLabel(df: DateFilterState): string {
  if (df.preset !== 'custom') {
    return DATE_PRESETS.find((p) => p.value === df.preset)?.label ?? 'All time';
  }
  const f = df.fromDate.trim();
  const t = df.toDate.trim();
  if (f && t) {
    const [lo, hi] = f <= t ? [f, t] : [t, f];
    if (lo === hi) return formatShortDate(lo);
    return `${formatShortDate(lo)} – ${formatShortDate(hi)}`;
  }
  if (f) return formatShortDate(f);
  if (t) return formatShortDate(t);
  return 'All time';
}

function dayLabel(ms: number) {
  const d = new Date(ms);
  const now = new Date();
  const todayKey = localDayKey(now.getTime());
  const y = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const yesterdayKey = localDayKey(y.getTime());
  const key = localDayKey(ms);
  if (key === todayKey) return 'Today';
  if (key === yesterdayKey) return 'Yesterday';
  const sameYear = d.getFullYear() === now.getFullYear();
  return d.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    ...(sameYear ? {} : { year: 'numeric' }),
  });
}

function formatTime(ms: number) {
  return new Date(ms).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

function formatExact(ms: number) {
  return new Date(ms).toLocaleString(undefined, {
    weekday: 'short',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  });
}

function buildQuery(
  params: {
    q: string;
    category: CategoryFilter;
    role: string;
    username: string;
    project: string;
    dateFilter: DateFilterState;
    before?: number | null;
    limit?: number;
  },
  includePagination: boolean,
) {
  const sp = new URLSearchParams();
  if (params.q.trim()) sp.set('q', params.q.trim());
  if (params.category !== 'all') sp.set('category', params.category);
  if (params.role !== 'all') sp.set('role', params.role);
  if (params.username) sp.set('username', params.username);
  if (params.project) sp.set('project', params.project);
  const dp = resolveDateParams(params.dateFilter);
  if (dp.from_ms != null) sp.set('from_ms', String(dp.from_ms));
  if (dp.to_ms != null) sp.set('to_ms', String(dp.to_ms));
  if (dp.days) sp.set('days', dp.days);
  if (includePagination) {
    sp.set('limit', String(params.limit ?? PAGE_SIZE));
    if (params.before != null) sp.set('before', String(params.before));
  }
  const str = sp.toString();
  return str ? `?${str}` : '';
}

function groupByDayAndCollapse(items: AuditEntry[]): DayGroup[] {
  const days: DayGroup[] = [];
  for (const entry of items) {
    const dKey = localDayKey(entry.at_ms);
    let day = days[days.length - 1];
    if (!day || day.dayKey !== dKey) {
      day = { dayKey: dKey, label: dayLabel(entry.at_ms), totalEvents: 0, rows: [] };
      days.push(day);
    }
    day.totalEvents += 1;

    const collapseKey = `${entry.username}\0${entry.category}\0${entry.action}\0${entry.project}`;
    const prev = day.rows[day.rows.length - 1];
    if (prev && prev.key === collapseKey) {
      prev.entries.push(entry);
    } else {
      day.rows.push({ key: collapseKey, entries: [entry] });
    }
  }
  return days;
}

function DateFilterPopover({
  value,
  onChange,
}: {
  value: DateFilterState;
  onChange: (next: DateFilterState) => void;
}) {
  const [open, setOpen] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [shown, setShown] = useState(false);
  const [draftFrom, setDraftFrom] = useState(value.fromDate);
  const [draftTo, setDraftTo] = useState(value.toDate);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (open) {
      setDraftFrom(value.fromDate);
      setDraftTo(value.toDate);
      setMounted(true);
      const raf = requestAnimationFrame(() => requestAnimationFrame(() => setShown(true)));
      return () => cancelAnimationFrame(raf);
    }
    setShown(false);
    const t = window.setTimeout(() => setMounted(false), 220);
    return () => window.clearTimeout(t);
  }, [open, value.fromDate, value.toDate]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const activeLabel = dateFilterLabel(value);
  const hasCustomDraft = Boolean(draftFrom.trim() || draftTo.trim());
  const isFiltered = value.preset !== 'all';

  const applyCustom = () => {
    if (!hasCustomDraft) {
      onChange(DEFAULT_DATE_FILTER);
    } else {
      onChange({ preset: 'custom', fromDate: draftFrom.trim(), toDate: draftTo.trim() });
    }
    setOpen(false);
  };

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        aria-label={`Filter by date: ${activeLabel}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className={`w-full flex items-center justify-between gap-1.5 min-h-[44px] md:min-h-0 bg-black/20 hover:bg-white/[0.04] border rounded-xl px-3 py-2 text-base md:text-sm transition-colors focus:outline-none focus:border-white/25 ${
          isFiltered ? 'border-white/[0.18] text-white' : 'border-white/[0.08] text-white'
        }`}
      >
        <span className="flex items-center gap-1.5 min-w-0 truncate">
          <Calendar className="w-3.5 h-3.5 text-zinc-400 shrink-0" aria-hidden="true" />
          <span className="truncate">{activeLabel}</span>
        </span>
        <ChevronDown
          style={{ transitionTimingFunction: 'var(--pop)' }}
          className={`w-3.5 h-3.5 text-zinc-400 shrink-0 transition-transform duration-300 motion-reduce:transition-none ${open ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>

      {mounted && (
        <div
          role="dialog"
          aria-label="Date filter"
          aria-hidden={!open}
          style={{
            transitionDuration: shown ? '260ms' : '130ms',
            transitionTimingFunction: shown ? 'var(--glide)' : 'cubic-bezier(0.4, 0, 1, 1)',
          }}
          className={`absolute right-0 origin-top-right mt-1.5 z-30 w-[min(300px,calc(100vw-2.5rem))] rounded-[14px] border border-white/[0.09] bg-[#1c1c1f]/80 backdrop-blur-2xl backdrop-saturate-150 shadow-[0_12px_40px_rgba(0,0,0,0.55),0_2px_8px_rgba(0,0,0,0.35)] p-2 will-change-transform transition-[opacity,scale,translate] motion-reduce:transition-none ${
            shown ? 'opacity-100 scale-100 translate-y-0' : 'opacity-0 scale-[0.94] -translate-y-1 pointer-events-none'
          }`}
        >
          {/* Quick presets */}
          <div className="space-y-0.5">
            {DATE_PRESETS.map((preset) => {
              const active = value.preset === preset.value;
              return (
                <button
                  key={preset.value}
                  type="button"
                  onClick={() => {
                    onChange({ preset: preset.value, fromDate: '', toDate: '' });
                    setOpen(false);
                  }}
                  className={`w-full text-left pl-2 pr-3 py-1.5 text-[13px] rounded-lg flex items-center gap-1.5 transition-colors duration-150 ease-out active:bg-white/[0.12] ${
                    active ? 'text-white font-medium bg-white/[0.06]' : 'text-zinc-300 hover:bg-white/[0.08] hover:text-white'
                  }`}
                >
                  <span className="w-4 shrink-0 flex justify-center">
                    {active && <Check className="w-3.5 h-3.5 text-[#0A84FF]" strokeWidth={2.75} aria-hidden="true" />}
                  </span>
                  <span className="truncate">{preset.label}</span>
                </button>
              );
            })}
          </div>

          <div className="my-2 border-t border-white/[0.08]" />

          {/* Custom date / range */}
          <div className="space-y-2.5 px-1 pb-0.5">
            <p className="text-[11px] font-semibold uppercase tracking-[0.06em] text-zinc-400">
              Custom date or range
            </p>
            <div className="grid grid-cols-2 gap-2">
              <label className="block space-y-1">
                <span className="text-[11px] text-zinc-400">From</span>
                <input
                  type="date"
                  value={draftFrom}
                  onChange={(e) => setDraftFrom(e.target.value)}
                  className="w-full min-h-[34px] rounded-lg bg-black/20 border border-white/[0.08] px-2 text-[12px] text-white focus:outline-none focus:border-white/25"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-[11px] text-zinc-400">To</span>
                <input
                  type="date"
                  value={draftTo}
                  onChange={(e) => setDraftTo(e.target.value)}
                  className="w-full min-h-[34px] rounded-lg bg-black/20 border border-white/[0.08] px-2 text-[12px] text-white focus:outline-none focus:border-white/25"
                />
              </label>
            </div>
            <div className="flex items-center justify-between gap-2 pt-0.5">
              <button
                type="button"
                onClick={() => {
                  setDraftFrom('');
                  setDraftTo('');
                  onChange(DEFAULT_DATE_FILTER);
                  setOpen(false);
                }}
                className="apple-press rounded-full px-2.5 py-1 text-[12px] font-medium text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200 transition-colors"
              >
                Clear
              </button>
              <button
                type="button"
                disabled={!hasCustomDraft}
                onClick={applyCustom}
                className="apple-press rounded-full bg-white text-[#0a0a0a] px-3.5 py-1 text-[12px] font-semibold hover:bg-zinc-200 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
              >
                Apply
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export function ActivityCard({ names = {} }: { names?: Record<string, string> }) {
  const [cardOpen, setCardOpen] = useState(false);
  const [bodySettled, setBodySettled] = useState(false);

  const [searchInput, setSearchInput] = useState('');
  const [q, setQ] = useState('');
  const [category, setCategory] = useState<CategoryFilter>('all');
  const [role, setRole] = useState('all');
  const [username, setUsername] = useState('');
  const [project, setProject] = useState('');
  const [dateFilter, setDateFilter] = useState<DateFilterState>(DEFAULT_DATE_FILTER);

  const [items, setItems] = useState<AuditEntry[]>([]);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [totalMatched, setTotalMatched] = useState(0);
  const [counts, setCounts] = useState<AuditCounts>({
    all: 0,
    changes: 0,
    deletes: 0,
    team: 0,
    exports: 0,
    signins: 0,
    other: 0,
    danger: 0,
    warn: 0,
  });
  const [facets, setFacets] = useState<AuditFeedResponse['facets']>({
    roles: [],
    people: [],
    projects: [],
  });

  const [loadedOnce, setLoadedOnce] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [failed, setFailed] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const reqIdRef = useRef(0);

  // Allow popovers (DarkSelect, Date filter) to escape once expand animation settles.
  useEffect(() => {
    if (cardOpen) {
      const t = window.setTimeout(() => setBodySettled(true), 420);
      return () => window.clearTimeout(t);
    }
    setBodySettled(false);
  }, [cardOpen]);

  useEffect(() => {
    const t = window.setTimeout(() => setQ(searchInput), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(t);
  }, [searchInput]);

  const activeFilters = useMemo(
    () => ({
      q,
      category,
      role,
      username,
      project,
      dateFilter,
    }),
    [q, category, role, username, project, dateFilter],
  );

  const hasAnyFilter = Boolean(
    searchInput.trim() ||
      q.trim() ||
      category !== 'all' ||
      role !== 'all' ||
      username ||
      project ||
      dateFilter.preset !== 'all',
  );

  const fetchFeed = useCallback(
    async (before?: number | null) => {
      const isMore = before != null;
      const myReq = ++reqIdRef.current;
      if (isMore) setLoadingMore(true);
      else setLoading(true);
      setFailed(false);

      const qs = buildQuery({ ...activeFilters, before: isMore ? before : null }, true);
      const res = await api(`/api/audit/feed${qs}`).catch(() => null);
      if (myReq !== reqIdRef.current) return;

      if (!res?.ok) {
        setFailed(true);
        setLoading(false);
        setLoadingMore(false);
        return;
      }

      const data: AuditFeedResponse = await res.json();
      if (myReq !== reqIdRef.current) return;

      setItems((prev) => (isMore ? [...prev, ...data.items] : data.items));
      setNextBefore(data.next_before);
      setHasMore(data.has_more);
      setTotalMatched(data.total_matched);
      setCounts(data.counts);
      setFacets(data.facets);
      setLoadedOnce(true);
      setLoading(false);
      setLoadingMore(false);
    },
    [activeFilters],
  );

  useEffect(() => {
    setExpanded({});
    void fetchFeed(null);
  }, [fetchFeed]);

  const clearFilters = () => {
    setSearchInput('');
    setQ('');
    setCategory('all');
    setRole('all');
    setUsername('');
    setProject('');
    setDateFilter(DEFAULT_DATE_FILTER);
  };

  const handleExport = async () => {
    setExporting(true);
    setExportError(null);
    const qs = buildQuery(activeFilters, false);
    const sep = qs ? '&' : '?';
    const err = await downloadFile(`/api/audit/export${qs}${sep}tz_offset_min=${new Date().getTimezoneOffset()}`);
    setExporting(false);
    if (err) setExportError(err);
  };

  const handleSearchChange = (val: string) => {
    setSearchInput(val);
    if (val && !cardOpen) setCardOpen(true);
  };

  const toggleExpand = (rowId: string) => {
    setExpanded((prev) => ({ ...prev, [rowId]: !prev[rowId] }));
  };

  const dayGroups = useMemo(() => groupByDayAndCollapse(items), [items]);

  const categoryTabs = useMemo<CategoryFilter[]>(
    () => (counts.other > 0 || category === 'other' ? [...CATEGORY_ORDER, 'other'] : CATEGORY_ORDER),
    [counts.other, category],
  );

  const roleOptions = useMemo<DarkSelectOption[]>(() => {
    const base = facets.roles.length > 0 ? facets.roles : DEFAULT_ROLE_OPTIONS.map((r) => ({ ...r, count: 0 }));
    return [
      { value: 'all', label: 'All roles' },
      ...base.map((r) => ({
        value: r.value,
        label: r.count > 0 ? `${r.label} (${r.count.toLocaleString()})` : r.label,
      })),
    ];
  }, [facets.roles]);

  const personOptions = useMemo<DarkSelectOption[]>(() => {
    return [
      { value: '', label: 'All people' },
      ...facets.people.map((p) => {
        const display = p.display_name || names[p.username] || p.username;
        return {
          value: p.username,
          label: p.count > 0 ? `${display} (${p.count.toLocaleString()})` : display,
        };
      }),
    ];
  }, [facets.people, names]);

  const projectOptions = useMemo<DarkSelectOption[]>(() => {
    return [
      { value: '', label: 'All projects' },
      ...facets.projects.map((p) => ({
        value: p.name,
        label: p.count > 0 ? `${p.name} (${p.count.toLocaleString()})` : p.name,
      })),
    ];
  }, [facets.projects]);

  const remaining = Math.max(0, totalMatched - items.length);

  return (
    <section
      aria-label="Activity"
      className="bg-white/[0.04] border border-white/[0.03] rounded-[22px] p-5 @container"
    >
      {/* Collapsible sleek top bar (mirrors KnowledgePage Q&A bar) */}
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2.5">
        <button
          type="button"
          onClick={() => setCardOpen((v) => !v)}
          aria-expanded={cardOpen}
          className="flex items-center gap-1.5 text-[15px] font-semibold tracking-[-0.015em] text-white min-w-0 text-left group"
        >
          <span className="truncate" aria-live="polite">
            {loadedOnce ? `Activity (${totalMatched.toLocaleString()})` : 'Activity'}
          </span>
          <span className="w-6 h-6 rounded-full bg-white/[0.06] group-hover:bg-white/[0.12] flex items-center justify-center shrink-0 transition-colors">
            <ChevronDown
              className={`w-3.5 h-3.5 text-zinc-300 transition-transform duration-200 motion-reduce:transition-none ${cardOpen ? 'rotate-180' : ''}`}
              aria-hidden="true"
            />
          </span>
          {loading && loadedOnce && (
            <Loader2 className="h-3.5 w-3.5 animate-spin text-zinc-400 shrink-0" aria-label="Refreshing" />
          )}
        </button>

        {/* Middle: compact pill Search */}
        <div className="relative order-last w-full @sm:order-none @sm:w-auto @sm:min-w-0 @sm:flex-1 @sm:max-w-64 @sm:ml-auto">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-500"
            aria-hidden="true"
          />
          <input
            id="activity-search"
            name="activity-search"
            type="text"
            value={searchInput}
            onChange={(e) => handleSearchChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                setSearchInput('');
                setQ('');
              }
            }}
            spellCheck={false}
            placeholder="Search activity…"
            aria-label="Search activity"
            className="w-full min-h-[36px] bg-black/20 border border-white/[0.08] rounded-full pl-8 pr-8 py-1.5 text-base md:text-sm text-white placeholder-zinc-500 focus:outline-none focus:border-white/[0.2] transition-colors"
          />
          {searchInput && (
            <button
              type="button"
              onClick={() => {
                setSearchInput('');
                setQ('');
              }}
              aria-label="Clear search"
              className="absolute right-1.5 top-1/2 -translate-y-1/2 p-1 rounded-full text-zinc-400 hover:text-white transition-colors"
            >
              <X className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          )}
        </div>

        {/* Right: compact summary chips + Export CSV */}
        <div className="flex items-center gap-2 shrink-0">
          {loadedOnce && (counts.deletes > 0 || counts.signins > 0) && (
            <div className="hidden lg:flex items-center gap-3 mr-1 text-[12px] text-zinc-400 tabular-nums">
              {counts.deletes > 0 && (
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-1.5 w-1.5 rounded-full bg-rose-400" aria-hidden="true" />
                  <span className="text-rose-300 font-medium">{counts.deletes.toLocaleString()}</span>{' '}
                  {counts.deletes === 1 ? 'delete' : 'deletes'}
                </span>
              )}
              {counts.signins > 0 && (
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />
                  <span className="text-zinc-200 font-medium">{counts.signins.toLocaleString()}</span>{' '}
                  {counts.signins === 1 ? 'sign-in' : 'sign-ins'}
                </span>
              )}
            </div>
          )}

          <button
            type="button"
            onClick={() => void handleExport()}
            disabled={exporting || (loadedOnce && totalMatched === 0)}
            className="inline-flex items-center justify-center gap-1.5 text-xs min-h-[36px] px-3 py-1.5 apple-press rounded-full bg-white/[0.06] hover:bg-white/[0.11] text-zinc-100 disabled:opacity-45 disabled:cursor-not-allowed transition-colors"
          >
            {exporting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span>{exporting ? 'Exporting…' : 'Export CSV'}</span>
          </button>
        </div>
      </div>

      {/* Collapsible body matching Knowledge Q&A fold animation; overflow-visible once settled */}
      <div
        ref={(el) => el?.toggleAttribute('inert', !cardOpen)}
        style={{ transitionTimingFunction: 'var(--fold)' }}
        className={`grid transition-[grid-template-rows,opacity] duration-[400ms] motion-reduce:transition-none ${
          cardOpen ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0 pointer-events-none'
        }`}
      >
        <div className={`min-h-0 ${cardOpen && bodySettled ? 'overflow-visible' : 'overflow-hidden'}`}>
          <div className="pt-4 space-y-4">
            <p className="text-[13px] text-zinc-400">Sign-ins and important changes, kept for 180 days.</p>

            {exportError && (
              <div
                role="alert"
                className="flex items-center justify-between gap-2 rounded-xl bg-rose-950/70 px-3 py-2 text-[12.5px] text-rose-300"
              >
                <span className="inline-flex items-center gap-2">
                  <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  {exportError}
                </span>
                <button
                  type="button"
                  onClick={() => setExportError(null)}
                  aria-label="Dismiss export error"
                  className="rounded-md p-0.5 hover:bg-white/[0.08]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            )}

            {/* Category pills */}
            <div
              role="tablist"
              aria-label="Filter by activity category"
              className="flex items-center gap-1.5 overflow-x-auto no-scrollbar pb-0.5"
            >
              {categoryTabs.map((cat) => {
                const active = category === cat;
                const label = cat === 'all' ? 'All' : CATEGORY_META[cat].label;
                const count = cat === 'all' ? counts.all : counts[cat];
                const Icon = cat === 'all' ? null : CATEGORY_META[cat].icon;
                return (
                  <button
                    key={cat}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => setCategory(cat)}
                    className={`apple-press inline-flex shrink-0 items-center gap-1.5 min-h-[34px] rounded-full px-3 text-[12.5px] font-medium transition-colors ${
                      active
                        ? 'bg-white text-[#0a0a0a]'
                        : 'bg-white/[0.04] border border-white/[0.06] text-zinc-300 hover:bg-white/[0.08]'
                    }`}
                  >
                    {Icon && <Icon className="h-3.5 w-3.5 opacity-80" aria-hidden="true" />}
                    <span>{label}</span>
                    <span
                      className={`ml-0.5 rounded-full px-1.5 py-0.2 text-[11px] tabular-nums ${
                        active ? 'bg-black/15 text-current' : 'bg-white/[0.06] text-zinc-400'
                      }`}
                    >
                      {count.toLocaleString()}
                    </span>
                  </button>
                );
              })}
            </div>

            {/* Filter bar: Role, Person, Project (DarkSelect) + Date filter popover */}
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
              <DarkSelect
                size="md"
                value={role}
                options={roleOptions}
                onChange={setRole}
                ariaLabel="Filter by role"
                icon={<Shield className="w-3.5 h-3.5 text-zinc-400 shrink-0" aria-hidden="true" />}
              />
              <DarkSelect
                size="md"
                value={username}
                options={personOptions}
                onChange={setUsername}
                ariaLabel="Filter by person"
                icon={<UserCog className="w-3.5 h-3.5 text-zinc-400 shrink-0" aria-hidden="true" />}
              />
              <DarkSelect
                size="md"
                value={project}
                options={projectOptions}
                onChange={setProject}
                ariaLabel="Filter by project"
                icon={<Folder className="w-3.5 h-3.5 text-zinc-400 shrink-0" aria-hidden="true" />}
              />
              <DateFilterPopover value={dateFilter} onChange={setDateFilter} />
            </div>

            {/* Clear filters strip */}
            {hasAnyFilter && (
              <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
                <span className="text-zinc-400">
                  Showing <span className="font-medium text-zinc-200 tabular-nums">{totalMatched.toLocaleString()}</span>{' '}
                  matching {totalMatched === 1 ? 'event' : 'events'}
                </span>
                <button
                  type="button"
                  onClick={clearFilters}
                  className="apple-press inline-flex items-center gap-1 rounded-full bg-white/[0.06] px-2.5 py-1 text-[12px] font-medium text-zinc-200 hover:bg-white/[0.1] transition-colors"
                >
                  <X className="h-3 w-3" aria-hidden="true" />
                  Clear filters
                </button>
              </div>
            )}

            {/* Error state */}
            {failed && (
              <div
                role="alert"
                className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 rounded-2xl border border-rose-900/60 bg-rose-950/50 px-4 py-3.5"
              >
                <div className="flex items-start gap-2.5 text-[13px] text-rose-300">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                  <div>
                    <p className="font-medium">Couldn’t load the activity log.</p>
                    <p className="text-[12px] opacity-85">Check your connection and try again.</p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void fetchFeed(null)}
                  className="apple-press inline-flex shrink-0 items-center justify-center gap-1.5 min-h-[34px] rounded-full bg-white/[0.08] px-3.5 text-[12.5px] font-medium text-white hover:bg-white/[0.14] transition-colors"
                >
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                  Try again
                </button>
              </div>
            )}

            {/* Initial loading skeleton */}
            {!loadedOnce && loading && !failed && (
              <div className="space-y-2.5 pt-1" aria-label="Loading activity">
                {[0, 1, 2, 3, 4].map((i) => (
                  <div
                    key={i}
                    className="flex items-center gap-3 rounded-xl px-2 py-2.5 animate-pulse"
                  >
                    <div className="h-8 w-8 shrink-0 rounded-xl bg-white/[0.06]" />
                    <div className="min-w-0 flex-1 space-y-2">
                      <div className="h-3.5 w-2/3 rounded-md bg-white/[0.06]" />
                      <div className="h-2.5 w-1/3 rounded-md bg-white/[0.04]" />
                    </div>
                    <div className="h-3 w-14 shrink-0 rounded-md bg-white/[0.04]" />
                  </div>
                ))}
              </div>
            )}

            {/* Empty states */}
            {loadedOnce && !loading && !failed && items.length === 0 && (
              <div className="flex flex-col items-center justify-center rounded-2xl border border-white/[0.06] bg-white/[0.02] px-4 py-10 text-center">
                <div className="mb-2.5 flex h-10 w-10 items-center justify-center rounded-2xl bg-white/[0.05] text-zinc-400">
                  <Activity className="h-5 w-5" aria-hidden="true" />
                </div>
                {hasAnyFilter ? (
                  <>
                    <p className="text-[14px] font-medium text-white">No events match your filters</p>
                    <p className="mt-1 max-w-xs text-[12.5px] text-zinc-400">
                      Try broadening your search, date filter, role, or project selection.
                    </p>
                    <button
                      type="button"
                      onClick={clearFilters}
                      className="apple-press mt-4 inline-flex items-center gap-1.5 min-h-[34px] rounded-full bg-white/[0.08] px-4 text-[12.5px] font-medium text-zinc-100 hover:bg-white/[0.12] transition-colors"
                    >
                      <X className="h-3.5 w-3.5" aria-hidden="true" />
                      Clear filters
                    </button>
                  </>
                ) : (
                  <>
                    <p className="text-[14px] font-medium text-white">No activity yet</p>
                    <p className="mt-1 max-w-xs text-[12.5px] text-zinc-400">
                      Sign-ins, changes, exports, and deletes will show up here as your team works.
                    </p>
                  </>
                )}
              </div>
            )}

            {/* Day-grouped timeline (capped height like Knowledge Q&A so the fold animation stays smooth) */}
            {(dayGroups.length > 0 || (hasMore && nextBefore != null && !failed)) && (
              <div
                data-zoom-scroll
                className="max-h-[340px] overflow-y-auto no-scrollbar overscroll-contain relative pr-1 space-y-4"
              >
                {dayGroups.length > 0 && (
                  <div className={`space-y-4 transition-opacity duration-150 ${loading && loadedOnce ? 'opacity-60' : 'opacity-100'}`}>
                {dayGroups.map((day) => (
                  <div key={day.dayKey}>
                    <div className="mb-1.5 flex items-center justify-between px-1">
                      <h4 className="text-[11.5px] font-semibold uppercase tracking-[0.06em] text-zinc-400">
                        {day.label}
                      </h4>
                      <span className="text-[11px] text-zinc-500 tabular-nums">
                        {day.totalEvents.toLocaleString()} {day.totalEvents === 1 ? 'event' : 'events'}
                      </span>
                    </div>

                    <ul className="divide-y divide-white/[0.06] overflow-hidden rounded-2xl border border-white/[0.06] bg-white/[0.02]">
                      {day.rows.map((group) => {
                        const head = group.entries[0];
                        const count = group.entries.length;
                        const rowId = `${head.id}`;
                        const isOpen = !!expanded[rowId];
                        const cat = CATEGORY_META[head.category] ?? CATEGORY_META.other;
                        const CatIcon = cat.icon;
                        const rInfo = roleInfo(head.role, head.role_label);
                        const display = personName(head, names);
                        const uniqueDetails = Array.from(new Set(group.entries.map((e) => e.detail).filter(Boolean)));
                        const inlineDetail =
                          count === 1 ? head.detail : uniqueDetails.length === 1 ? uniqueDetails[0] : '';

                        return (
                          <li key={rowId}>
                            <button
                              type="button"
                              onClick={() => toggleExpand(rowId)}
                              aria-expanded={isOpen}
                              className="group flex w-full items-start gap-3 px-3.5 py-3 text-left hover:bg-white/[0.04] focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-sky-500/40 transition-colors"
                            >
                              {/* Category icon badge */}
                              <span
                                className={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${cat.badge}`}
                                aria-hidden="true"
                              >
                                <CatIcon className="h-4 w-4" />
                              </span>

                              {/* Main content */}
                              <div className="min-w-0 flex-1">
                                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                                  {/* Avatar initials + Name */}
                                  <span className="inline-flex items-center gap-1.5 min-w-0">
                                    <span
                                      className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-white/[0.08] text-[9.5px] font-semibold text-zinc-200"
                                      aria-hidden="true"
                                    >
                                      {initialsOf(display)}
                                    </span>
                                    <span className="text-[13.5px] font-semibold text-white truncate max-w-[180px] sm:max-w-none">
                                      {display}
                                    </span>
                                  </span>

                                  {/* Role badge */}
                                  <span
                                    title={rInfo.full}
                                    className={`inline-flex shrink-0 items-center rounded-full px-2 py-0.5 text-[10.5px] font-medium leading-3.5 ${rInfo.cls}`}
                                  >
                                    {rInfo.short}
                                  </span>

                                  {/* Collapsed repeat count badge */}
                                  {count > 1 && (
                                    <span className="inline-flex shrink-0 items-center rounded-full bg-white/[0.09] px-1.5 py-0.5 text-[10.5px] font-semibold text-zinc-200 tabular-nums">
                                      ×{count.toLocaleString()}
                                    </span>
                                  )}
                                </div>

                                <p className="mt-1 text-[13px] leading-[18.5px] text-zinc-300 [overflow-wrap:anywhere]">
                                  <span className="font-medium text-zinc-200">{head.action}</span>
                                  {inlineDetail && <span className="text-zinc-400"> · {inlineDetail}</span>}
                                  {count > 1 && uniqueDetails.length > 1 && (
                                    <span className="text-zinc-400"> · {uniqueDetails.length.toLocaleString()} variations</span>
                                  )}
                                </p>

                                {/* Subtle chips row */}
                                {(head.project || (head.category === 'signins' && head.ip)) && (
                                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                                    {head.project && (
                                      <span className="inline-flex items-center gap-1 rounded-full bg-white/[0.05] px-2 py-0.5 text-[11px] text-zinc-400">
                                        <Folder className="h-3 w-3 opacity-75" aria-hidden="true" />
                                        {head.project}
                                      </span>
                                    )}
                                    {head.category === 'signins' && head.ip && (
                                      <span className="inline-flex items-center gap-1 rounded-full bg-white/[0.05] px-2 py-0.5 font-mono text-[11px] text-zinc-400">
                                        <Globe className="h-3 w-3 opacity-75" aria-hidden="true" />
                                        {head.ip}
                                      </span>
                                    )}
                                  </div>
                                )}
                              </div>

                              {/* Time + expand chevron */}
                              <div className="mt-0.5 flex shrink-0 items-center gap-1 text-[12px] text-zinc-400 tabular-nums">
                                <span>{formatTime(head.at_ms)}</span>
                                <ChevronRight
                                  className={`h-3.5 w-3.5 text-zinc-500 transition-transform duration-150 ${
                                    isOpen ? 'rotate-90' : 'group-hover:translate-x-0.5'
                                  }`}
                                  aria-hidden="true"
                                />
                              </div>
                            </button>

                            {/* Expanded detail view */}
                            {isOpen && (
                              <div className="border-t border-white/[0.06] bg-black/20 px-3.5 py-3 pl-14 space-y-2.5 text-[12.5px]">
                                {count === 1 ? (
                                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                                    <div className="flex items-start gap-2 text-zinc-300">
                                      <Clock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-zinc-400" aria-hidden="true" />
                                      <div>
                                        <p className="text-[11px] text-zinc-500">Timestamp</p>
                                        <p className="tabular-nums">{formatExact(head.at_ms)}</p>
                                      </div>
                                    </div>
                                    <div className="flex items-start gap-2 text-zinc-300">
                                      <Shield className="mt-0.5 h-3.5 w-3.5 shrink-0 text-zinc-400" aria-hidden="true" />
                                      <div>
                                        <p className="text-[11px] text-zinc-500">User &amp; Role</p>
                                        <p>
                                          <span className="font-mono text-[12px]">@{head.username}</span> · {rInfo.full}
                                        </p>
                                      </div>
                                    </div>
                                    {head.ip && (
                                      <div className="flex items-start gap-2 text-zinc-300">
                                        <Globe className="mt-0.5 h-3.5 w-3.5 shrink-0 text-zinc-400" aria-hidden="true" />
                                        <div>
                                          <p className="text-[11px] text-zinc-500">IP address</p>
                                          <p className="font-mono text-[12px]">{head.ip}</p>
                                        </div>
                                      </div>
                                    )}
                                    {head.project && (
                                      <div className="flex items-start gap-2 text-zinc-300">
                                        <Folder className="mt-0.5 h-3.5 w-3.5 shrink-0 text-zinc-400" aria-hidden="true" />
                                        <div>
                                          <p className="text-[11px] text-zinc-500">Project</p>
                                          <p>{head.project}</p>
                                        </div>
                                      </div>
                                    )}
                                    {head.detail && (
                                      <div className="sm:col-span-2 lg:col-span-3 rounded-xl bg-white/[0.04] px-3 py-2 text-zinc-300 [overflow-wrap:anywhere]">
                                        <p className="text-[11px] text-zinc-500 mb-0.5">Detail</p>
                                        <p>{head.detail}</p>
                                      </div>
                                    )}
                                  </div>
                                ) : (
                                  <div className="space-y-1.5">
                                    <p className="text-[11.5px] font-medium text-zinc-400">
                                      All {count.toLocaleString()} occurrences ({rInfo.full} · <span className="font-mono">@{head.username}</span>)
                                    </p>
                                    <ul className="divide-y divide-white/[0.06] rounded-xl border border-white/[0.06] bg-white/[0.02]">
                                      {group.entries.map((e) => (
                                        <li
                                          key={e.id}
                                          className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 px-3 py-2"
                                        >
                                          <div className="min-w-0 flex-1 text-zinc-300 [overflow-wrap:anywhere]">
                                            <span className="font-medium text-zinc-200">{e.action}</span>
                                            {e.detail && <span className="text-zinc-400"> · {e.detail}</span>}
                                            {e.ip && (
                                              <span className="ml-2 font-mono text-[11px] text-zinc-500">{e.ip}</span>
                                            )}
                                          </div>
                                          <span className="shrink-0 text-[11.5px] text-zinc-400 tabular-nums">
                                            {formatExact(e.at_ms)}
                                          </span>
                                        </li>
                                      ))}
                                    </ul>
                                  </div>
                                )}
                              </div>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                ))}
                  </div>
                )}

                {/* Pagination */}
                {hasMore && nextBefore != null && !failed && (
                  <div className="flex justify-center pt-1 pb-1">
                    <button
                      type="button"
                      disabled={loadingMore}
                      onClick={() => void fetchFeed(nextBefore)}
                      className="apple-press inline-flex items-center gap-2 min-h-[38px] md:min-h-[36px] rounded-full bg-white/[0.06] border border-white/[0.06] px-5 text-[13px] font-medium text-zinc-200 hover:bg-white/[0.1] disabled:opacity-50 transition-colors"
                    >
                      {loadingMore && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                      <span>
                        {loadingMore
                          ? 'Loading…'
                          : remaining > 0
                            ? `Show more · ${remaining.toLocaleString()} remaining`
                            : 'Show more'}
                      </span>
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
