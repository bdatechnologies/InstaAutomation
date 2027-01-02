import { useCallback, useLayoutEffect, useRef } from 'react';

/**
 * Work that isn't saved or sent yet stays when its page is left (the menu, another project, the
 * browser's Back, a refresh). It belongs to one person and one project, in this tab only, and a
 * sign-out forgets it.
 */

const PREFIX = 'instaflow.kept.';
const memory = new Map<string, unknown>();
let owner = '';
let open = false;

/** Whose work it is: called before any page is drawn. */
export function setWorkOwner(username: string): void {
  owner = username;
  open = true;
}

export const workKey = (what: string, projectId: number): string => `${PREFIX}${owner}.${projectId}.${what}`;

export function readWork<T>(key: string): T | null {
  if (memory.has(key)) return memory.get(key) as T;
  try {
    return JSON.parse(sessionStorage.getItem(key) ?? 'null') as T | null;
  } catch {
    return null; // storage blocked
  }
}

export function writeWork(key: string, work: unknown): void {
  if (!open) return;
  if (work === null) memory.delete(key);
  else memory.set(key, work);
  try {
    if (work === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify(work));
  } catch {
    // Blocked or full: it still survives everything but a refresh.
  }
}

/** Inbox files waiting for Send, per project and chat. Files can't be kept through a refresh. */
export const heldFiles = new Map<string, Record<string, File[]>>();

/** Signed out: nothing is left for whoever uses this computer next. */
export function forgetWork(): void {
  open = false;
  memory.clear();
  live.clear();
  heldFiles.clear();
  try {
    Object.keys(sessionStorage)
      .filter((k) => k.startsWith(PREFIX))
      .forEach((k) => sessionStorage.removeItem(k));
  } catch {
    /* storage blocked */
  }
}

/** One object per key that its page changes in place, so a page opened twice in a row never sees
 *  an old copy (a reply that was already sent). It is written down only when the tab is hidden. */
const live = new Map<string, Record<string, unknown>>();
export function liveWork<T>(key: string): Record<string, T> {
  let found = live.get(key);
  if (!found) live.set(key, (found = { ...readWork<Record<string, unknown>>(key) }));
  return found as Record<string, T>;
}
const writeLive = () => live.forEach((work, key) => writeWork(key, Object.keys(work).length ? work : null));
window.addEventListener('pagehide', writeLive);
document.addEventListener('visibilitychange', () => document.visibilityState === 'hidden' && writeLive());

/**
 * For a form with a Save button. `work` gives what isn't saved yet, or null; it is kept when the
 * form goes away. Read it back with readWork before this runs: opening the form clears it.
 */
export function useKeepOnLeave<T>(key: string, work: () => T | null) {
  const latest = useRef(work);
  latest.current = work;
  const saving = useRef(false);
  const gone = useRef(false);
  const left = useRef<T | null>(null);
  const keep = useCallback(() => {
    // Read now: a text editor is closed a moment later and can't be read any more.
    const unsaved = latest.current();
    if (saving.current) left.current = unsaved;
    else writeWork(key, unsaved);
  }, [key]);
  useLayoutEffect(() => {
    gone.current = false;
    writeWork(key, null);
    const back = (e: PageTransitionEvent) => e.persisted && writeWork(key, null);
    window.addEventListener('pagehide', keep);
    window.addEventListener('pageshow', back);
    return () => {
      window.removeEventListener('pagehide', keep);
      window.removeEventListener('pageshow', back);
      gone.current = true;
      keep();
    };
  }, [key, keep]);
  /** Runs a save (true: it worked). Left meanwhile, the work is kept only if it didn't. */
  return useCallback(
    async (save: () => Promise<boolean>) => {
      saving.current = true;
      left.current = null;
      let ok = false;
      try {
        ok = await save();
      } finally {
        saving.current = false;
        if (!ok && gone.current && left.current) writeWork(key, left.current);
      }
    },
    [key],
  );
}
