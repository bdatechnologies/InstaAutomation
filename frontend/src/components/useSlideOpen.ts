import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';

const MS = 320;

/**
 * Opens a tall form above other content, smoothly on slow computers too. Growing its height makes
 * the browser lay out and repaint the whole page for every frame. Here the page is laid out once,
 * and the graphics card only slides the finished pictures: what is below moves down, and uncovers
 * the form, which stands still (`outer` and `inner` move against each other).
 *
 * `outer` clips and holds `inner`; `below` is everything under them. `key` changes when another
 * item opens in the same form. Keep `outer` hidden (display: none) while `visible` is false.
 */
export function useSlideOpen(open: boolean, key: unknown) {
  const outer = useRef<HTMLDivElement>(null);
  const inner = useRef<HTMLDivElement>(null);
  const below = useRef<HTMLDivElement>(null);
  const [kept, setKept] = useState(open); // still on screen while it closes
  const running = useRef<Animation[]>([]);
  const was = useRef(open);

  useLayoutEffect(() => {
    if (was.current === open) return;
    was.current = open;
    const [box, form, rest] = [outer.current, inner.current, below.current];
    if (!box || !form || !rest) return;
    const midway = running.current.length > 0;
    // Reversed halfway: go on from where it is now.
    const now = midway ? new DOMMatrix(getComputedStyle(rest).transform).m42 : 0;
    running.current.forEach((a) => a.cancel());
    running.current = [];
    const height = rest.getBoundingClientRect().top - box.getBoundingClientRect().top;
    const from = midway ? now : open ? -height : 0;
    const to = open ? 0 : -height;
    const done = () => {
      if (!open) flushSync(() => setKept(false));
      running.current.forEach((a) => a.cancel());
      running.current = [];
    };
    if (open) setKept(true);
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      if (!open) setKept(false);
      return;
    }
    const easing = getComputedStyle(document.documentElement).getPropertyValue('--fold').trim() || 'ease-out';
    const slide = (el: HTMLElement, a: number, b: number) =>
      el.animate([{ transform: `translateY(${a}px)` }, { transform: `translateY(${b}px)` }], {
        duration: MS,
        easing,
        fill: 'both',
      });
    running.current = [slide(box, from, to), slide(form, -from, -to), slide(rest, from, to)];
    running.current[2].onfinish = done;
  }, [open]);
  useEffect(() => () => running.current.forEach((a) => a.cancel()), []);

  // The form is above the button or pencil that opened it: bring its top into view.
  useLayoutEffect(() => {
    const box = outer.current;
    if (!open || !box) return;
    let page = box.parentElement;
    while (page && !/(auto|scroll)/.test(getComputedStyle(page).overflowY)) page = page.parentElement;
    if (!page) return;
    let top = 0; // not its place on screen: that is sliding
    for (let el: HTMLElement | null = box; el && el !== page; el = el.offsetParent as HTMLElement | null) top += el.offsetTop;
    const over = top - 24 - page.scrollTop;
    if (over >= 0 && over + 200 < page.clientHeight) return; // it's in view already
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    page.scrollTo({ top: Math.max(0, top - 24), behavior: calm ? 'auto' : 'smooth' });
  }, [open, key]);

  return { outer, inner, below, visible: open || kept };
}
