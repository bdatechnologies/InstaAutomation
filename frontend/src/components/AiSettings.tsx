import { BookOpen, Bot, Inbox, MessageCircle, type LucideIcon } from 'lucide-react';

import type { ProjectDetail } from '../api';
import { Switch } from './SettingsUi';

export type AiKey = 'ai_enabled' | 'ai_chatbot' | 'ai_inbox' | 'ai_writing';

interface Choice {
  key: AiKey;
  title: string;
  Icon: LucideIcon;
  tint: string;
  on: string;
  off: string;
}

const BOT: Choice = {
  key: 'ai_enabled',
  title: 'Bot replies to customers',
  Icon: Bot,
  tint: 'bg-emerald-500/15 text-emerald-300',
  on: 'The bot answers customers by itself. If it doesn’t know the answer, it passes the chat to your team.',
  off: 'The bot stays silent. Every message waits in the Live Inbox until your team answers. Your Automations still run.',
};

const PLACES: Choice[] = [
  {
    key: 'ai_chatbot',
    title: 'Chatbot',
    Icon: MessageCircle,
    tint: 'bg-sky-500/15 text-sky-300',
    on: 'The bot answers from your Knowledge. AI helps with harder questions, follow-up questions and other languages.',
    off: 'The bot answers only from your Knowledge, in the exact words you saved. If the answer isn’t there, the chat goes to your team.',
  },
  {
    key: 'ai_inbox',
    title: 'Inbox and tickets',
    Icon: Inbox,
    tint: 'bg-violet-500/15 text-violet-300',
    on: 'Your team gets AI buttons: suggest a reply, rewrite a draft, summarize a chat and type by voice. Tickets get a short AI summary.',
    off: 'Those buttons and ticket summaries are hidden. Your team types every reply by hand.',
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

function Row({ choice, checked, busy, saved, note, onChange }: { choice: Choice; checked: boolean; busy: boolean; saved: boolean; note?: string; onChange: (v: boolean) => void }) {
  const { title, Icon, tint, on, off } = choice;
  return (
    <div className="py-4 first:pt-0 last:pb-0">
      <div className="flex items-center gap-3">
        <span className={`w-8 h-8 rounded-[10px] shrink-0 inline-flex items-center justify-center ${tint}`}>
          <Icon className="w-4 h-4" />
        </span>
        <span className="flex-1 min-w-0 text-sm font-medium text-white">{title}</span>
        <span role="status" className="text-xs text-emerald-400">{saved ? 'Saved' : ''}</span>
        <Switch checked={checked} onChange={onChange} label={title} disabled={busy} />
      </div>
      <dl className="mt-2.5 space-y-1.5 md:pl-11">
        <Effect when="On" now={checked} text={on} />
        <Effect when="Off" now={!checked} text={off} />
      </dl>
      {note && <p className="mt-2 md:pl-11 text-xs text-amber-300">{note}</p>}
    </div>
  );
}

/** Settings → Bot and AI: does the bot answer, and where may AI be used. Saved at once. */
export function AiSettings({
  project,
  card,
  busy,
  savedKey,
  onFlip,
}: {
  project: ProjectDetail;
  card: string;
  busy: AiKey | null;
  savedKey: string | null;
  onFlip: (key: AiKey, value: boolean) => void;
}) {
  const allOff = PLACES.every((p) => project[p.key] === false);
  return (
    <>
      <div className={card}>
        <div>
          <Row choice={BOT} checked={project.ai_enabled} busy={busy !== null} saved={savedKey === 'ai_enabled'} onChange={(v) => onFlip('ai_enabled', v)} />
        </div>
        <p className="text-xs text-zinc-400 md:pl-11">
          Works on your website, Instagram, WhatsApp, Telegram and email. The last three also have their own bot switch in Channels.
        </p>
      </div>

      <div className={card}>
        <div>
          <h4 className="text-sm font-semibold text-white">Where to use AI</h4>
          <p className="mt-1 text-xs leading-relaxed text-zinc-400">
            {allOff
              ? 'AI is off everywhere in this project, so nothing is sent to Google Gemini.'
              : 'AI here is Google Gemini. Its free plan has a limit. When the limit is reached, the bot keeps answering from your Knowledge.'}
          </p>
        </div>
        <div className="divide-y divide-white/[0.06]">
          {PLACES.map((choice) => (
            <Row
              key={choice.key}
              choice={choice}
              checked={project[choice.key] !== false}
              busy={busy !== null}
              saved={savedKey === choice.key}
              note={
                choice.key === 'ai_chatbot' && !project.ai_enabled
                  ? 'The bot is switched off above, so for now this only affects “Test the bot” and your Automations.'
                  : undefined
              }
              onChange={(v) => onFlip(choice.key, v)}
            />
          ))}
        </div>
      </div>
    </>
  );
}
