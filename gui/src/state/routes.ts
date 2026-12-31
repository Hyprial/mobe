/**
 * Decision record (GUI rework F, 2026-12-08; interface F-interfaces.md §1, §8):
 * - A route is a page plus its own parameters; `GuiPage` is only the page name of a route. Every page of the
 *   prototype has one route; parameters are optional so `{ page: 'org' }` still means "the current org".
 * - `chat` is the default route; on a phone a chat route without a conversation is the recent-conversation list.
 *   `targetUri` opens or starts the conversation with a target (通讯录「发消息」); `focusMessageId` asks the chat
 *   page to scroll to one message. The shell only passes them on.
 * - A route is built from a page name alone (`pageRoute`) only where the page needs no parameter. The entries
 *   that remember just a page name (the formal entry and the mobile shell) used to rebuild a route like
 *   `{ page: 'avatar' }` with its `subject` missing while the type claimed it was there. Where only such a page
 *   name is known, `landingRoute` lands on the chat page instead; the list of pages that need parameters is one
 *   constant, checked against the route type by the compiler.
 * - `chooseModel` opens the edit page at the model of the member that waits for one (#3026).
 * - Shell popovers split into anchored popovers and modal hosts (`org-dialog`, `logout-confirm`,
 *   `mobile-pairing`); the shell
 *   renders the frame, the owning route module supplies the content.
 * - The shell remembers the last chat route in memory only so 「返回对话」 can go back to it.
 * - The organisation being viewed (owner item 15) is GUI-local shell state: P3's switcher writes it, every slice
 *   reads it, nothing writes it to the daemon. null = the daemon's current organisation.
 * - A shared post is a mobe:// reference (an OrgFS path, owner item 40); `feed.shareLink` carries it as is. The
 *   shell reads no URL fragment; any page that meets such a reference navigates to the feed with it.
 */

export type ObjectPanelSubject =
  | { readonly kind: 'agent'; readonly agentId: string }
  | { readonly kind: 'group'; readonly conversationId: string; readonly addMembers?: true }
  | { readonly kind: 'person'; readonly userId: string };

type CreationDirectory = { readonly id: string; readonly spaceId: string; readonly owner: string };

export type AvatarPageSubject =
  | { readonly kind: 'user' }
  | { readonly kind: 'agent'; readonly agentId: string }
  | { readonly kind: 'agent'; readonly agentId: null; readonly directory?: CreationDirectory }
  | { readonly kind: 'group'; readonly conversationId: string | null };

export type FeedFilter =
  | { readonly kind: 'tag'; readonly tag: string }
  | { readonly kind: 'conversation'; readonly conversationId: string }
  | { readonly kind: 'liked' }
  | { readonly kind: 'saved' }
  | { readonly kind: 'related' };

export type AgentEditTab = 'basics' | 'members' | 'flow' | 'run';
export type OrgTab = 'overview' | 'members' | 'sub-orgs' | 'machines' | 'topology' | 'files' | 'invites';
export type OrgManageTab = 'basics' | 'roster' | 'agents' | 'sub-orgs';
export type DeviceSection = 'overview' | 'services' | 'provider-keys' | 'platforms' | 'diagnostics' | 'updates';
export type SettingsSection = 'profile' | 'display-name' | 'appearance' | 'language' | 'account' | 'updates';

export interface FeedBlockRef {
  readonly conversationId: string;
  readonly blockId: string;
}

export type ChatRoute = {
  readonly page: 'chat';
  readonly conversationId?: string;
  readonly targetUri?: string;
  readonly orgId?: string;
  readonly draftId?: string;
  readonly focusMessageId?: string;
};

export type GuiRoute =
  | ChatRoute
  | { readonly page: 'chat-new' }
  | { readonly page: 'group-new' }
  | { readonly page: 'contacts' }
  | {
      readonly page: 'agent-create';
      readonly directory?: CreationDirectory;
    }
  | { readonly page: 'agent-edit'; readonly agentId: string; readonly tab?: AgentEditTab; readonly focusTitle?: true; readonly chooseModel?: true }
  | { readonly page: 'avatar'; readonly subject: AvatarPageSubject }
  | { readonly page: 'feed'; readonly filter?: FeedFilter; readonly block?: FeedBlockRef; readonly shareLink?: string; readonly orgId?: string }
  | { readonly page: 'notifications' }
  | { readonly page: 'device'; readonly deviceId?: string; readonly section?: DeviceSection; readonly returnToProviders?: true; readonly providerSetup?: 'api-key' | 'subscription' }
  | { readonly page: 'settings'; readonly section?: SettingsSection }
  | { readonly page: 'org'; readonly orgId?: string; readonly tab?: OrgTab }
  | { readonly page: 'org-manage'; readonly orgId?: string; readonly tab?: OrgManageTab };

export type GuiPage = GuiRoute['page'];

/** The pages whose route is complete with the page name alone. */
export type GuiPageWithoutRequiredParams = {
  [P in GuiPage]: { page: P } extends Extract<GuiRoute, { page: P }> ? P : never;
}[GuiPage];

export type GuiPageWithRequiredParams = Exclude<GuiPage, GuiPageWithoutRequiredParams>;

const PAGES_WITH_REQUIRED_PARAMS = {
  'agent-edit': true,
  avatar: true,
} as const satisfies Record<GuiPageWithRequiredParams, true>;

export function pageRoute(page: GuiPageWithoutRequiredParams): GuiRoute {
  return { page };
}

/** Where only a page name is known: the page's route, or the chat page for a page that needs parameters. */
export function landingRoute(page: GuiPage): GuiRoute {
  return page in PAGES_WITH_REQUIRED_PARAMS ? { page: 'chat' } : pageRoute(page as GuiPageWithoutRequiredParams);
}

export const GUI_PAGES: readonly GuiPage[] = [
  'chat',
  'chat-new',
  'group-new',
  'contacts',
  'agent-create',
  'agent-edit',
  'avatar',
  'feed',
  'notifications',
  'device',
  'settings',
  'org',
  'org-manage',
];

export const DEFAULT_ROUTE: GuiRoute = { page: 'chat' };

export type ShellAnchoredPopover = 'plus' | 'account' | 'notifications' | 'devices' | 'org-switcher' | 'search';
export type ShellModal = 'org-dialog' | 'org-join-dialog' | 'org-request-dialog' | 'logout-confirm' | 'mobile-pairing';
export type ShellPopover = ShellAnchoredPopover | ShellModal;

export const SHELL_MODALS: readonly ShellModal[] = ['org-dialog', 'org-join-dialog', 'org-request-dialog', 'logout-confirm', 'mobile-pairing'];

export function isShellModal(popover: ShellPopover): popover is ShellModal {
  return (SHELL_MODALS as readonly string[]).includes(popover);
}

export interface ShellState {
  readonly popover: ShellPopover | null;
  readonly panel: ObjectPanelSubject | null;
  readonly sidebarCollapsed: boolean;
  readonly lastChat: ChatRoute | null;
  readonly returnToGroupForm: boolean;
  readonly currentOrgId: string | null;
}

export const INITIAL_SHELL_STATE: ShellState = {
  popover: null,
  panel: null,
  sidebarCollapsed: false,
  lastChat: null,
  returnToGroupForm: false,
  currentOrgId: null,
};

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value === null || typeof value !== 'object') return value;
  return Object.keys(value)
    .filter((key) => (value as Record<string, unknown>)[key] !== undefined)
    .sort()
    .map((key) => [key, canonical((value as Record<string, unknown>)[key])]);
}

export function routeEquals(a: GuiRoute, b: GuiRoute): boolean {
  return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
}

export function routeOf<T extends { readonly type: string }>(action: T & GuiRoute): GuiRoute {
  const { type: _type, ...route } = action;
  return route as unknown as GuiRoute;
}

export function backToChatRoute(lastChat: ChatRoute | null): ChatRoute {
  if (!lastChat) return { page: 'chat' };
  const { focusMessageId: _focus, ...rest } = lastChat;
  return rest;
}
