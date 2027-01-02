import { useState } from 'react';
import { FileText, Film, Image as ImageIcon, Paperclip, X } from 'lucide-react';
import { useFileDrop } from '../fileDrop';
import { fileTooBig } from '../outbox';

/** A picked, pasted or dropped file above the reply box: it goes out when Send is pressed. */
export interface WaitingFile {
  id: number;
  file: File;
  /** For photos: the picture itself. */
  preview?: string;
}

export const MAX_WAITING = 10;
const DOCUMENTS = /\.(pdf|docx?|xlsx?|pptx?|csv|txt|zip)$/i; // as in app/services/media/attachments.py

let nextId = 1;
export const waitingFile = (file: File): WaitingFile => ({
  id: nextId++,
  file,
  preview: file.type.startsWith('image/') ? URL.createObjectURL(file) : undefined,
});
export const letGo = (files: WaitingFile[]) =>
  files.forEach((f) => f.preview && URL.revokeObjectURL(f.preview));

const short = (name: string) => (name.length > 40 ? `${name.slice(0, 28)}…${name.slice(-9)}` : name);

/** What is wrong with this file, or null. The server checks the same again. */
function wontSend(file: File): string | null {
  if (!file.size) return `“${short(file.name)}” is empty.`;
  const tooBig = fileTooBig(file);
  return tooBig && `“${short(file.name)}”: ${tooBig}`;
}

/** The files that can wait for Send, and what to say about the others. */
export function sortFiles(files: File[], folders: number, room: number): { good: File[]; problem: string } {
  const good: File[] = [];
  const problems: string[] = [];
  const wrong: string[] = [];
  for (const file of files) {
    if (!/^(image|video|audio)\//.test(file.type) && !DOCUMENTS.test(file.name)) {
      wrong.push(`“${short(file.name)}”`);
      continue;
    }
    const why = wontSend(file);
    if (why) problems.push(why);
    else good.push(file);
  }
  if (wrong.length) {
    const names = wrong.length > 2 ? `${wrong[0]} and ${wrong.length - 1} more` : wrong.join(' and ');
    problems.unshift(`${names} can’t be sent. Use a photo, video, PDF, Word, Excel, PowerPoint, CSV, TXT or ZIP file.`);
  }
  if (folders) problems.unshift('Folders can’t be attached. Open the folder and pick the files in it.');
  if (good.length > room) {
    good.length = Math.max(0, room);
    problems.unshift(`You can attach ${MAX_WAITING} files at a time.`);
  }
  const more = problems.length - 2;
  return { good, problem: problems.slice(0, 2).join(' ') + (more > 0 ? ` And ${more} more.` : '') };
}

const size = (bytes: number) =>
  bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

function Thumb({ item }: { item: WaitingFile }) {
  const [broken, setBroken] = useState(false); // a kind of photo this browser can't draw
  if (item.preview && !broken) {
    return (
      <img src={item.preview} alt="" draggable={false} onError={() => setBroken(true)} className="w-10 h-10 rounded-[9px] object-cover bg-white/[0.06] shrink-0" />
    );
  }
  const Icon = item.file.type.startsWith('image/') ? ImageIcon : item.file.type.startsWith('video/') ? Film : FileText;
  return (
    <span className="w-10 h-10 rounded-[9px] bg-white/[0.06] text-zinc-400 flex items-center justify-center shrink-0">
      <Icon className="w-[18px] h-[18px]" />
    </span>
  );
}

export function WaitingFiles({ files, note, onRemove }: { files: WaitingFile[]; note: boolean; onRemove: (id: number) => void }) {
  if (!files.length) return null;
  return (
    <div className="pb-2">
      <ul aria-label="Files to send" className={`flex flex-wrap gap-1.5 max-h-[156px] overflow-y-auto no-scrollbar ${note ? 'opacity-50' : ''}`}>
        {files.map((f) => (
          <li key={f.id} className="flex items-center gap-2 p-1 pr-1.5 w-[204px] max-w-full rounded-[13px] bg-white/[0.05] border border-white/[0.07]">
            <Thumb item={f} />
            <span className="min-w-0 flex-1" title={f.file.name}>
              <span className="block truncate text-[12px] leading-tight text-zinc-100">{f.file.name}</span>
              <span className="block text-[11px] leading-tight text-zinc-400 mt-0.5">{size(f.file.size)}</span>
            </span>
            <button
              type="button"
              onClick={() => onRemove(f.id)}
              aria-label={`Remove ${f.file.name}`}
              className="w-6 h-6 rounded-full flex items-center justify-center text-zinc-400 hover:text-white hover:bg-white/[0.1] shrink-0"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </li>
        ))}
      </ul>
      {note && <p className="pt-1.5 text-[11px] text-amber-300/90">These wait for your next reply. They aren’t part of the note.</p>}
    </div>
  );
}

/** Lies over the reply box while files are held over the chat. Its own component, so dragging
 * never redraws the Inbox. */
export function DropHere({ note, onFiles }: { note: boolean; onFiles: (files: File[], folders: number) => void }) {
  const over = useFileDrop('chat', onFiles, { paste: true });
  if (!over) return null;
  return (
    <div className="pointer-events-none absolute inset-0 z-30 rounded-[22px] bg-[#191a1e] border-2 border-dashed border-[#0a84ff] flex items-center justify-center gap-2 text-[14px] font-medium text-white">
      <Paperclip className="w-4 h-4 text-[#0a84ff]" />
      {note ? 'Notes can only have text' : 'Drop to attach'}
    </div>
  );
}
