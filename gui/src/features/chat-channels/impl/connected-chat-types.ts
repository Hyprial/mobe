import type { UnavailableDetail } from '../../../components/notifications';
import type { ConversationMessage, SessionTarget } from '../../../state/gui-view-model';
import type { OperationStatus } from '../../../state/operation-lifecycle';
import type { ChatSendApi } from './daemon-api';
import type { ConversationHead, ConversationKind, ConversationPage, GroupHead, HistoryPage, HistoryMode, QueryEntry } from './message-read-api';
import type { HistoryProgress } from './history-progress';
import type { TabDrafts } from './tab-drafts';
import type { ComposerDrafts } from './composer-draft';
import type { ReadChatTargets } from './direct-targets';

export interface ConnectedChatPort {
  readonly draftStore?: TabDrafts;
  readonly targets?: ReadChatTargets;
  readonly query?: (view: 'inbox' | 'outbox') => Promise<readonly QueryEntry[]>;
  readonly conversations?: (cursor?: string, kinds?: readonly ConversationKind[]) => Promise<ConversationPage>;
  readonly includeGroups?: boolean;
  readonly history?: (documentId: string, cursor?: string, mode?: HistoryMode) => Promise<HistoryPage>;
  readonly send?: ChatSendApi;
  /** Raised when the user operates a read or send that the composition refused before dispatch. */
  readonly reportUnavailable?: (subject: string, detail: UnavailableDetail) => void;
  /** Trusted host identity; used only to label the reader's own messages. */
  readonly identity?: string;
  readonly isCurrentSession?: () => boolean;
}

export interface ConnectedChatOperation {
  readonly targetId: string;
  readonly requestId: string;
  readonly status: OperationStatus;
  readonly canRetry: false;
  readonly error?: string;
}

export interface ConnectedChatEntry extends HistoryProgress {
  /** The id `message.send` takes; also the session selector's value. */
  readonly conversationId: string | null;
  /** The conversation document (`c.` id) history is read from; null until a directory head names it. */
  readonly documentId?: string | null;
  readonly historyStatus: 'loading' | 'ready' | 'error' | 'unconfirmed' | 'new' | 'unread';
  readonly historyError?: string;
  readonly historyRevoked?: boolean;
  readonly pendingMessage?: ConversationMessage;
  readonly messages: readonly ConversationMessage[];
  readonly loadingMore?: boolean;
  readonly operation?: ConnectedChatOperation;
  /** Exact wire copy for the active dispatch; never a claim of delivery. */
  readonly notice?: string;
}

export interface ConnectedChatSnapshot extends ComposerDrafts {
  readonly participant?: string;
  readonly status: 'loading' | 'ready' | 'error';
  readonly targetRefresh?: { status: 'loading' } | { status: 'error'; error: string };
  readonly error?: string;
  /** Page-level notice outside the selected object (directory/recovery). */
  readonly notice?: string;
  readonly directoryNotice?: string;
  readonly targets: readonly SessionTarget[];
  readonly sessions: readonly ConversationHead[];
  readonly groups: readonly GroupHead[];
  readonly groupsUnknown: boolean;
  readonly conversationTargetIds: readonly string[];
  readonly activeTargetId: string | null;
  /** A tab-local operation key is still unsettled; only a key lookup may close it. */
  readonly recoveryPending: boolean;
  /** A start-up discovery read was refused: a target without a conversation is not known to have none. */
  readonly conversationsUnknown: boolean;
  readonly entries: Readonly<Record<string, ConnectedChatEntry>>;
}
