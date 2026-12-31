import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';

/** How strongly it is pulled to its place, and how strongly it is held back on the way. */
type Spring = readonly [pull: number, brake: number];
/** The mark itself; what trails a little behind it; and what floats after both. */
export const QUICK: Spring = [300, 30];
export const SOFT: Spring = [180, 28];
export const FLOATING: Spring = [100, 20];

const ONE: readonly Spring[] = [QUICK];

/**
 * Moves the parts of a chart's mark to a place, each on its own spring. `put` gets where each one
 * is and writes it straight to the page, so nothing is redrawn by React on the way, and nothing
 * runs once all have arrived.
 * The returned function takes the place to go to; null lets go, and the next place is then taken at once.
 * `springs` must stay the same list.
 */
export function useGlide(put: (...at: number[]) => void, springs = ONE) {
  const move = useRef({ to: null as number | null, frame: 0, parts: springs.map(() => ({ x: 0, speed: 0 })) });
  const latest = useRef(put);
  latest.current = put;

  // New numbers under a resting mouse.
  useLayoutEffect(() => {
    if (move.current.to !== null) put(...move.current.parts.map((p) => p.x));
  }, [put]);
  useEffect(() => {
    const m = move.current;
    return () => {
      cancelAnimationFrame(m.frame);
      m.frame = 0;
    };
  }, []);

  return useCallback(
    (to: number | null) => {
      const m = move.current;
      const arriving = m.to === null;
      m.to = to;
      if (to === null) return;
      const show = () => latest.current(...m.parts.map((p) => p.x));
      if (arriving || matchMedia('(prefers-reduced-motion: reduce)').matches) {
        for (const p of m.parts) {
          p.x = to;
          p.speed = 0;
        }
        show();
        return;
      }
      if (m.frame) return;
      let last = performance.now();
      const run = (now: number) => {
        const passed = Math.min(1, Math.max(0, now - last) / 1000);
        last = now;
        const goal = m.to ?? m.parts[0].x;
        let there = true;
        m.parts.forEach((p, n) => {
          const [pull, brake] = springs[n];
          for (let left = passed; left > 0; left -= 0.004) {
            const dt = Math.min(0.004, left);
            p.speed += (pull * (goal - p.x) - brake * p.speed) * dt;
            p.x += p.speed * dt;
          }
          if (Math.abs(goal - p.x) < 0.05 && Math.abs(p.speed) < 1) {
            p.x = goal;
            p.speed = 0;
          } else {
            there = false;
          }
        });
        show();
        m.frame = there ? 0 : requestAnimationFrame(run);
      };
      m.frame = requestAnimationFrame(run);
    },
    [springs],
  );
}
