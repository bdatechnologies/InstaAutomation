import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { createPortal } from 'react-dom';

/**
 * Small labels for the icon buttons inside `within`: any button with `data-tip`. One label for all of
 * them, floating over the page, because a label inside a scrolling list is cut off at its edge.
 * A part with its own HoverTips inside a page that has one too (the tick button) shows its own only.
 */
export function HoverTips({ within }: { within: RefObject<HTMLElement | null> }) {
  const [tip, setTip] = useState<{ text: string; box: DOMRect } | null>(null);
  const ref = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    const area = within.current;
    if (!area) return;
    area.toggleAttribute('data-tips', true);
    let timer = 0;
    let on: HTMLElement | null = null;
    const hide = () => {
      window.clearTimeout(timer);
      on = null;
      setTip(null);
    };
    const show = (target: EventTarget | null, wait: number) => {
      const found = target instanceof Element ? target.closest<HTMLElement>('[data-tip]') : null;
      const button = found?.closest('[data-tips]') === area ? found : null;
      if (button === on) return;
      hide();
      if (!button) return;
      on = button;
      timer = window.setTimeout(() => {
        if (button.isConnected) setTip({ text: button.dataset.tip ?? '', box: button.getBoundingClientRect() });
      }, wait);
    };
    const over = (e: PointerEvent) => e.pointerType !== 'touch' && show(e.target, 120);
    const focus = (e: FocusEvent) => e.target instanceof Element && e.target.matches(':focus-visible') && show(e.target, 0);
    area.addEventListener('pointerover', over);
    area.addEventListener('pointerleave', hide);
    area.addEventListener('pointerdown', hide);
    area.addEventListener('click', hide); // Enter on the keyboard too
    area.addEventListener('focusin', focus);
    area.addEventListener('focusout', hide);
    window.addEventListener('scroll', hide, true);
    return () => {
      window.clearTimeout(timer);
      area.removeEventListener('pointerover', over);
      area.removeEventListener('pointerleave', hide);
      area.removeEventListener('pointerdown', hide);
      area.removeEventListener('click', hide);
      area.removeEventListener('focusin', focus);
      area.removeEventListener('focusout', hide);
      window.removeEventListener('scroll', hide, true);
    };
  }, [within]);

  // Above the icon, in the middle of it, and never over the edge of the window.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !tip) return;
    const middle = tip.box.left + tip.box.width / 2 - el.offsetWidth / 2;
    el.style.left = `${Math.max(8, Math.min(middle, window.innerWidth - el.offsetWidth - 8))}px`;
    const above = tip.box.top - el.offsetHeight - 6;
    el.style.top = `${above < 8 ? tip.box.bottom + 6 : above}px`;
  }, [tip]);

  if (!tip) return null;
  return createPortal(
    <span
      ref={ref}
      aria-hidden
      className="pointer-events-none fixed z-[120] w-max max-w-[min(300px,calc(100vw-16px))] break-words rounded-lg bg-[#2a2a2e] border border-white/[0.1] px-2 py-1 text-[11px] font-medium text-zinc-100 shadow-lg"
    >
      {tip.text}
    </span>,
    document.body,
  );
}
