/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §2.5):
 * - The shared avatar loader is its own feature: people, agents, groups and organisations all have avatars and
 *   every slice reads them, so no slice depends on the Agent surface for an avatar.
 * - Slices add `avatar: createAvatarPorts(input)` in their own `createPorts` and read with `useAvatar` /
 *   `useAvatars`; only the avatar page calls `set` and `upload`. Nothing else calls `avatar.*` directly.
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
  type AvatarPorts,
} from './impl/data/ports';
export { useAvatar, useAvatars } from './impl/data/use-avatar';
export { AVATAR_DECLARED_ERROR_TEXT, avatarFailureMessage } from './impl/data/avatar-errors';
