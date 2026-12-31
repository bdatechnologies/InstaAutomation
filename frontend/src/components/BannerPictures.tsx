import type { ReactNode } from 'react';

/* The small drawings in the Website banners tour. Plain shapes in the text's own colour, so they
   suit the dark and the light look, and nothing has to be downloaded. The words beside each one
   say the same, so screen readers skip them. */

const BLUE = '#0a84ff';
const GREEN = '#10b981';

function Frame({ children }: { children: ReactNode }) {
  return (
    <svg viewBox="0 0 306 150" className="block w-full rounded-xl bg-white/[0.05] text-white" aria-hidden="true">
      {children}
    </svg>
  );
}

const cut = (text: string, most: number) => (text.length > most ? `${text.slice(0, most - 1)}…` : text);

/** A strip across a website, with or without a button. */
function Strip({ y, w, text, button }: { y: number; w: number; text: string; button?: string }) {
  return (
    <g>
      <rect y={y} width={w} height="20" fill={BLUE} />
      <text x={button ? 12 : w / 2} y={y + 13.5} fontSize="9.5" fontWeight="600" fill="#fff" textAnchor={button ? 'start' : 'middle'}>
        {text}
      </text>
      {button && (
        <>
          <rect x={w - 68} y={y + 4} width="58" height="12" rx="6" fill="#fff" />
          <text x={w - 39} y={y + 12.8} fontSize="7.5" fontWeight="600" fill="#1c1c1f" textAnchor="middle">
            {button}
          </text>
        </>
      )}
    </g>
  );
}

/** A browser window with a website in it. */
function Site({ x, y = 12, w, h = 126, name, top, bottom, id }: { x: number; y?: number; w: number; h?: number; name: string; top?: ReactNode; bottom?: ReactNode; id: string }) {
  const start = top ? 54 : 34;
  return (
    <g transform={`translate(${x} ${y})`}>
      <clipPath id={id}>
        <rect width={w} height={h} rx="8" />
      </clipPath>
      <g clipPath={`url(#${id})`}>
        <rect width={w} height={h} fill="currentColor" opacity="0.06" />
        <rect width={w} height="20" fill="currentColor" opacity="0.08" />
        {[10, 18, 26].map((cx) => (
          <circle key={cx} cx={cx} cy="10" r="2.4" fill="currentColor" opacity="0.3" />
        ))}
        <text x="36" y="13.2" fontSize="9" fill="currentColor" opacity="0.85">
          {cut(name, Math.floor((w - 42) / 5))}
        </text>
        <g fill="currentColor">
          <rect x="12" y={start} width={w * 0.45} height="8" rx="4" opacity="0.28" />
          <rect x="12" y={start + 15} width={w * 0.7} height="5" rx="2.5" opacity="0.14" />
          <rect x="12" y={start + 25} width={w * 0.58} height="5" rx="2.5" opacity="0.14" />
        </g>
        {top}
        {bottom}
      </g>
      <rect width={w} height={h} rx="8" fill="none" stroke="currentColor" opacity="0.16" />
    </g>
  );
}

export function StripPicture({ site }: { site: string }) {
  return (
    <Frame>
      <Site id="bp-strip" x={33} w={240} name={site} top={<Strip y={20} w={240} text="20% off until Sunday" />} />
    </Frame>
  );
}

export function WherePicture({ site }: { site: string }) {
  return (
    <Frame>
      <Site id="bp-here" x={14} w={134} h={104} name={site} top={<Strip y={20} w={134} text="20% off until Sunday" />} />
      <Site id="bp-other" x={158} w={134} h={104} name="another website" />
      <text x="81" y="134" fontSize="10" fontWeight="600" fill="currentColor" textAnchor="middle">This project</text>
      <text x="225" y="134" fontSize="10" fill="currentColor" opacity="0.6" textAnchor="middle">Another project</text>
    </Frame>
  );
}

export function ButtonPicture({ site }: { site: string }) {
  return (
    <Frame>
      <Site id="bp-button" x={33} w={240} name={site} bottom={<Strip y={106} w={240} text="20% off until Sunday" button="See the sale" />} />
      {/* A mouse pointer on the button. */}
      <path transform="translate(255 130)" d="M0 0v13.5l3.4-3 2.2 5 2.4-1-2.2-4.9h4.6z" fill="#fff" stroke="#1c1c1f" strokeWidth="1" strokeLinejoin="round" />
    </Frame>
  );
}

function SwitchRow({ y, number, title, where }: { y: number; number: string; title: string; where: string }) {
  return (
    <g transform={`translate(14 ${y})`}>
      <rect width="278" height="44" rx="10" fill="currentColor" opacity="0.07" />
      <circle cx="21" cy="22" r="9" fill="currentColor" opacity="0.14" />
      <text x="21" y="25.5" fontSize="10" fontWeight="600" fill="currentColor" textAnchor="middle">{number}</text>
      <text x="40" y="19.5" fontSize="11" fontWeight="600" fill="currentColor">{title}</text>
      <text x="40" y="33" fontSize="9.5" fill="currentColor" opacity="0.7">{where}</text>
      <rect x="236" y="13" width="30" height="18" rx="9" fill={GREEN} />
      <circle cx="257" cy="22" r="7" fill="#fff" />
    </g>
  );
}

export function SwitchesPicture() {
  return (
    <Frame>
      <SwitchRow y={12} number="1" title="Use website banners" where="In Settings: the whole feature" />
      <path d="M153 60v12m-4-4 4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" opacity="0.5" />
      <SwitchRow y={78} number="2" title="Diwali sale" where="On this page: one banner" />
      <text x="153" y="138" fontSize="9.5" fill="currentColor" opacity="0.7" textAnchor="middle">Both on = visitors see it</text>
    </Frame>
  );
}
