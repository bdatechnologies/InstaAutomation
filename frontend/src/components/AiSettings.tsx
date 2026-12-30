import { BookOpen, Bot, Inbox, type LucideIcon } from 'lucide-react';

import type { ProjectDetail } from '../api';
import { AiSwitchPreview } from './AiSwitchPreview';
import { Switch } from './SettingsUi';

export type AiKey = 'ai_chatbot' | 'ai_inbox' | 'ai_writing';

interface Choice {
  key: AiKey;
  title: string;
  Icon: LucideIcon;
  tint: string;
  on: string;
  off: string;
  more?: string;
}

const PLACES: Choice[] = [
  {
    key: 'ai_chatbot',
    title: 'AI bot replies to customers',
    Icon: Bot,
    tint: 'bg-emerald-500/15 text-emerald-300',
    on: 'The bot answers from your Knowledge, and AI helps with harder questions, follow-up questions and other languages.',
    off: 'The bot still answers from your Knowledge, in the words you saved. If the answer isn’t there, the chat goes to your team.',
    more: 'To stop the bot for one person, open their chat in the Live Inbox and click the robot button. WhatsApp and email also have their own bot switch in Channels.',
  },
  {
    key: 'ai_inbox',
    title: 'Inbox and tickets',
    Icon: Inbox,
    tint: 'bg-violet-500/15 text-violet-300',
    on: 'Your team gets AI buttons: suggest a reply, rewrite a draft and summarize a chat. Voice typing adds punctuation for you. Tickets get a short AI summary.',
    off: 'Those buttons and ticket summaries are hidden. Voice typing still works, but without punctuation.',
  },
  {
    key: 'ai_writing',
    title: 'Knowledge and Help Center',
    Icon: BookOpen,
    tint: 'bg-amber-500/15 text-amber-300',
    on: 'AI can suggest an answer to an unanswered question, and help you write and improve help articles.',
    off: 'Those buttons are hidden. You write every answer and article yourself.',
  },
];

function Effect({ when, now, text }: { when: 'On' | 'Off'; now: boolean; text: string }) {
  return (
    <div className="flex gap-2.5 text-[13px] leading-relaxed">
      <dt
        className={`mt-px h-5 w-9 shrink-0 rounded-full text-center text-[11px] font-medium leading-5 ${
          !now ? 'bg-white/[0.05] text-zinc-400' : when === 'On' ? 'bg-emerald-500/15 text-emerald-300' : 'bg-white/[0.14] text-white'
        }`}
      >
        {when}
      </dt>
      <dd className={now ? 'text-zinc-200' : 'text-zinc-400'}>{text}</dd>
    </div>
  );
}

function Row({ choice, checked, saved, onChange }: { choice: Choice; checked: boolean; saved: boolean; onChange: (v: boolean) => void }) {
  const { title, Icon, tint, on, off, more } = choice;
  return (
    <div className="py-4 first:pt-0 last:pb-0">
      <div className="flex items-center gap-3">
        <span className={`w-8 h-8 rounded-[10px] shrink-0 inline-flex items-center justify-center ${tint}`}>
          <Icon className="w-4 h-4" />
        </span>
        <span className="flex-1 min-w-0 flex items-center gap-2.5">
          <span className="text-sm font-medium text-white">{title}</span>
          <AiSwitchPreview kind={choice.key} title={title} />
        </span>
        <span role="status" className="text-xs text-emerald-400">{saved ? 'Saved' : ''}</span>
        <Switch checked={checked} onChange={onChange} label={title} />
      </div>
      <dl className="mt-2.5 space-y-1.5 md:pl-11">
        <Effect when="On" now={checked} text={on} />
        <Effect when="Off" now={!checked} text={off} />
      </dl>
      {more && <p className="mt-2.5 md:pl-11 text-xs leading-relaxed text-zinc-400">{more}</p>}
    </div>
  );
}

/** Settings → Bot and AI: where may AI be used. The bot itself always answers from the Knowledge. Saved at once. */
export function AiSettings({
  project,
  card,
  savedKey,
  onFlip,
}: {
  project: ProjectDetail;
  card: string;
  savedKey: string | null;
  onFlip: (key: AiKey, value: boolean) => void;
}) {
  const allOff = PLACES.every((p) => project[p.key] === false);
  return (
    <div className={card}>
      <div>
        <h4 className="text-sm font-semibold text-white">Where to use AI</h4>
        <p className="mt-1 text-xs leading-relaxed text-zinc-400">
          {allOff
            ? 'AI is off everywhere in this project, so nothing is sent to Google Gemini. The bot still answers from your Knowledge.'
            : 'AI here is Google Gemini. Its free plan has a limit. When the limit is reached, the bot keeps answering from your Knowledge.'}
        </p>
      </div>
      <div className="divide-y divide-white/[0.06]">
        {PLACES.map((choice) => (
          <Row
            key={choice.key}
            choice={choice}
            checked={project[choice.key] !== false}
            saved={savedKey === choice.key}
            onChange={(v) => onFlip(choice.key, v)}
          />
        ))}
      </div>
    </div>
  );
}
