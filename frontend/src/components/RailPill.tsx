import { useLayoutEffect, useRef } from 'react';

/**
 * The highlight behind the open page in the sidebar: one box that glides from row to row.
 * Put it first in a `relative` list whose open row has `data-rail-on`. It moves by transform only,
 * so it stays smooth while the browser is busy building the new page.
 */
export function RailPill({ activeKey }: { activeKey: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const shown = useRef('');

  useLayoutEffect(() => {
    const pill = ref.current;
    const list = pill?.parentElement;
    if (!pill || !list) return;
    const glideUntil = shown.current && shown.current !== activeKey ? performance.now() + 320 : 0;
    shown.current = activeKey;
    const place = () => {
      const row = list.querySelector<HTMLElement>('[data-rail-on="true"]');
      pill.style.opacity = row ? '1' : '0';
      if (!row) return;
      const [height, top] = [row.offsetHeight, row.offsetTop];
      // Rows pushed along by an opening submenu take the box with them, without a glide.
      pill.style.transitionDuration = performance.now() < glideUntil ? '' : '0s';
      pill.style.height = `${height}px`;
      pill.style.transform = `translate3d(0, ${top}px, 0)`;
    };
    // It also reports once now, before this is painted but after the browser has laid the page out:
    // measuring here instead made it lay out the whole new page an extra time.
    const watch = new ResizeObserver(place);
    for (const child of Array.from(list.children)) if (child !== pill) watch.observe(child);
    return () => watch.disconnect();
  }, [activeKey]);

  return <span ref={ref} aria-hidden className="rail-pill" />;
}
