/**
 * The host supplies identity for author labels. Pre-dispatch refusals use
 * reportUnavailable. A refused startup read leaves conversationsUnknown.
 * The selector and message.send use conversationId. Only a listed documentId
 * can be used to read or subscribe to history.
 * Entry notices describe dispatch, while page notices describe directory or
 * recovery state. An unsettled tab key requires lookup before confirmation.
 */
import type { OnboardingStatusResult } from '../../../client/generated/types';
import type { UnavailableDetail } from '../../../components/notifications';
import type { ConversationMessage, SessionTarget } from '../../../state/gui-view-model';
import type { OperationStatus } from '../../../state/operation-lifecycle';
import type { ChatSendApi } from './daemon-api';
import type { ConversationHead, ConversationKind, ConversationPage, GroupHead, HistoryPage, HistoryMode, QueryEntry } from './message-read-api';
import type { HistoryProgress } from './history-progress';
import type { TabDrafts } from './tab-drafts';
import type { ComposerDrafts } from './composer-draft';
import type { DirectoryListing } from './direct-targets';
import type { ReadChatTargets } from './direct-targets';

export interface ConnectedChatPort {
  readonly draftStore?: TabDrafts;
  readonly targets?: ReadChatTargets;
  readonly query?: (view: 'inbox' | 'outbox') => Promise<readonly QueryEntry[]>;
  readonly conversations?: (cursor?: string, kinds?: readonly ConversationKind[]) => Promise<ConversationPage>;
  readonly includeGroups?: boolean;
  readonly history?: (documentId: string, cursor?: string, mode?: HistoryMode) => Promise<HistoryPage>;
  readonly send?: ChatSendApi;
  readonly reportUnavailable?: (subject: string, detail: UnavailableDetail) => void;
  readonly identity?: string;
  readonly loginGeneration?: string;
  readonly login?: () => Promise<Pick<OnboardingStatusResult, 'ok' | 'phase' | 'authenticated' | 'owner' | 'userCell'>>;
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
  readonly conversationId: string | null;
  readonly documentId?: string | null;
  readonly historyStatus: 'loading' | 'ready' | 'error' | 'unconfirmed' | 'new' | 'unread';
  readonly historyError?: string;
  readonly historyRevoked?: boolean;
  readonly pendingMessage?: ConversationMessage;
  readonly messages: readonly ConversationMessage[];
  readonly loadingMore?: boolean;
  readonly operation?: ConnectedChatOperation;
  readonly notice?: string;
}

export interface ConnectedChatSnapshot extends ComposerDrafts {
  readonly participant?: string;
  readonly status: 'loading' | 'ready' | 'error';
  readonly targetRefresh?: { status: 'loading' } | { status: 'error'; error: string };
  readonly error?: string;
  readonly notice?: string;
  readonly directoryNotice?: string;
  readonly targets: readonly SessionTarget[];
  readonly listing?: DirectoryListing;
  readonly sessions: readonly ConversationHead[];
  readonly groups: readonly GroupHead[];
  readonly groupsUnknown: boolean;
  readonly conversationTargetIds: readonly string[];
  readonly activeTargetId: string | null;
  readonly recoveryPending: boolean;
  readonly conversationsUnknown: boolean;
  readonly entries: Readonly<Record<string, ConnectedChatEntry>>;
}
