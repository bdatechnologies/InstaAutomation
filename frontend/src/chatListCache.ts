import type { ThreadItem } from './components/LiveInbox';

/**
 * The last loaded chat list per project, so going back to the Inbox shows it at once.
 * It belongs to the person signed in: signing out doesn't reload the page, so Gate forgets it then,
 * or the next person would briefly see chats they may not be allowed to open.
 */
const lists = new Map<number, ThreadItem[]>();

export const savedChatList = (projectId: number) => lists.get(projectId);
export const saveChatList = (projectId: number, threads: ThreadItem[]) => void lists.set(projectId, threads);
export const forgetChatLists = () => lists.clear();
