import { useSyncExternalStore } from 'react';

/** Where the open project uses AI (Settings → Bot and AI). An AI button whose place is switched
 *  off is hidden; the server refuses it as well. */
export interface AiSwitches {
  chatbot: boolean;
  inbox: boolean;
  /** Knowledge and Help Center. */
  writing: boolean;
}

let now: AiSwitches = { chatbot: true, inbox: true, writing: true };
const listeners = new Set<() => void>();

export function setAiSwitches(p?: { ai_chatbot?: boolean; ai_inbox?: boolean; ai_writing?: boolean }): void {
  const next = { chatbot: p?.ai_chatbot !== false, inbox: p?.ai_inbox !== false, writing: p?.ai_writing !== false };
  if (next.chatbot === now.chatbot && next.inbox === now.inbox && next.writing === now.writing) return;
  now = next;
  listeners.forEach((tell) => tell());
}

export function useAi(): AiSwitches {
  return useSyncExternalStore(
    (tell) => {
      listeners.add(tell);
      return () => listeners.delete(tell);
    },
    () => now,
  );
}

/** For text made outside a component. */
export const aiNow = (): AiSwitches => now;
