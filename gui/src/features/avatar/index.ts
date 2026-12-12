/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §2.5):
 * - The shared avatar loader is its own feature: people, agents, groups and organisations all have avatars and
 *   every slice reads them, so no slice depends on the Agent surface for an avatar.
 * - Slices add `avatar: createAvatarPorts(input)` in their own `createPorts` and read with `useAvatar` /
 *   `useAvatars`; only the avatar page calls `set` and `upload`. Nothing else calls `avatar.*` directly.
 * - Layer 7 (2026-12-09): the avatar page's view, controller and back table are public here; the composition in
 *   app/routes/agents.tsx is their only consumer.
 */
export {
  avatarKey,
  type AvatarKey,
  type AvatarKeySubject,
  type ResolvedAvatar,
} from './impl/data/avatar-keys';
export {
  AVATAR_IMAGE_RULE,
  AvatarImageRejected,
  acceptsAvatarImage,
} from './impl/data/image-bytes';
export {
  createAvatarPorts,
  type AvatarChange,
  type AvatarPortInput,
  type AvatarPortRefusals,
  type AvatarPorts,
} from './impl/data/ports';
export { useAvatar, useAvatarImage, useAvatars } from './impl/data/use-avatar';
export { AVATAR_DECLARED_ERROR_TEXT, avatarFailureMessage } from './impl/data/avatar-errors';
export { AvatarPageView, type AvatarPageViewProps } from './impl/page/AvatarPageView';
export {
  avatarPageBack,
  type AvatarPageActions,
  type AvatarPageBack,
  type AvatarPageViewModel,
} from './impl/page/avatar-page-view-model';
export {
  useAvatarPageController,
  type AvatarDraftAccess,
  type AvatarPageController,
  type AvatarPageControllerInput,
} from './impl/page/use-avatar-page-controller';
