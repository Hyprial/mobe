/*
 * Decision record (GUI rework F, 2026-12-09):
 * - `AppState.route` is the full route of `page`; a state built before routes existed carries only `page`. The
 *   reducer keeps the two in step.
 * - `AppState.shell` is the shell chrome: open popover, object panel, sidebar width and the organisation being
 *   viewed.
 * - Notices are the toast queue only. The local notification centre is deleted, so nothing is kept as a history
 *   or an unread count; a warning or an error is not dismissed on its own.
 * - A notice may carry an action (a 「刷新」 or 「立即查看」 button with what it runs). The toast host owns the
 *   rule that a toast with an action never leaves on its own (critic-486 M1, 2026-12-09).
 * - A notice's `source` is data for de-duplication only: no surface shows it (coordinator decision B, 2026-12-09).
 */
import type {
  ConnectionSummary,
  ConversationMessage,
  GuiPage,
  SessionAgent,
  SessionTarget,
} from './gui-view-model';
import type { ChatRoute, GuiRoute, ObjectPanelSubject, ShellPopover, ShellState } from './routes';

/** Toast severity; also decides whether a toast is dismissed on its own. */
export type NoticeTone = 'info' | 'success' | 'warning' | 'error';

/** An optional action offered on a toast: a 「刷新」 or 「立即查看」 button that stays until used or dismissed. */
export interface NoticeAction {
  readonly label: string;
  readonly onSelect: () => void;
}

/** One queued toast. */
export interface NoticeItem {
  readonly id: number;
  readonly tone: NoticeTone;
  readonly text: string;
  /**
   * Where the notice came from: an operation id (e.g.
   * connection.adapter.add) or a flow id (provider-login). Legacy set-notice
   * mirrors carry none and render as 来源未确认.
   */
  readonly source?: string;
  /** Overrides the tone default: true dismisses the toast after the usual delay. A toast with an action never leaves on its own. */
  readonly autoDismiss?: boolean;
  readonly action?: NoticeAction;
}
export type AgentFilter =
  | 'all'
  | 'available'
  | 'needs-connection'
  | 'disabled'
  | 'unknown';


/**
 * Where the UI should put focus when a chat view is restored or revisited.
 * This is presentation intent only; it names no protocol operation and no
 * canonical message by itself.
 */
export type ChatFocusIntent =
  | { readonly kind: 'composer' }
  | { readonly kind: 'message'; readonly messageId: string }
  | { readonly kind: 'info-toggle' };

/**
 * How a local send resolves. `unavailable` means no send interface exists in
 * this build, so nothing may be reported as delivered.
 */
export type ChatSendMode = 'reply' | 'fail' | 'unavailable';

/**
 * Optional chat data supplied by a composition entry (tests or the development
 * preview). The product entry passes nothing and keeps its formal state.
 */
export interface ChatSeed {
  /** Targets a seeded composition starts with; the chat view itself reads only the capabilities. */
  readonly targets?: readonly [SessionAgent, ...SessionAgent[]];
  readonly activeTargetId?: string;
  readonly availableTargetId?: string;
  readonly threads?: Readonly<
    Record<string, readonly ConversationMessage[]>
  >;
  readonly sendMode?: ChatSendMode;
  readonly replyText?: string;
}

/** Which Agent-page panel is open. Presentation state only. */
export type AgentPanel =
  | { readonly kind: 'list' }
  | { readonly kind: 'create' }
  | { readonly kind: 'detail'; readonly agentId: string };

export interface TargetChatState {
  /** Authoritative message id, or null when nothing is selected. */
  readonly selectedMessageId: string | null;
  readonly focusIntent: ChatFocusIntent | null;
}

export interface AppState {
  readonly page: GuiPage;
  readonly route?: GuiRoute;
  readonly shell?: ShellState;
  readonly targets: readonly SessionAgent[];
  readonly connections: readonly ConnectionSummary[];
  readonly threads: Readonly<
    Record<string, readonly ConversationMessage[]>
  >;
  readonly activeTargetId: string;
  /** Per-target drafts. Switching target must not discard text. */
  readonly drafts: Readonly<Record<string, string>>;
  /** Per-target selection and focus restoration intent. */
  readonly targetChat: Readonly<Record<string, TargetChatState>>;
  readonly infoCollapsed: boolean;
  /** Delivery behaviour for local sends in this composition. */
  readonly chatSendMode: ChatSendMode;
  /** Text a local send shows as the Agent reply; empty when none is wired. */
  readonly chatReplyText: string;
  /** Monotonic counter for deterministic local message ids. */
  readonly messageSeq: number;
  /** Most recently opened conversation, or null before any is opened. */
  readonly lastChatTargetId: string | null;
  /** Agent detail "开始对话" intent; consumed by the connected chat page. */
  readonly chatIntentTargetId: string | null;
  readonly openedChatTargetIds?: readonly string[];
  /** Agent selected on the Agent page, or null when none is selected. */
  readonly selectedAgentId: string | null;
  /** Agent page panel: list, create form, or one Agent's detail. */
  readonly agentPanel: AgentPanel;
  readonly agentQuery: string;
  readonly agentFilter: AgentFilter;
  readonly accountMenuOpen: boolean;
  readonly logoutDialogOpen: boolean;
  readonly notice: string | null;
  /** Queued toasts; newest last. */
  readonly notices: readonly NoticeItem[];
  /** Identity the notices were raised under: null signed out, '' owner unknown, undefined before the first confirmation. */
  readonly sessionIdentity?: string | null;
}

/**
 * Presentation-state overlay injected by a composition entry (the development
 * preview's linked session, or a test). The product entry passes nothing; the
 * reducer stays the only in-app state authority.
 */
export interface StateSeed {
  readonly targets?: readonly SessionAgent[];
  readonly connections?: readonly ConnectionSummary[];
  readonly threads?: Readonly<
    Record<string, readonly ConversationMessage[]>
  >;
}

export type AppAction =
  | ({ readonly type: 'navigate' } & GuiRoute)
  | { readonly type: 'move-chat'; readonly route: ChatRoute }
  | { readonly type: 'shell-popover'; readonly popover: ShellPopover | null }
  | { readonly type: 'shell-panel'; readonly subject: ObjectPanelSubject | null }
  | { readonly type: 'shell-sidebar-collapsed'; readonly collapsed: boolean }
  | { readonly type: 'shell-current-org'; readonly orgId: string | null; readonly scopeChanged?: true }
  | { readonly type: 'open-chat'; readonly targetId: string }
  | { readonly type: 'open-agent-chat'; readonly targetId: string }
  | { readonly type: 'agent-deleted'; readonly targetId: string }
  | { readonly type: 'clear-chat-intent' }
  | { readonly type: 'open-agent'; readonly agentId: string }
  | { readonly type: 'open-agent-detail'; readonly agentId: string }
  | { readonly type: 'open-agent-create' }
  | { readonly type: 'close-agent-panel' }
  | {
      readonly type: 'set-draft';
      readonly value: string;
      readonly targetId?: string;
    }
  | {
      readonly type: 'chat-send';
      readonly targetId: string;
      readonly text: string;
    }
  | {
      readonly type: 'chat-resolve';
      readonly targetId: string;
      readonly messageId: string;
      readonly outcome: 'sent' | 'failed';
    }
  | {
      readonly type: 'chat-retry';
      readonly targetId: string;
      readonly messageId: string;
    }
  | {
      readonly type: 'select-message';
      readonly targetId: string;
      readonly messageId: string;
    }
  | {
      readonly type: 'set-focus-intent';
      readonly targetId: string;
      readonly intent: ChatFocusIntent;
    }
  | { readonly type: 'clear-focus-intent'; readonly targetId: string }
  | { readonly type: 'set-info-collapsed'; readonly collapsed: boolean }
  | { readonly type: 'set-agent-query'; readonly value: string }
  | { readonly type: 'set-agent-filter'; readonly filter: AgentFilter }
  | { readonly type: 'clear-agent-filters' }
  | { readonly type: 'toggle-account-menu'; readonly open: boolean }
  | { readonly type: 'request-logout' }
  | { readonly type: 'cancel-logout' }
  | { readonly type: 'confirm-logout' }
  | { readonly type: 'set-notice'; readonly text: string }
  | { readonly type: 'clear-notice' }
  | {
      readonly type: 'push-notice';
      readonly tone: NoticeTone;
      readonly text: string;
      /** Origin of the notice as `method · CODE`; omit when unknown. Data only: no surface shows it. */
      readonly source?: string;
      readonly autoDismiss?: boolean;
      readonly action?: NoticeAction;
      /** Account the notice belongs to; it is dropped when another one is signed in. Omit when it is raised at once. */
      readonly identity?: string;
    }
  | { readonly type: 'dismiss-notice'; readonly id: number }
  | { readonly type: 'session-identity'; readonly identity: string | null };

export function isChatTarget(target: SessionTarget): boolean {
  return target.kind === 'agent' && target.availability === 'available';
}
