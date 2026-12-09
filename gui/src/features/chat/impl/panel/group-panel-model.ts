/**
 * Decision record (GUI rework P1 layer F, 2026-12-09; P1-plan §1.13–§1.16, §2.3):
 * - The group panel has three in-panel views: members, edit (name and avatar entry) and add members. Optional
 *   actions are absent when their port or permission is absent, and the view draws no control for them.
 * - The person panel has no actions (D5). Presence, sub-organisation, role and contact rows have no source this
 *   round, so `rows` holds only rows with data and `presence` stays null until the organisation slice exports one.
 */
import type { AvatarSubject } from '../../../../components/avatar';
import type { ObjectPanelSubject } from '../../../../state/routes';

export interface PanelMember {
  readonly id: string;
  readonly label: string;
  readonly typeLabel: string;
  readonly avatar: AvatarSubject;
  readonly subject: ObjectPanelSubject | null;
}

export interface GroupPanelModel {
  readonly id: string;
  readonly view: 'members' | 'edit' | 'add';
  readonly title: string;
  readonly titleDraft: string;
  readonly avatar: AvatarSubject;
  readonly status: 'loading' | 'ready' | 'error';
  readonly error: string | null;
  readonly members: readonly PanelMember[];
  readonly titleWrite: { readonly busy: boolean; readonly unknown: boolean; readonly error: string | null };
  readonly add: {
    readonly busy: boolean;
    readonly status: 'loading' | 'ready' | 'error';
    readonly error: string | null;
    readonly candidates: readonly PanelMember[];
    readonly selected: readonly string[];
    readonly failed: { readonly id: string; readonly notice: string } | null;
  };
}

export interface GroupPanelActions {
  readonly onClose: () => void;
  readonly onBack: () => void;
  readonly onRetryRead?: () => void;
  readonly onOpenMember: (subject: ObjectPanelSubject) => void;
  readonly onEdit?: () => void;
  readonly onAvatar?: () => void;
  readonly onTitleDraft: (title: string) => void;
  readonly onSaveTitle?: () => void;
  readonly onConfirmTitle?: () => void;
  readonly onAdd?: () => void;
  readonly onToggle: (id: string, checked: boolean) => void;
  readonly onAddSelected: () => void;
  readonly onRetryCandidates?: () => void;
  readonly onRetryMember?: () => void;
  readonly onDismissMember?: () => void;
}

export interface PersonPanelModel {
  readonly userId: string;
  readonly name: string;
  readonly avatar: AvatarSubject;
  readonly presence: string | null;
  readonly rows: readonly { readonly label: string; readonly value: string }[];
}
