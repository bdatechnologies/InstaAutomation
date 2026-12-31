import type { ThreadItem } from './components/LiveInbox';

/**
 * The last loaded chat list per project, so going back to the Inbox shows it at once.
 * It belongs to the person signed in: signing out doesn't reload the page, so Gate forgets it then,
 * or the next person would briefly see chats they may not be allowed to open.
 */
const lists = new Map<number, ThreadItem[]>();

export const savedChatList = (projectId: number) => lists.get(projectId);
export const saveChatList = (projectId: number, threads: ThreadItem[]) => void lists.set(projectId, threads);

/** The unread numbers that go with it, so they are there at once too. */
const unread = new Map<number, Record<string, number>>();
export const savedUnread = (projectId: number) => unread.get(projectId);
export const saveUnread = (projectId: number, counts: Record<string, number>) => void unread.set(projectId, counts);

/** How many chats there really are, by status and channel: the list only has the newest. */
export type ChatTotals = Record<string, Record<string, number>>;
/** How far back the list goes ("Load older chats"), kept while the app is open. */
export interface ListDepth {
  open: number;
  closed: number;
  totals: ChatTotals;
}
const depths = new Map<number, ListDepth>();
/** The top of the list, shown while the whole one is on its way, with the real totals. */
export interface TopOfList {
  rows: ThreadItem[];
  totals: string | null;
}
export const TOP_PATH = '/api/inbox/threads?first=100';
export const FIRST_OPEN = 1000;
export const FIRST_CLOSED = 200;
export const OLDER_STEP = 1000;
export const MOST_OPEN = 20_000;
export const MOST_CLOSED = 10_000;

export const listDepth = (projectId: number): ListDepth => {
  let d = depths.get(projectId);
  if (!d) depths.set(projectId, (d = { open: FIRST_OPEN, closed: FIRST_CLOSED, totals: {} }));
  return d;
};
export const chatListPath = (projectId: number) => {
  const d = listDepth(projectId);
  return `/api/inbox/threads?open_limit=${d.open}&closed_limit=${d.closed}`;
};
export const forgetChatLists = () => {
  lists.clear();
  unread.clear();
  depths.clear();
};
