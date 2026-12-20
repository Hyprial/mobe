/**
 * Decision record (GUI rework F, 2026-12-08):
 * - D11 update: the default avatar is one of 4 shapes × 4 hues from mobe-figure; the old 8 colourways and the
 *   kaomoji faces are retired.
 * - The daemon has no avatar field yet. `defaultMobeLook` derives a look from a stable id so the same subject
 *   always shows the same mobé; it is a presentation rule, never written back. A look from the daemon wins.
 *   For agents the stable id is the agentId (`a.<id>`), never the renamable actor name.
 * - Organisations have no mobé: an inverted rounded tile with the first letter (prototype `orgInitial`).
 */

export type MobeShape = 'oval' | 'triangle' | 'bean' | 'droplet';
export type MobeHue = 'amber' | 'blue' | 'purple' | 'pink';

export interface MobeLook {
  readonly shape: MobeShape;
  readonly hue: MobeHue;
  /** exploration: stable id the look was derived from, used as the generator seed */
  readonly seed?: string;
}

export type AvatarActivity = 'idle' | 'thinking' | 'working' | 'stopped';

export type AvatarSubject =
  | { readonly kind: 'person'; readonly name: string; readonly image?: string | null; readonly look?: MobeLook | null }
  | { readonly kind: 'agent'; readonly name: string; readonly image?: string | null; readonly look?: MobeLook | null }
  | { readonly kind: 'group'; readonly name: string; readonly image?: string | null; readonly members: readonly MobeLook[] }
  | { readonly kind: 'org'; readonly name: string; readonly image?: string | null };

export const MOBE_SHAPES: readonly { readonly id: MobeShape; readonly label: string }[] = [
  { id: 'oval', label: '矮椭圆' },
  { id: 'triangle', label: '圆角三角' },
  { id: 'bean', label: '弯豆' },
  { id: 'droplet', label: '偏斜水滴' },
];

export const MOBE_HUES: readonly { readonly id: MobeHue; readonly label: string }[] = [
  { id: 'amber', label: '琥珀' },
  { id: 'blue', label: '蓝' },
  { id: 'purple', label: '紫' },
  { id: 'pink', label: '粉' },
];

const KIND_SUFFIX: Readonly<Record<AvatarSubject['kind'], string>> = {
  person: '',
  agent: '（Agent）',
  group: '（群聊）',
  org: '（组织）',
};

const ACTIVITY_SUFFIX: Readonly<Record<AvatarActivity, string>> = {
  idle: '',
  thinking: ' · 思考中',
  working: ' · 进行中',
  stopped: ' · 已停止',
};

export function avatarLabel(subject: AvatarSubject, activity: AvatarActivity = 'idle'): string {
  return `${subject.name}${KIND_SUFFIX[subject.kind]}${ACTIVITY_SUFFIX[activity]}`;
}

function hash(text: string): number {
  let value = 2166136261;
  for (let index = 0; index < text.length; index += 1) {
    value ^= text.charCodeAt(index);
    value = Math.imul(value, 16777619) >>> 0;
  }
  return value;
}

export function defaultMobeLook(stableId: string): MobeLook {
  const value = hash(stableId);
  return {
    shape: MOBE_SHAPES[value % MOBE_SHAPES.length]!.id,
    hue: MOBE_HUES[Math.floor(value / MOBE_SHAPES.length) % MOBE_HUES.length]!.id,
    seed: stableId,
  };
}
