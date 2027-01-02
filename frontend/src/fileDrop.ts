import { useLayoutEffect, useRef, useState } from 'react';

/**
 * Files dragged or pasted into a part of a page marked `data-files-here="<name>"`. The listeners
 * are on the window, so pages pay nothing while no file is being dragged.
 */

const hasFiles = (e: DragEvent) => Boolean(e.dataTransfer?.types.includes('Files'));

let ownDrag = false; // a picture of the app itself being dragged also counts as "Files" in Chrome

/** A file dropped next to the right spot would open in the tab, and the app would be gone. */
export function guardFileDrops() {
  const stop = (e: DragEvent) => {
    if (e.defaultPrevented || !hasFiles(e)) return;
    if (e.target instanceof HTMLInputElement && e.target.type === 'file') return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'none';
  };
  window.addEventListener('dragover', stop);
  window.addEventListener('drop', stop);
  window.addEventListener('dragstart', () => { ownDrag = true; }, true);
  window.addEventListener('dragend', () => { ownDrag = false; }, true);
}

/** What was dropped, without the folders: the browser hands those over as broken files. */
function dropped(data: DataTransfer): { files: File[]; folders: number } {
  const files: File[] = [];
  let folders = 0;
  for (const item of Array.from(data.items)) {
    if (item.kind !== 'file') continue;
    if (item.webkitGetAsEntry?.()?.isDirectory) {
      folders += 1;
      continue;
    }
    const file = item.getAsFile();
    if (file) files.push(file);
  }
  return { files, folders };
}

/** Copied cells of Excel or Word come as text and a picture of it: those stay text. */
function pasted(data: DataTransfer | null): File[] {
  const files = Array.from(data?.files ?? []);
  const text = data?.getData('text/plain').trim() ?? '';
  // Macs add the name of a copied file as text.
  return !text || files.some((f) => text.split(/[\r\n]+/).includes(f.name)) ? files : [];
}

/** Returns true while files are held over the spot. */
export function useFileDrop(
  name: string,
  onFiles: (files: File[], folders: number) => void,
  options: { paste?: boolean } = {},
): boolean {
  const [over, setOver] = useState(false);
  const latest = useRef(onFiles);
  useLayoutEffect(() => {
    latest.current = onFiles;
  });
  const { paste = false } = options;
  useLayoutEffect(() => {
    const inside = (t: EventTarget | null) => t instanceof Element && Boolean(t.closest(`[data-files-here="${name}"]`));
    let gone = 0;
    const leave = () => {
      window.clearTimeout(gone);
      setOver(false);
    };
    const onOver = (e: DragEvent) => {
      if (ownDrag || !hasFiles(e)) return;
      if (!inside(e.target)) {
        leave();
        return;
      }
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
      setOver(true);
      // Browsers repeat this event while dragging; when it stops coming, the drag is over.
      window.clearTimeout(gone);
      gone = window.setTimeout(leave, 1000);
    };
    const onLeave = (e: DragEvent) => {
      if (!e.relatedTarget) leave();
    };
    const onDrop = (e: DragEvent) => {
      leave();
      if (ownDrag || !hasFiles(e) || !e.dataTransfer || !inside(e.target)) return;
      e.preventDefault();
      const { files, folders } = dropped(e.dataTransfer);
      if (files.length || folders) latest.current(files, folders);
    };
    const onPaste = (e: ClipboardEvent) => {
      if (e.defaultPrevented) return;
      const at = e.target instanceof Element ? e.target : null;
      const typing = at?.closest('input, textarea, [contenteditable="true"]');
      // Without a click in a box first it works too, but not from a box or window elsewhere.
      if (!inside(at) && (typing || document.querySelector('[role="dialog"], [aria-modal="true"]'))) return;
      const files = pasted(e.clipboardData);
      if (!files.length) return;
      e.preventDefault();
      latest.current(files, 0);
    };
    window.addEventListener('dragover', onOver);
    window.addEventListener('dragleave', onLeave);
    window.addEventListener('drop', onDrop);
    if (paste) window.addEventListener('paste', onPaste);
    return () => {
      window.clearTimeout(gone);
      window.removeEventListener('dragover', onOver);
      window.removeEventListener('dragleave', onLeave);
      window.removeEventListener('drop', onDrop);
      window.removeEventListener('paste', onPaste);
    };
  }, [name, paste]);
  return over;
}
