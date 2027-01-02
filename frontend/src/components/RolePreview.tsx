import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Minus, X } from 'lucide-react';
import { menuFor } from '../roleMenu';
import { MobileBottomSheet } from './MobileBottomSheet';
import { usePhone } from './SwipeChatRow';

/** From least to most: each role can do everything the one before it can. */
const ROLES = ['agent', 'manager', 'admin', 'owner'] as const;
type Role = (typeof ROLES)[number];

const ABOUT: Record<Role, { name: string; short: string; about: string }> = {
  agent: { name: 'Agent', short: 'Agent', about: 'Answers chats and tickets.' },
  manager: { name: 'Project manager', short: 'Manager', about: 'Runs their own project, but can’t add people.' },
  admin: { name: 'Admin', short: 'Admin', about: 'Runs every project, and the people too.' },
  owner: { name: 'Super admin', short: 'Super', about: 'The first account. There is only one, and nobody can remove it.' },
};

const SEE_ALL = 'See every chat in the project';
const NEVER_REMOVED = 'Can’t be removed by anyone';
/** What people can do, and the first role that can. */
const ABILITIES: [what: string, from: Role][] = [
  ['Answer chats and tickets', 'agent'],
  [SEE_ALL, 'agent'],
  ['Delete a whole chat', 'agent'],
  ['Delete files other people sent', 'manager'],
  ['Hand over other people’s work', 'manager'],
  ['Change automations and settings', 'manager'],
  ['Open every project', 'admin'],
  ['Add and remove people, also admins', 'admin'],
  ['Create and delete projects', 'admin'],
  ['See the Activity list', 'owner'],
  [NEVER_REMOVED, 'owner'],
];
const can = (role: Role, from: Role) => ROLES.indexOf(role) >= ROLES.indexOf(from);

const CHAT_EDITOR = menuFor('agent', true).find((m) => m.id === 'settings')!;
const EVERY_PAGE = [...menuFor('admin', false), CHAT_EDITOR];

/** The side menu someone will get, and what they can do, while their role is being chosen. */
export function RolePreview({
  role,
  teamsOnly,
  chatEditor,
  where,
}: {
  role: Exclude<Role, 'owner'>;
  /** An agent who only sees their teams' chats. */
  teamsOnly: boolean;
  /** This project lets its agents use the Chat Editor. */
  chatEditor: boolean;
  /** The project's name; an admin's role is for all of them. */
  where?: string;
}) {
  const pages = new Set(menuFor(role === 'agent' ? 'agent' : 'admin', chatEditor).map((m) => m.label));
  const lines = ABILITIES.filter(([what]) => what !== NEVER_REMOVED).map(([what, from]) => {
    if (what === SEE_ALL && role === 'agent' && teamsOnly) return { what: 'See chats of other teams', ok: false };
    return { what, ok: can(role, from) };
  });
  return (
    <div className="rounded-2xl border border-[#262629] bg-[#141416] p-3 sm:p-4" data-role-preview={role}>
      <div aria-live="polite" className="text-xs text-zinc-400">
        <span className="font-medium text-white">{ABOUT[role].name}</span>
        {where ? ` in ${where}` : ''}: {ABOUT[role].about}
      </div>
      <div className="mt-3 flex gap-4 sm:gap-6">
        {/* Always as tall as the longest menu, so nothing below it moves. */}
        <ul
          aria-label="Their menu"
          className="w-[132px] sm:w-[156px] h-[324px] shrink-0 rounded-xl border border-[#262629] bg-[#1c1c1f] p-2"
        >
          {EVERY_PAGE.map(({ label, icon: Icon }) => {
            const on = pages.has(label);
            return (
              <li
                key={label}
                aria-hidden={!on}
                className={`flex items-center gap-2 overflow-hidden px-2 text-xs text-zinc-200 transition-[height,opacity] duration-200 motion-reduce:transition-none ${
                  on ? 'h-7 opacity-100' : 'h-0 opacity-0'
                }`}
              >
                <Icon className="w-3.5 h-3.5 shrink-0 text-zinc-400" />
                <span className="whitespace-nowrap">{label}</span>
              </li>
            );
          })}
        </ul>
        <ul aria-label="What they can do" className="min-w-0 space-y-2 py-1 text-xs leading-[18px]">
          {lines.map(({ what, ok }, at) => (
            <li key={at} className={`flex items-start gap-2 ${ok ? 'text-zinc-200' : 'text-zinc-500'}`}>
              {ok ? (
                <Check className="w-3.5 h-3.5 mt-0.5 shrink-0 text-emerald-400" />
              ) : (
                <X className="w-3.5 h-3.5 mt-0.5 shrink-0" />
              )}
              <span>
                <span className="sr-only">{ok ? 'Can: ' : 'Can’t: '}</span>
                {what}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

function Mark({ value }: { value: boolean | string }) {
  if (typeof value === 'string') return <span className="text-[11px] leading-tight text-zinc-400">{value}</span>;
  return value ? (
    <>
      <Check aria-hidden className="w-4 h-4 mx-auto text-emerald-400" />
      <span className="sr-only">Yes</span>
    </>
  ) : (
    <>
      <Minus aria-hidden className="w-4 h-4 mx-auto text-zinc-600" />
      <span className="sr-only">No</span>
    </>
  );
}

function RoleTable() {
  const agent = new Set(menuFor('agent', false).map((m) => m.label));
  const groups: [string, [string, (boolean | string)[]][]][] = [
    [
      'In the menu',
      EVERY_PAGE.map(({ label }) => [
        label,
        ROLES.map((r) => {
          if (label === CHAT_EDITOR.label) return r === 'agent' ? 'If on' : 'In Settings';
          return r !== 'agent' || agent.has(label);
        }),
      ]),
    ],
    [
      'What they can do',
      ABILITIES.map(([what, from]) => [
        what,
        ROLES.map((r) => (what === SEE_ALL && r === 'agent' ? 'Or only their teams’' : can(r, from))),
      ]),
    ],
  ];
  return (
    <div className="px-4 pb-4 sm:px-5">
      <dl className="mb-4 space-y-1 text-[13px] leading-snug">
        {ROLES.map((r) => (
          <div key={r}>
            <dt className="inline font-medium text-white">{ABOUT[r].name}: </dt>
            <dd className="inline text-zinc-400">{ABOUT[r].about}</dd>
          </div>
        ))}
      </dl>
      <table className="w-full table-fixed text-xs">
        <thead>
          <tr className="text-zinc-300">
            <th className="w-[38%] sm:w-[44%]">
              <span className="sr-only">Page or action</span>
            </th>
            {ROLES.map((r) => (
              <th key={r} scope="col" className="pb-2 text-center align-bottom font-medium">
                <span className="sm:hidden">{ABOUT[r].short}</span>
                <span className="max-sm:hidden">{ABOUT[r].name}</span>
              </th>
            ))}
          </tr>
        </thead>
        {groups.map(([title, rows]) => (
          <tbody key={title}>
            <tr>
              <th scope="colgroup" colSpan={5} className="pt-3 pb-1.5 text-left font-medium text-zinc-500">
                {title}
              </th>
            </tr>
            {rows.map(([label, values]) => (
              <tr key={label} className="border-t border-white/[0.06]">
                <th scope="row" className="py-2 pr-2 text-left font-normal text-zinc-200">
                  {label}
                </th>
                {values.map((v, at) => (
                  <td key={ROLES[at]} className="py-2 text-center">
                    <Mark value={v} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        ))}
      </table>
      <p className="mt-3 text-xs leading-relaxed text-zinc-500">
        Agents and managers only get the projects they’re added to, and someone can be a manager in one and an agent
        in another. Agents get the Chat Editor when it’s switched on for them in the project’s settings.
      </p>
    </div>
  );
}

const TITLE = 'What each role can do';

/** All four roles next to each other, to show someone who asks. */
export function RolesDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const phone = usePhone();
  const closeRef = useRef<HTMLButtonElement>(null);
  const [before, setBefore] = useState<Element | null>(null);
  useEffect(() => {
    if (!open || phone) return;
    setBefore(document.activeElement);
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
      if (e.key === 'Tab') {
        e.preventDefault(); // Close is the only button
        closeRef.current?.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, onClose, phone]);
  useEffect(() => {
    if (!open && before instanceof HTMLElement) before.focus({ preventScroll: true });
  }, [open, before]);

  if (phone) {
    return (
      <MobileBottomSheet open={open} onClose={onClose} title={TITLE}>
        <RoleTable />
      </MobileBottomSheet>
    );
  }
  if (!open) return null;
  return createPortal(
    <div
      onClick={onClose}
      className="fixed inset-0 z-[100] bg-black/50 backdrop-blur-[3px] flex items-center justify-center p-4 apple-backdrop"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="roles-title"
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[88vh] w-full max-w-[36rem] flex-col rounded-2xl bg-[#1c1c1f] border border-white/[0.08] shadow-[0_24px_60px_rgba(0,0,0,0.5)] apple-enter"
      >
        <div className="flex items-center justify-between px-5 pt-4 pb-3">
          <h2 id="roles-title" className="text-[15px] font-semibold tracking-[-0.01em] text-white">
            {TITLE}
          </h2>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="apple-press grid h-8 w-8 place-items-center rounded-full text-zinc-400 hover:bg-white/[0.08] hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="min-h-0 overflow-y-auto overscroll-contain" data-lenis-prevent>
          <RoleTable />
        </div>
      </div>
    </div>,
    document.body,
  );
}
