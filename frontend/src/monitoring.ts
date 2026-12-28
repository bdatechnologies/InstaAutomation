// OpenObserve browser monitoring. main.tsx imports this only when VITE_OO_RUM_TOKEN is set.
import { openobserveLogs } from '@openobserve/browser-logs';
import { openobserveRum } from '@openobserve/browser-rum';

const oo = {
  clientToken: import.meta.env.VITE_OO_RUM_TOKEN,
  site: 'monitor.bdatech.in',
  organizationIdentifier: '3N9TEaKK6a73TKb6L4Xprz70mkp',
  service: 'helpassist-web',
  env: import.meta.env.VITE_OO_ENV || import.meta.env.MODE,
  apiVersion: 'v1' as const,
};
// Searches, signed media links and the set-password token sit after the ? or #.
const bare = (text: string) => text.replace(/(https?:\/\/[^\s?#"']+)[?#][^\s"')]*/g, '$1');
const bareView = (view: { url?: string; referrer?: string }) => {
  if (view.url) view.url = bare(view.url);
  if (view.referrer) view.referrer = bare(view.referrer);
};

// Chats are on screen: no session replay, and 'mask' keeps clicked text out of action names.
openobserveRum.init({
  ...oo,
  applicationId: 'helpassist-web',
  sessionSampleRate: 100,
  sessionReplaySampleRate: 0,
  defaultPrivacyLevel: 'mask',
  trackResources: true,
  trackLongTasks: true,
  trackUserInteractions: true,
  allowedTracingUrls: [{ match: window.location.origin, propagatorTypes: ['tracecontext'] }],
  beforeSend: (event) => {
    bareView(event.view);
    const lcp = event.type === 'view' ? event.view.performance?.lcp : undefined;
    if (lcp?.resource_url) lcp.resource_url = bare(lcp.resource_url);
    if (event.type === 'resource') event.resource.url = bare(event.resource.url);
    if (event.type === 'error') {
      event.error.message = bare(event.error.message);
      if (event.error.stack) event.error.stack = bare(event.error.stack);
    }
    return true;
  },
});
openobserveLogs.init({
  ...oo,
  forwardErrorsToLogs: true,
  beforeSend: (log) => {
    bareView(log.view);
    log.message = bare(log.message);
    if (log.http) {
      log.http.url = bare(log.http.url);
      delete log.error; // the server's whole answer
    }
    return true;
  },
});
