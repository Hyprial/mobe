export { getChatUnavailableNotice } from './impl/chat-copy';
export { prepareTrialChat } from './impl/assistant/trial';
export { useSharedConnectedChat } from './impl/controller/shared-connected-chat';
export {
  chatRouteKey,
  routeForTarget,
  selectionForRoute,
  type ChatDirectory,
  type ChatRouteRef,
  type ChatSelection,
} from './impl/controller/route-bridge';
export {
  recentAvatarSubject,
  recentRows,
  recentTime,
  recentsViewModel,
  type RecentRow,
  type RecentRowAvatar,
  type RecentsActions,
  type RecentsEnrichment,
  type RecentsSource,
  type RecentsStatus,
  type RecentsViewModel,
} from './impl/recents/recents-view-model';
export { RecentsView, ConnectedRecents } from './impl/recents/RecentsView';
export { MobeCard } from './impl/recents/MobeCard';
export {
  CollaborationGuide,
  ConnectedCollaborationGuide,
  type CollaborationGuideProps,
} from './impl/recents/CollaborationGuide';
export {
  COLLABORATION_GUIDE_HISTORY_KEY,
  extractOwnAgentIds,
  mergeGuideGroups,
  readGuideDismissed,
  resolveTargetGroupId,
  selectCollaborationGuideCards,
  stepGuideIndex,
  writeGuideDismissed,
  type CollaborationGuideCard,
  type CollaborationGuideCardId,
  type CollaborationGuideFacts,
  type OwnAgentIdsInput,
} from './impl/recents/guide/guide-model';
export {
  useCollaborationGuide,
  type CollaborationGuideAccess,
  type CollaborationGuideShell,
  type ConnectedCollaborationGuideInput,
  type ConnectedCollaborationGuideResult,
} from './impl/recents/guide/use-collaboration-guide';
export { ChatNewView } from './impl/new/ChatNewView';
export { GroupNewView } from './impl/new/GroupNewView';
export { useChatNewController, useGroupNewController } from './impl/new/use-new-controllers';
export { chatNewViewModel, groupNewViewModel, validateGroupTitle, validateGroupCreate, type GroupCandidateSeed }
  from './impl/new/new-view-model';
export { useConversationDirectory, type ConversationDirectory, type ConversationDirectoryInput }
  from './impl/recents/use-conversation-directory';
export {
  chatViewModel,
  type ChatActions,
  type ChatComposerModel,
  type ChatHistoryInput,
  type ChatMembership,
  type ChatModelInput,
  type ChatStatus,
  type ChatSubjectModel,
  type ChatViewModel,
  type OutgoingModel,
} from './impl/chat-view-model';
export {
  filterMentionCandidates,
  insertMention,
  mentionCandidates,
  mentionOptionLabel,
  mentionQuery,
  mentionsStillInDraft,
  type MentionCandidate,
  type MentionCandidatesModel,
  type MentionQuery,
} from './impl/composer/mention-model';
export {
  chatItems,
  messageSegments,
  replyLabel,
  splitReferences,
  timeSeparatorLabel,
  type ChatItem,
  type DeliveryModel,
  type MessageItemModel,
  type QuoteModel,
  type SystemEventModel,
  type TextSegment,
  type TimeSeparatorModel,
} from './impl/message/message-view-model';
export { ChatView, type ChatViewProps } from './impl/ChatView';
export { useChatController, type ChatController, type ChatControllerInput } from './impl/controller/use-chat-controller';
export {
  createConversationPorts,
  type ConversationPorts,
  type ConversationReadMarkResult,
  type ConversationUnreadItem,
  type ConversationUnreadPreview,
} from './impl/ports';
export { GroupPanel } from './impl/panel/GroupPanel';
export { PersonPanel } from './impl/panel/PersonPanel';
export { useGroupPanel, type GroupPanelInput } from './impl/panel/use-group-panel';
export { usePersonPanel, type PersonPanelInput } from './impl/panel/use-person-panel';
export type { GroupPanelActions, GroupPanelModel, PanelMember, PersonPanelModel } from './impl/panel/group-panel-model';
