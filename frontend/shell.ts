import { readFileSync } from 'node:fs';
import type { Plugin } from 'vite';
import { PLACES, wholeLook } from './src/shapes';

/* Writes the loading shapes into the page itself: on a slow connection they are there before any
   other file is. One page per look (src/shapes.ts), all otherwise the same as index.html; the
   server sends the one that fits the address (app/core/shell.py). BoneApp in
   src/components/Skeleton.tsx draws the same picture and takes over. */

// Someone who chose light must not see dark shapes first, nor a narrow menu when theirs is open.
// As in src/theme.ts, App.tsx and TicketsPage.tsx. The server allows exactly this script, by its
// fingerprint.
const choices = `<script>try{let l=localStorage,d=document.documentElement.dataset,t=l.getItem('instaflow_theme');if(t==='light'||(t==='system'&&!matchMedia('(prefers-color-scheme: dark)').matches))d.theme='light';if(l.getItem('instaflow_sidebar')==='open')d.side='open';if(l.getItem('instaflow.tickets.view')==='reports')d.tickets='reports'}catch{}</script>`;

export function loadingShell(): Plugin {
  return {
    name: 'loading-shell',
    apply: 'build',
    enforce: 'post',
    generateBundle(_, bundle) {
      const page = bundle['index.html'];
      if (page?.type !== 'asset') return this.error('No index.html to put the loading shapes in.');
      const html = String(page.source);
      const styles = html.match(/<link rel="stylesheet"[^>]*>/g) ?? [];
      const root = '<div id="root"></div>';
      if (!styles.length || !html.includes(root)) return this.error('index.html changed: update shell.ts.');
      const css = readFileSync(new URL('./src/shapes.css', import.meta.url), 'utf8')
        .replace(/\/\*[\s\S]*?\*\//g, '')
        .replace(/\r?\n/g, '');
      this.emitFile({ type: 'asset', fileName: 'shell/looks.json', source: JSON.stringify(PLACES) });
      for (const name of new Set(Object.values(PLACES))) {
        const shell = `${choices}<style>${css}</style><div id="shell" class="sk" style="--in:-1060ms;--breathe:1500ms" role="status" aria-label="Loading">${wholeLook(name)}</div>`;
        // Styles in the head hold up the first paint. After the shapes they don't, and the app still waits for them.
        let out = html.replace(root, () => `<div id="root">${shell}</div>\n    ${styles.join('\n    ')}`);
        for (const link of styles) out = out.replace(link, link.replace('rel="stylesheet"', 'rel="preload" as="style"'));
        this.emitFile({ type: 'asset', fileName: `shell/${name}.html`, source: out });
      }
    },
  };
}
