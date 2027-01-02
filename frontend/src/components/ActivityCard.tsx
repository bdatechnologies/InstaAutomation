import { useCallback, useEffect, useMemo, useRef, useState, type ComponentType } from 'react';
import {
  Activity,
  AlertCircle,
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

const PAGE_SIZE = 50;
const SEARCH_DEBOUNCE_MS = 220;

const TIMEFRAMES: { value: string; label: string }[] = [
  { value: '', label: 'All time' },
  { value: '1', label: 'Today' },
  { value: '7', label: 'Last 7 days' },
  { value: '30', label: 'Last 30 days' },
  { value: '180', label: 'Last 180 days' },
];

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
    days: string;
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
  if (params.days) sp.set('days', params.days);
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

const selectCls =
  'w-full appearance-none min-h-[38px] md:min-h-[34px] rounded-xl bg-white/[0.04] border border-white/[0.06] pl-3 pr-8 text-[13px] text-zinc-200 hover:bg-white/[0.07] focus:outline-none focus:ring-2 focus:ring-sky-500/40 transition-colors cursor-pointer';

export function ActivityCard({ names = {} }: { names?: Record<string, string> }) {
  const [searchInput, setSearchInput] = useState('');
  const [q, setQ] = useState('');
  const [category, setCategory] = useState<CategoryFilter>('all');
  const [role, setRole] = useState('all');
  const [username, setUsername] = useState('');
  const [project, setProject] = useState('');
  const [days, setDays] = useState('');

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
      days,
    }),
    [q, category, role, username, project, days],
  );

  const hasAnyFilter = Boolean(
    searchInput.trim() || q.trim() || category !== 'all' || role !== 'all' || username || project || days,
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
    setDays('');
  };

  const handleExport = async () => {
    setExporting(true);
    setExportError(null);
    const qs = buildQuery(activeFilters, false);
    const err = await downloadFile(`/api/audit/export${qs}`);
    setExporting(false);
    if (err) setExportError(err);
  };

  const toggleExpand = (rowId: string) => {
    setExpanded((prev) => ({ ...prev, [rowId]: !prev[rowId] }));
  };

  const dayGroups = useMemo(() => groupByDayAndCollapse(items), [items]);

  const categoryTabs = useMemo<CategoryFilter[]>(
    () => (counts.other > 0 || category === 'other' ? [...CATEGORY_ORDER, 'other'] : CATEGORY_ORDER),
    [counts.other, category],
  );

  const roleOptions = useMemo(() => {
    if (facets.roles.length > 0) return facets.roles;
    return DEFAULT_ROLE_OPTIONS.map((r) => ({ ...r, count: 0 }));
  }, [facets.roles]);

  const remaining = Math.max(0, totalMatched - items.length);

  return (
    <section
      aria-label="Activity"
      className="bg-white/[0.04] border border-white/[0.06] rounded-[22px] p-5 md:p-6 space-y-4"
    >
      {/* Header */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <h3 className="text-[16px] font-semibold tracking-tight text-white">Activity</h3>
            {loadedOnce && !loading && (
              <span className="inline-flex items-center gap-1 rounded-full bg-white/[0.06] px-2 py-0.5 text-[11px] font-medium text-zinc-300 tabular-nums">
                {totalMatched.toLocaleString()} {totalMatched === 1 ? 'event' : 'events'}
              </span>
            )}
            {loading && loadedOnce && (
              <Loader2 className="h-3.5 w-3.5 animate-spin text-zinc-400" aria-label="Refreshing" />
            )}
          </div>
          <p className="mt-0.5 text-[13px] text-zinc-400">Sign-ins and important changes, kept for 180 days.</p>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {loadedOnce && (counts.deletes > 0 || counts.signins > 0) && (
            <div className="hidden lg:flex items-center gap-3 mr-1 text-[12px] text-zinc-400 tabular-nums">
              {counts.deletes > 0 && (
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-1.5 w-1.5 rounded-full bg-rose-400" aria-hidden="true" />
                  <span className="text-rose-300 font-medium">{counts.deletes}</span>{' '}
                  {counts.deletes === 1 ? 'delete' : 'deletes'}
                </span>
              )}
              {counts.signins > 0 && (
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />
                  <span className="text-zinc-200 font-medium">{counts.signins}</span>{' '}
                  {counts.signins === 1 ? 'sign-in' : 'sign-ins'}
                </span>
              )}
            </div>
          )}

          <button
            type="button"
            onClick={() => void handleExport()}
            disabled={exporting || (loadedOnce && totalMatched === 0)}
            className="apple-press inline-flex items-center justify-center gap-1.5 min-h-[38px] md:min-h-[34px] rounded-full bg-white/[0.06] border border-white/[0.06] px-3.5 text-[12.5px] font-medium text-zinc-200 hover:bg-white/[0.1] disabled:opacity-45 disabled:cursor-not-allowed transition-colors"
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
                {count}
              </span>
            </button>
          );
        })}
      </div>

      {/* Filter bar */}
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-[minmax(200px,1.5fr)_repeat(4,minmax(125px,1fr))]">
        {/* Search */}
        <div className="relative sm:col-span-2 lg:col-span-1">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400"
            aria-hidden="true"
          />
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="Search action, person, project, IP…"
            aria-label="Search activity"
            className="w-full min-h-[38px] md:min-h-[34px] rounded-xl bg-white/[0.04] border border-white/[0.06] pl-8.5 pr-8 text-[13px] text-white placeholder-zinc-500 hover:bg-white/[0.06] focus:outline-none focus:ring-2 focus:ring-sky-500/40 transition-colors"
          />
          {searchInput && (
            <button
              type="button"
              onClick={() => {
                setSearchInput('');
                setQ('');
              }}
              aria-label="Clear search"
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1 text-zinc-400 hover:bg-white/[0.08] hover:text-zinc-200"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        {/* Role */}
        <div className="relative">
          <select
            value={role}
            onChange={(e) => setRole(e.target.value)}
            aria-label="Filter by role"
            className={selectCls}
          >
            <option value="all" className="bg-[#18191d] text-zinc-100">
              All roles
            </option>
            {roleOptions.map((r) => (
              <option key={r.value} value={r.value} className="bg-[#18191d] text-zinc-100">
                {r.label}
                {r.count > 0 ? ` (${r.count})` : ''}
              </option>
            ))}
          </select>
          <ChevronDown
            className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400"
            aria-hidden="true"
          />
        </div>

        {/* Person */}
        <div className="relative">
          <select
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            aria-label="Filter by person"
            className={selectCls}
          >
            <option value="" className="bg-[#18191d] text-zinc-100">
              All people
            </option>
            {facets.people.map((p) => (
              <option key={p.username} value={p.username} className="bg-[#18191d] text-zinc-100">
                {p.display_name || names[p.username] || p.username}
                {p.count > 0 ? ` (${p.count})` : ''}
              </option>
            ))}
          </select>
          <ChevronDown
            className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400"
            aria-hidden="true"
          />
        </div>

        {/* Project */}
        <div className="relative">
          <select
            value={project}
            onChange={(e) => setProject(e.target.value)}
            aria-label="Filter by project"
            className={selectCls}
          >
            <option value="" className="bg-[#18191d] text-zinc-100">
              All projects
            </option>
            {facets.projects.map((p) => (
              <option key={p.name} value={p.name} className="bg-[#18191d] text-zinc-100">
                {p.name}
                {p.count > 0 ? ` (${p.count})` : ''}
              </option>
            ))}
          </select>
          <ChevronDown
            className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400"
            aria-hidden="true"
          />
        </div>

        {/* Timeframe */}
        <div className="relative">
          <select
            value={days}
            onChange={(e) => setDays(e.target.value)}
            aria-label="Filter by timeframe"
            className={selectCls}
          >
            {TIMEFRAMES.map((tf) => (
              <option key={tf.value || 'all'} value={tf.value} className="bg-[#18191d] text-zinc-100">
                {tf.label}
              </option>
            ))}
          </select>
          <ChevronDown
            className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400"
            aria-hidden="true"
          />
        </div>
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
                Try broadening your search, timeframe, role, or project selection.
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

      {/* Day-grouped timeline */}
      {dayGroups.length > 0 && (
        <div className={`space-y-4 transition-opacity duration-150 ${loading && loadedOnce ? 'opacity-60' : 'opacity-100'}`}>
          {dayGroups.map((day) => (
            <div key={day.dayKey}>
              <div className="mb-1.5 flex items-center justify-between px-1">
                <h4 className="text-[11.5px] font-semibold uppercase tracking-[0.06em] text-zinc-400">
                  {day.label}
                </h4>
                <span className="text-[11px] text-zinc-500 tabular-nums">
                  {day.totalEvents} {day.totalEvents === 1 ? 'event' : 'events'}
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
                                ×{count}
                              </span>
                            )}
                          </div>

                          <p className="mt-1 text-[13px] leading-[18.5px] text-zinc-300 [overflow-wrap:anywhere]">
                            <span className="font-medium text-zinc-200">{head.action}</span>
                            {inlineDetail && <span className="text-zinc-400"> · {inlineDetail}</span>}
                            {count > 1 && uniqueDetails.length > 1 && (
                              <span className="text-zinc-400"> · {uniqueDetails.length} variations</span>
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
                                All {count} occurrences ({rInfo.full} · <span className="font-mono">@{head.username}</span>)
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
        <div className="flex justify-center pt-1">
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
    </section>
  );
}
