/**
 * Decision record (GUI rework P2 layer 7, 2026-12-09; P2-plan §1.9, §2.3, v2.10, F §8.7-2, §9.1):
 * - The page serves agents (P2), the user (P4) and groups (P1) from the route subject. A subject with an id is saved
 *   at once with `avatar.set` against the loader's revision; a subject without one (`agent:new`, `group:new`) is a
 *   draft written to the shell's avatar draft store under the F §8.7-2 key, which the page that opened it commits.
 * - The way back is derived from the subject and names its target (table in P2-plan §1.9): agent + id → agent-edit
 *   「返回 Agent 设置」, agent + null → agent-create 「返回创建 Agent」, user → settings 「返回用户设置」, group + null →
 *   group-new 「返回新建群聊」, group + id → the chat (the group panel is not a route) 「返回对话」.
 * - A user subject needs the signed-in owner; without one there is nothing to load or save and only the preview shows.
 * - The draft store is read first on entry, then the loader; with neither the preview is the stable default look
 *   (`a.<id>` for agents, the draft key for new subjects).
 * - Shape, colour, image and 完成 render when connected ports and a valid target exist (for a saved subject, the
 *   subject maps to a daemon avatar); without connected ports or a valid target the page is preview only.
 */
import {
  MOBE_HUES,
  MOBE_SHAPES,
  defaultMobeLook,
  type AvatarSubject,
  type MobeHue,
  type MobeLook,
  type MobeShape,
} from '../../../../components/avatar';
import type { AvatarPageSubject, GuiRoute } from '../../../../state/routes';
import { avatarKey, fallbackAvatar, type AvatarKey } from '../data/avatar-keys';

export type AvatarPageTarget =
  | { readonly kind: 'saved'; readonly key: AvatarKey; readonly draftKey: string }
  | { readonly kind: 'draft'; readonly draftKey: string }
  | { readonly kind: 'none' };

export interface AvatarPageBack {
  readonly label: string;
  readonly route: GuiRoute | null;
}

export interface AvatarChoice {
  readonly look: MobeLook;
  readonly imageId: string | null;
}

export interface AvatarUploadState {
  readonly sentBytes: number;
  readonly totalBytes: number;
  readonly state: 'running' | 'unknown' | 'failed';
}

export interface AvatarPageViewModel {
  readonly title: string;
  readonly backLabel: string;
  readonly preview: AvatarSubject;
  readonly current: string;
  readonly look: MobeLook;
  readonly hasImage: boolean;
  readonly mobeTitle: string;
  readonly uploadLabel: string;
  readonly upload: AvatarUploadState | null;
  readonly progressText: string | null;
  readonly saving: boolean;
  readonly busy: boolean;
}

export interface AvatarPageActions {
  readonly onShape?: (shape: MobeShape) => void;
  readonly onHue?: (hue: MobeHue) => void;
  readonly onUpload?: (file: File) => void;
  readonly onUploadRefused?: () => void;
  readonly onCancelUpload?: () => void;
  readonly onRemoveImage?: () => void;
  readonly onDone?: () => void;
  readonly onBack: () => void;
}

export const AVATAR_PAGE_TITLE = '头像';
export const AVATAR_IMAGE_NOTE = 'JPG / PNG，5 MB 以内';
export const MOBE_NOTE = 'mobé 的形状和颜色在创建时随机分配，之后可以自己换。';

/** Where the avatar page goes back to, and what its back control says; `route: null` is the chat. */
export function avatarPageBack(subject: AvatarPageSubject): AvatarPageBack {
  switch (subject.kind) {
    case 'agent':
      return subject.agentId === null
        ? {
          label: '返回创建 Agent',
          route: { page: 'agent-create', ...(subject.directory ? { directory: subject.directory } : {}) },
        }
        : { label: '返回 Agent 设置', route: { page: 'agent-edit', agentId: subject.agentId } };
    case 'user':
      return { label: '返回用户设置', route: { page: 'settings' } };
    case 'group':
      return subject.conversationId === null
        ? { label: '返回新建群聊', route: { page: 'group-new' } }
        : { label: '返回对话', route: null };
  }
}

/** What the page loads and saves for a subject. */
export function avatarPageTargetOf(subject: AvatarPageSubject, owner: string | null): AvatarPageTarget {
  switch (subject.kind) {
    case 'agent':
      return subject.agentId === null
        ? { kind: 'draft', draftKey: 'agent:new' }
        : { kind: 'saved', key: avatarKey({ kind: 'agent', agentId: subject.agentId }), draftKey: `agent:${subject.agentId}` };
    case 'user':
      return owner ? { kind: 'saved', key: avatarKey({ kind: 'user', owner }), draftKey: 'user' } : { kind: 'none' };
    case 'group':
      return subject.conversationId === null
        ? { kind: 'draft', draftKey: 'group:new' }
        : {
            kind: 'saved',
            key: avatarKey({ kind: 'group', conversationId: subject.conversationId }),
            draftKey: `group:${subject.conversationId}`,
          };
  }
}

/** The stable seed of a target's default look. */
export function defaultLookOf(target: AvatarPageTarget, subject: AvatarPageSubject): MobeLook {
  if (target.kind === 'saved') return fallbackAvatar(target.key).look ?? defaultMobeLook(target.key);
  if (target.kind === 'draft') return defaultMobeLook(target.draftKey);
  return defaultMobeLook(subject.kind);
}

function shapeLabel(shape: MobeShape): string {
  return MOBE_SHAPES.find((item) => item.id === shape)?.label ?? shape;
}

function hueLabel(hue: MobeHue): string {
  return MOBE_HUES.find((item) => item.id === hue)?.label ?? hue;
}

/** 「当前：图片」 or 「当前：mobé · <形状> · <颜色>」. */
export function currentText(choice: AvatarChoice): string {
  return choice.imageId !== null ? '当前：图片' : `当前：mobé · ${shapeLabel(choice.look.shape)} · ${hueLabel(choice.look.hue)}`;
}

function kib(bytes: number): string {
  return `${Math.max(0, Math.round(bytes / 1024))} KB`;
}

/** The upload line: progress while running, the outcome otherwise. */
export function progressTextOf(upload: AvatarUploadState | null): string | null {
  if (!upload) return null;
  if (upload.state === 'running') return `上传中 ${kib(upload.sentBytes)} / ${kib(upload.totalBytes)}`;
  if (upload.state === 'unknown') return '上传结果未知，请重新上传';
  return '上传没有完成';
}

export interface AvatarPageSource {
  readonly subject: AvatarPageSubject;
  readonly choice: AvatarChoice;
  readonly imageUrl: string | null;
  readonly upload: AvatarUploadState | null;
  readonly saving: boolean;
  readonly busy: boolean;
}

/** The avatar page's view model. */
export function buildAvatarPageViewModel(source: AvatarPageSource): AvatarPageViewModel {
  const { choice, subject } = source;
  const hasImage = choice.imageId !== null;
  const image = hasImage ? source.imageUrl : null;
  const name = subject.kind === 'user' ? '我' : subject.kind === 'agent' ? 'Agent' : '群聊';
  const preview: AvatarSubject = subject.kind === 'agent'
    ? { kind: 'agent', name, look: choice.look, image }
    : { kind: 'person', name, look: choice.look, image };
  return {
    title: AVATAR_PAGE_TITLE,
    backLabel: avatarPageBack(subject).label,
    preview,
    current: currentText(choice),
    look: choice.look,
    hasImage,
    mobeTitle: hasImage ? 'mobé（移除图片后显示）' : 'mobé',
    uploadLabel: hasImage ? '换一张图片' : '上传图片',
    upload: source.upload,
    progressText: progressTextOf(source.upload),
    saving: source.saving,
    busy: source.busy,
  };
}
