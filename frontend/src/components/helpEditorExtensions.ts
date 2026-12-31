import { Node, mergeAttributes, type Editor, type JSONContent } from '@tiptap/core';

export type CalloutKind = 'info' | 'tip' | 'warning';

declare module '@tiptap/core' {
  interface Commands<ReturnType> {
    callout: {
      /** Wrap the selection in a coloured box, or unwrap it if it's already that kind. */
      toggleCallout: (kind: CalloutKind) => ReturnType;
    };
    videoEmbed: {
      setVideo: (src: string) => ReturnType;
    };
  }
}

/**
 * Adds a picture or video and puts the cursor on the line under it. Left to itself the editor keeps
 * the new item selected, so the next picture, video or typed letter would replace it.
 */
export function insertBlock(editor: Editor, node: JSONContent, pos?: number) {
  const { selection } = editor.state;
  const at = pos ?? ('node' in selection ? selection.to : null);
  if (at === null) editor.chain().focus().insertContent(node).run();
  else editor.chain().focus().insertContentAt(at, node).run();
  const now = editor.state.selection;
  if (!('node' in now)) return;
  const next = editor.state.doc.nodeAt(now.to);
  if (next?.isTextblock) editor.chain().setTextSelection(now.to + 1).run();
  else editor.chain().insertContentAt(now.to, { type: 'paragraph' }).setTextSelection(now.to + 1).run();
}

/** A coloured note box: `<div data-callout="tip">…</div>`. */
export const Callout = Node.create({
  name: 'callout',
  group: 'block',
  content: 'block+',
  defining: true,
  addAttributes() {
    return {
      kind: {
        default: 'info',
        parseHTML: (el) => el.getAttribute('data-callout') || 'info',
        renderHTML: (attrs) => ({ 'data-callout': attrs.kind }),
      },
    };
  },
  parseHTML() {
    return [{ tag: 'div[data-callout]' }];
  },
  renderHTML({ HTMLAttributes }) {
    return ['div', mergeAttributes(HTMLAttributes), 0];
  },
  addCommands() {
    return {
      toggleCallout:
        (kind) =>
        ({ editor, commands }) => {
          if (editor.isActive('callout', { kind })) return commands.lift('callout');
          if (editor.isActive('callout')) return commands.updateAttributes('callout', { kind });
          return commands.wrapIn('callout', { kind });
        },
    };
  },
});

/** "90", "90s" or "1m30s" in a YouTube link: the second to start at. */
function startSecond(url: URL): number {
  const t = url.searchParams.get('t') || url.searchParams.get('start') || '';
  const m = t.match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$/);
  return m ? Number(m[1] || 0) * 3600 + Number(m[2] || 0) * 60 + Number(m[3] || 0) : 0;
}

/** Turns a normal YouTube / Vimeo / Loom link into its embeddable address. */
export function toEmbedUrl(raw: string): string | null {
  const link = raw.trim();
  let url: URL;
  try {
    // Links are often copied without the https:// in front.
    url = new URL(/^https?:\/\//i.test(link) ? link : `https://${link}`);
  } catch {
    return null;
  }
  const host = url.hostname.replace(/^www\./, '');
  if (['youtu.be', 'youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtube-nocookie.com'].includes(host)) {
    const id =
      host === 'youtu.be'
        ? url.pathname.slice(1).split('/')[0]
        : url.searchParams.get('v') || url.pathname.match(/^\/(?:embed|shorts|live)\/([\w-]+)/)?.[1];
    if (!id || !/^[\w-]+$/.test(id)) return null;
    const start = startSecond(url);
    return `https://www.youtube.com/embed/${id}${start ? `?start=${start}` : ''}`;
  }
  if (host === 'vimeo.com') {
    // An unlisted video has a second code after its number; without it the video won't play.
    const [, id, code] = url.pathname.match(/^\/(\d+)(?:\/(\w+))?/) ?? [];
    return id ? `https://player.vimeo.com/video/${id}${code ? `?h=${code}` : ''}` : null;
  }
  if (host === 'player.vimeo.com') return `https://player.vimeo.com${url.pathname}`;
  if (host === 'loom.com') {
    const id = url.pathname.match(/^\/(?:share|embed)\/([\w-]+)/)?.[1];
    return id ? `https://www.loom.com/embed/${id}` : null;
  }
  return null;
}

/** A YouTube, Vimeo or Loom video. */
export const VideoEmbed = Node.create({
  name: 'videoEmbed',
  group: 'block',
  atom: true,
  draggable: true,
  addAttributes() {
    return { src: { default: null } };
  },
  parseHTML() {
    return [{ tag: 'iframe[src]' }];
  },
  renderHTML({ HTMLAttributes }) {
    return ['iframe', mergeAttributes(HTMLAttributes, { allowfullscreen: 'true' })];
  },
  addCommands() {
    return {
      setVideo:
        (src) =>
        ({ commands }) =>
          commands.insertContent({ type: this.name, attrs: { src } }),
    };
  },
});
