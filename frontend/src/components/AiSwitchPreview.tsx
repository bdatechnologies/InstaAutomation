import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { ArrowUp, BookOpen, Bot, FileText, Lock, Mic, Paperclip, Pencil, Play, ScrollText, Smile, Sparkles, Ticket, Wand2, Zap } from 'lucide-react';

import type { AiKey } from './AiSettings';

const OPEN_AFTER = 140; // the mouse only passing over opens nothing
const OFF_AT = 1300;
const ON_AT = 3300;
const ico = 'w-3.5 h-3.5';
const box = 'rounded-xl border border-white/[0.06] bg-white/[0.05]';
const moves = 'transition-[opacity,scale] duration-300 ease-[var(--pop)] motion-reduce:transition-none';

/** Something AI adds: it shrinks away when AI goes off. */
function Goes({ on, order = 0, children }: { on: boolean; order?: number; children: ReactNode }) {
  return (
    <span style={{ transitionDelay: `${order * 45}ms` }} className={`inline-flex text-violet-300 ${moves} ${on ? '' : 'opacity-0 scale-50'}`}>
      {children}
    </span>
  );
}

/** One place, two versions: with the switch on, and off. Both keep their room, so nothing jumps. */
function Swap({ on, yes, no, className = '' }: { on: boolean; yes: ReactNode; no: ReactNode; className?: string }) {
  return (
    <span className={`grid ${className}`}>
      <span className={`[grid-area:1/1] ${moves} ${on ? 'delay-100' : 'opacity-0 scale-95'}`}>{yes}</span>
      <span className={`[grid-area:1/1] ${moves} ${on ? 'opacity-0 scale-95' : 'delay-100'}`}>{no}</span>
    </span>
  );
}

const Customer = ({ children }: { children: ReactNode }) => (
  <p className="w-fit max-w-[85%] rounded-2xl rounded-bl-md bg-white/[0.09] px-3 py-1.5 text-[12px] text-zinc-100">{children}</p>
);
const Reply = ({ children, by }: { children: ReactNode; by: ReactNode }) => (
  <span className="flex flex-col items-end gap-1">
    <span className="rounded-2xl rounded-br-md bg-emerald-500/20 px-3 py-1.5 text-[12px] text-emerald-300">{children}</span>
    <span className="inline-flex items-center gap-1 text-[10.5px] text-zinc-400">{by}</span>
  </span>
);

const SCENES: Record<AiKey, { on: string; off: string; Scene: (p: { on: boolean }) => ReactNode }> = {
  ai_chatbot: {
    on: 'AI words the answer to fit the question.',
    off: 'It still answers, in your saved words.',
    Scene: ({ on }) => (
      <div className="space-y-2">
        <Customer>Trial kitne din ka hai?</Customer>
        <Swap
          on={on}
          yes={<Reply by={<><Sparkles className="w-3 h-3 text-violet-300" /> Worded by AI</>}>Free trial 14 din ka hai.</Reply>}
          no={<Reply by={<><BookOpen className="w-3 h-3" /> Your saved words</>}>The free trial is 14 days.</Reply>}
        />
      </div>
    ),
  },
  ai_inbox: {
    on: 'Your team sees the purple AI tools.',
    off: 'Only the AI tools go. The rest stays.',
    Scene: ({ on }) => (
      <div className="space-y-2">
        <div className={`${box} px-2.5 py-2`}>
          <p className="text-[11px] text-zinc-500">Reply to visitor…</p>
          <div className="mt-2.5 flex items-center gap-2 text-zinc-400">
            <Paperclip className={ico} /><Lock className={ico} /><Zap className={ico} /><Smile className={ico} /><BookOpen className={ico} />
            <Goes on={on}><Sparkles className={ico} /></Goes>
            <Goes on={on} order={1}><Wand2 className={ico} /></Goes>
            <Goes on={on} order={2}><ScrollText className={ico} /></Goes>
            <span className="flex-1" />
            <Mic className={ico} /><Bot className={ico} />
            <span className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-white/[0.1]"><ArrowUp className="w-3 h-3" /></span>
          </div>
        </div>
        <div className={`${box} flex items-center gap-2 px-2.5 py-2 text-[11.5px]`}>
          <Ticket className={`${ico} text-zinc-400`} />
          <span className="font-medium text-zinc-200">Refund request</span>
          <span className="flex-1" />
          <Goes on={on} order={3}><span className="inline-flex items-center gap-1 text-[10.5px]"><Sparkles className="w-3 h-3" /> Charged twice</span></Goes>
        </div>
      </div>
    ),
  },
  ai_writing: {
    on: 'AI writes a first answer for you.',
    off: 'You write it yourself.',
    Scene: ({ on }) => (
      <div className="space-y-2 text-[11.5px]">
        <div className={`${box} flex items-center gap-2 px-2.5 py-2`}>
          <span className="flex-1 font-medium text-zinc-200">Is there a yearly plan?</span>
          <span className="rounded-full bg-white/[0.08] px-2.5 py-1 text-[11px] text-zinc-200">
            <Swap
              on={on}
              yes={<span className="flex items-center gap-1"><Sparkles className="w-3 h-3 text-violet-300" /> Suggest</span>}
              no={<span className="flex items-center gap-1"><Pencil className="w-3 h-3" /> Answer</span>}
            />
          </span>
        </div>
        <div className={`${box} flex items-center gap-2 px-2.5 py-2`}>
          <FileText className={`${ico} text-zinc-400`} />
          <span className="flex-1 font-medium text-zinc-200">Help article</span>
          <Goes on={on} order={1}><span className="inline-flex items-center gap-1 text-[10.5px]"><Sparkles className="w-3 h-3" /> AI writing help</span></Goes>
        </div>
      </div>
    ),
  },
};

/** The little film: on, off, on. Runs once, then rests. */
function Film({ kind }: { kind: AiKey }) {
  const [on, setOn] = useState(true);
  useEffect(() => {
    const off = window.setTimeout(() => setOn(false), OFF_AT);
    const back = window.setTimeout(() => setOn(true), ON_AT);
    return () => {
      window.clearTimeout(off);
      window.clearTimeout(back);
    };
  }, []);
  const { Scene, on: yes, off: no } = SCENES[kind];
  return (
    <>
      <div className="mb-3 flex items-center gap-2">
        <span className={`h-5 w-9 shrink-0 rounded-full text-center text-[11px] font-medium leading-5 transition-colors duration-200 ${on ? 'bg-emerald-500/15 text-emerald-300' : 'bg-white/[0.14] text-white'}`}>
          {on ? 'On' : 'Off'}
        </span>
        <span className="text-xs text-zinc-300">{on ? yes : no}</span>
      </div>
      <Scene on={on} />
    </>
  );
}

/**
 * "Preview" beside a switch: point at it (or tap it) and a small window plays what the switch
 * changes. Drawn only while it's open, and it never touches the real setting.
 */
export function AiSwitchPreview({ kind, title }: { kind: AiKey; title: string }) {
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const card = useRef<HTMLDivElement>(null);
  const waiting = useRef<number | undefined>(undefined);
  const [open, setOpen] = useState(false);
  const [round, setRound] = useState(0);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  const close = useCallback(() => {
    window.clearTimeout(waiting.current);
    setOpen(false);
  }, []);
  useEffect(() => () => window.clearTimeout(waiting.current), []);

  useLayoutEffect(() => {
    if (!open || !button.current || !card.current) {
      setPos(null);
      return;
    }
    const b = button.current.getBoundingClientRect();
    const { offsetWidth: w, offsetHeight: h } = card.current;
    const below = b.bottom + 8;
    setPos({
      left: Math.max(12, Math.min(b.left, window.innerWidth - w - 12)),
      top: below + h + 12 <= window.innerHeight ? below : Math.max(12, b.top - h - 8),
    });
    const outside = (e: PointerEvent) => {
      if (!button.current?.contains(e.target as Node)) close();
    };
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('keydown', key, true);
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
    return () => {
      document.removeEventListener('pointerdown', outside, true);
      document.removeEventListener('keydown', key, true);
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
    };
  }, [open, close]);

  return (
    <>
      <button
        ref={button}
        type="button"
        aria-label={`Preview: ${title}`}
        aria-expanded={open}
        aria-describedby={open ? id : undefined}
        onPointerEnter={(e) => {
          if (e.pointerType !== 'mouse') return;
          window.clearTimeout(waiting.current);
          waiting.current = window.setTimeout(() => setOpen(true), OPEN_AFTER);
        }}
        onPointerLeave={(e) => {
          if (e.pointerType === 'mouse') close();
        }}
        onBlur={close}
        onClick={(e) => {
          window.clearTimeout(waiting.current);
          const mouse = (e.nativeEvent as PointerEvent).pointerType === 'mouse';
          setOpen((was) => (mouse ? true : !was));
          setRound((n) => n + 1); // a click plays it again
        }}
        className="apple-press relative inline-flex shrink-0 items-center justify-center gap-1 h-6 max-md:h-7 px-2 max-md:w-7 max-md:px-0 max-md:after:absolute max-md:after:-inset-2 rounded-full bg-white/[0.05] hover:bg-white/[0.1] text-[11px] font-medium text-zinc-400 hover:text-white"
      >
        <Play className="w-2.5 h-2.5" />
        <span className="max-md:hidden">Preview</span>
      </button>
      {open &&
        createPortal(
          <div
            id={id}
            ref={card}
            role="tooltip"
            style={{ left: pos?.left ?? 0, top: pos?.top ?? 0, visibility: pos ? 'visible' : 'hidden' }}
            className="fixed z-[1000] w-[300px] max-w-[calc(100vw-1.5rem)] rounded-2xl border border-white/[0.1] bg-[#1c1c1f] p-3.5 shadow-2xl pointer-events-none select-none [animation:ios-infotip-in_0.24s_var(--glide)] motion-reduce:[animation:none]"
          >
            <Film key={round} kind={kind} />
          </div>,
          document.body,
        )}
    </>
  );
}
