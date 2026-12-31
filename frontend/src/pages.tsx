import { Component, Suspense, lazy, useState, type ComponentType, type ReactNode } from 'react';
import { BoneApp, PageShapes } from './components/Skeleton';

/* The pages that bring something large along (the flow editor's diagram, the article editor) or that few
   people open (banners).
   Everything else is in the app itself. These come beside it when their page is the one being
   opened, and otherwise when the browser has nothing to do, so a click never waits for them. */

// If a new deploy replaced the hashed chunk on the server while this tab was open,
// reload once cleanly instead of crashing to a blank screen.
const CHUNK_RELOAD_KEY = 'ha:chunk-reloaded';
const reloadOnce = (err: unknown): Promise<never> => {
  try {
    const last = Number(sessionStorage.getItem(CHUNK_RELOAD_KEY) || '0');
    if (!last || Date.now() - last > 15_000) {
      sessionStorage.setItem(CHUNK_RELOAD_KEY, String(Date.now()));
      window.location.reload();
      return new Promise<never>(() => {});
    }
  } catch {
    // Fall through to ChunkErrorBoundary if storage is unavailable.
  }
  throw err;
};

class ChunkErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    if (this.state.failed) {
      return (
        <div className="py-16 px-4 text-center space-y-3">
          <p className="text-sm text-zinc-300">A newer version of HelpAssist is available or the page failed to load.</p>
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="px-4 py-2 rounded-xl bg-[#0a84ff] text-white text-xs font-medium hover:brightness-110 transition"
          >
            Reload page
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

function laterPage<P extends object>(load: () => Promise<ComponentType<P>>) {
  let ready: ComponentType<P> | null = null;
  let asked: Promise<ComponentType<P>> | null = null;
  const preload = () => {
    asked ??= load().then(
      (page) => {
        try {
          sessionStorage.removeItem(CHUNK_RELOAD_KEY);
        } catch {
          // Ignore storage errors in private browsing.
        }
        return (ready = page);
      },
      (err) => {
        asked = null; // the next one starts again
        throw err;
      },
    );
    return asked;
  };
  const Waiting = lazy(() => preload().then((page) => ({ default: page }), reloadOnce)) as unknown as ComponentType<P>;
  const Page = (props: P) => {
    // Already here: drawn at once, like any other page.
    const [Shown] = useState<ComponentType<P>>(() => ready ?? Waiting);
    return (
      <ChunkErrorBoundary>
        <Suspense fallback={window.location.pathname.startsWith('/flows/') ? <BoneApp /> : <PageShapes title />}>
          <Shown {...props} />
        </Suspense>
      </ChunkErrorBoundary>
    );
  };
  return Object.assign(Page, { preload });
}

export const AutomationsPage = laterPage(() => import('./components/AutomationsPage').then((m) => m.AutomationsPage));
export const BannersPage = laterPage(() => import('./components/BannersPage').then((m) => m.BannersPage));
export const FlowEditor = laterPage(() => import('./components/FlowEditor').then((m) => m.FlowEditor));
export const HelpCenterPage = laterPage(() => import('./components/HelpCenterPage').then((m) => m.HelpCenterPage));
export const UpdatesPage = laterPage(() => import('./components/UpdatesPage').then((m) => m.UpdatesPage));

const LATER: [path: string, page: { preload: () => Promise<unknown> }][] = [
  ['/automations/instagram', AutomationsPage],
  ['/flows/', FlowEditor],
  ['/help-center', HelpCenterPage],
  ['/settings/updates', UpdatesPage],
  ['/settings/banners', BannersPage],
];

/** The page being opened starts downloading together with the app, not after it. */
export function preloadPageAt(path: string): void {
  for (const [start, page] of LATER) if (path.startsWith(start)) page.preload().catch(() => undefined);
}

/** The others, one after another, once everything on screen is done. Returns how to stop. */
export function preloadOtherPages(): () => void {
  let stopped = false;
  const quiet = () =>
    new Promise<void>((go) => {
      if ('requestIdleCallback' in window) window.requestIdleCallback(() => go(), { timeout: 5000 });
      else setTimeout(go, 300); // Safari
    });
  const timer = window.setTimeout(async () => {
    for (const [, page] of LATER) {
      await quiet();
      if (stopped) return;
      await page.preload().catch(() => undefined);
    }
  }, 2500);
  return () => {
    stopped = true;
    window.clearTimeout(timer);
  };
}
