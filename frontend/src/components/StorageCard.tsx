import { useEffect, useRef, useState } from 'react';
import { HardDrive } from 'lucide-react';
import { api } from '../api';
import { Meter } from '../reportMotion';
import { sizeText } from './ChatFiles';

interface Usage {
  bytes: number;
  viewed_bytes: number;
  used: number;
  limit: number | null;
}

/** How full the file storage is. One account for every project, so only admins see it. */
export function StorageCard({ asked = 0 }: { /** When someone asked to see it: the page goes there. */ asked?: number }) {
  const [usage, setUsage] = useState<Usage | null>(null);
  useEffect(() => {
    let gone = false;
    api('/api/storage')
      .then(async (res) => (res.ok ? ((await res.json()) as { usage: Usage | null }).usage : null))
      .then((u) => {
        if (!gone) setUsage(u);
      })
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, []);
  const card = useRef<HTMLDivElement>(null);
  const shown = useRef(0);
  const here = usage !== null;
  useEffect(() => {
    if (!asked || !here || shown.current === asked) return;
    // The cards above are still filling in: stay on it for a moment, unless someone scrolls.
    let frame = 0;
    const until = performance.now() + 2500;
    const stop = () => {
      cancelAnimationFrame(frame);
      ['wheel', 'touchstart', 'pointerdown', 'keydown'].forEach((e) => window.removeEventListener(e, stop));
      shown.current = asked;
    };
    const stay = () => {
      card.current?.scrollIntoView({ block: 'center' });
      if (performance.now() < until) frame = requestAnimationFrame(stay);
      else stop();
    };
    ['wheel', 'touchstart', 'pointerdown', 'keydown'].forEach((e) => window.addEventListener(e, stop, { passive: true }));
    stay();
    return stop;
  }, [asked, here]);
  if (!usage) return null;
  const percent = usage.limit ? Math.min(100, (usage.used / usage.limit) * 100) : 0;
  const full = percent >= 80;
  const nearly = percent >= 95;
  return (
    <div ref={card} className="mt-4 bg-white/[0.04] border border-white/[0.03] rounded-[22px] p-5 max-md:p-4">
      <div className="flex items-center justify-between gap-2 text-xs text-zinc-400">
        <span>File storage, all projects</span>
        <HardDrive className="w-4 h-4" />
      </div>
      <div className="mt-2 flex items-end justify-between gap-3 flex-wrap">
        <span className="text-2xl font-bold text-white tabular-nums">{sizeText(usage.bytes)}</span>
        {usage.limit && (
          <span className={`text-xs tabular-nums ${full ? 'text-amber-300' : 'text-zinc-400'}`}>
            {usage.used.toFixed(1)} of {usage.limit} credits used
          </span>
        )}
      </div>
      {usage.limit && (
        <div className="mt-3 h-1.5 rounded-full bg-white/[0.07] overflow-hidden">
          <Meter percent={percent} className={`block h-full rounded-full ${full ? 'bg-amber-400' : 'bg-emerald-400'}`} />
        </div>
      )}
      <p className={`mt-2.5 text-[11.5px] leading-relaxed ${full ? 'text-amber-300' : 'text-zinc-500'}`}>
        {full
          ? `${nearly ? 'Nearly full: make room now.' : 'Almost full.'} Once the credits run out, new photos and files can’t be sent. Delete old chats with big files to make room.`
          : `Photos and files kept on Cloudinary. One credit is 1 GB kept, 1 GB viewed (${sizeText(usage.viewed_bytes)} in the last 30 days) or 1,000 pictures resized.`}
      </p>
    </div>
  );
}
