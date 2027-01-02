import {
  BarChart3,
  BookOpen,
  FolderKanban,
  LayoutDashboard,
  LifeBuoy,
  MessageCircle,
  MessageSquare,
  Settings as SettingsIcon,
  Ticket as TicketIcon,
  UserCog,
  Users,
  Workflow,
} from 'lucide-react';

/** The pages in the side menu. The role preview on the Team page draws the same list, so it can't
 * show something else than people really get. A project's manager has an admin's pages. */
export const menuFor = (role: 'admin' | 'agent', chatEditor: boolean) =>
  role === 'agent'
    ? [
        { id: 'inbox', label: 'Live Inbox', icon: MessageCircle },
        { id: 'tickets', label: 'Tickets', icon: TicketIcon },
        { id: 'team', label: 'Team', icon: UserCog },
        ...(chatEditor ? [{ id: 'settings', label: 'Chat Editor', icon: MessageSquare }] : []),
      ]
    : [
        { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
        { id: 'flows', label: 'Automations', icon: Workflow },
        { id: 'inbox', label: 'Live Inbox', icon: MessageCircle },
        { id: 'tickets', label: 'Tickets', icon: TicketIcon },
        { id: 'reports', label: 'Reports', icon: BarChart3 },
        { id: 'contacts', label: 'Contacts', icon: Users },
        { id: 'knowledge', label: 'Knowledge', icon: BookOpen },
        { id: 'help-center', label: 'Help Center', icon: LifeBuoy },
        { id: 'projects', label: 'Projects', icon: FolderKanban },
        { id: 'team', label: 'Team', icon: UserCog },
        { id: 'settings', label: 'Settings', icon: SettingsIcon },
      ];
