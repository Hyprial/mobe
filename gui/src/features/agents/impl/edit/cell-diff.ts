/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.6, prototype `diffDoc` / `extraDiff`):
 * - The review page lists what publishing would change, grouped by tab in the order 身份 / 运行 / 平台接入;
 *   a group without lines is left out. The line wording follows the prototype: 「＋ 成员 x」「－ 成员 x」
 *   「成员 x」 with 「A → B」, 「入口成员」, 「＋ 连接」「－ 连接」, 「名字」「职责」「头像 mobé」「头像图片」.
 * - Show an explicit cell.entry selection even when another member is removed before publishing.
 * - Values the cell does not hold (name, avatar, working directory) come in as `extra`; an eligible stopped local
 *   Agent may include its working-directory draft in the explicit save-and-start review.
 * - An unreadable connection is never listed; it is carried untouched by the draft.
 */
import { MOBE_HUES, MOBE_SHAPES, type MobeLook } from '../../../../components/avatar';
import type { AgentEditTab } from '../../../../state/routes';
import {
  ADAPTER_ROLE,
  adapterRoute,
  draftFromCell,
  edges,
  harnessRefs,
  HARNESS_ROLE,
  type CellDocument,
  type CellDraft,
  type ConnectionDraft,
  type MemberDraft,
} from './cell-draft';

export interface DiffLine {
  readonly label: string;
  readonly value: string;
}

export interface DiffGroup {
  readonly section: AgentEditTab;
  readonly title: string;
  readonly lines: readonly DiffLine[];
}

export interface DiffExtra {
  readonly name?: readonly [string, string];
  readonly look?: readonly [MobeLook, MobeLook];
  readonly image?: 'uploaded' | 'removed';
  readonly cwd?: readonly [string, string];
  readonly models?: readonly DiffLine[];
  readonly session?: DiffLine;
}

export interface DiffNames {
  readonly adapter?: (adapterId: string) => string;
}

const SECTION_TITLE: Readonly<Record<AgentEditTab, string>> = {
  basics: '身份',
  members: '运行',
  flow: '平台接入',
  run: '运行',
};
const SECTIONS: readonly AgentEditTab[] = ['basics', 'members', 'flow'];

export const CONNECTION_LABEL: Readonly<Record<string, string>> = {
  user: '推送给你',
  done: '完成后交给',
  ask: '需要帮助时问',
};

const UNSET = '—';

function text(value: unknown): string {
  return typeof value === 'string' && value ? value : UNSET;
}

/** One line describing a member, as the review page and member rows show it. */
export function memberSummary(draft: CellDraft, member: MemberDraft, names: DiffNames = {}): string {
  if (member.role === HARNESS_ROLE) return `${text(member.data?.kind)} · ${text(member.data?.model)}`;
  if (member.role === ADAPTER_ROLE) {
    const adapter = typeof member.data?.adapter === 'string' ? names.adapter?.(member.data.adapter) ?? member.data.adapter : UNSET;
    return `平台接入 · ${adapter} · ${adapterRoute(draft, member.ref) ?? '默认路由'}`;
  }
  return member.role;
}

/** One connection as the flow tab and the review page show it. */
export function connectionSummary(connection: ConnectionDraft): string {
  const labels = connection.on.map((label) => CONNECTION_LABEL[label] ?? label).join('、');
  return `${connection.from} → ${connection.to} · ${labels}${connection.route ? ` · ${connection.route}` : ''}`;
}

function lookName(look: MobeLook): string {
  const shape = MOBE_SHAPES.find((entry) => entry.id === look.shape)?.label ?? look.shape;
  const hue = MOBE_HUES.find((entry) => entry.id === look.hue)?.label ?? look.hue;
  return `${shape} · ${hue}`;
}

function memberLines(base: CellDraft, draft: CellDraft, names: DiffNames): DiffLine[] {
  const lines: DiffLine[] = [];
  for (const member of draft.members) {
    const before = base.members.find((entry) => entry.ref === member.ref);
    const now = memberSummary(draft, member, names);
    if (!before) {
      lines.push({ label: `＋ 成员 ${member.ref}`, value: now });
      continue;
    }
    const then = memberSummary(base, before, names);
    if (then !== now) lines.push({ label: `成员 ${member.ref}`, value: `${then} → ${now}` });
  }
  for (const before of base.members) {
    if (!draft.members.some((entry) => entry.ref === before.ref)) {
      lines.push({ label: `－ 成员 ${before.ref}`, value: memberSummary(base, before, names) });
    }
  }
  if (base.entry !== draft.entry && (draft.entry !== null || harnessRefs(draft).length > 1)) {
    lines.push({ label: '入口成员', value: `${text(base.entry)} → ${text(draft.entry)}` });
  }
  return lines;
}

function flowLines(base: CellDraft, draft: CellDraft): DiffLine[] {
  const before = edges(base).map(connectionSummary);
  const after = edges(draft).map(connectionSummary);
  return [
    ...after.filter((line) => !before.includes(line)).map((value) => ({ label: '＋ 连接', value })),
    ...before.filter((line) => !after.includes(line)).map((value) => ({ label: '－ 连接', value })),
  ];
}

function basicsLines(base: CellDraft, draft: CellDraft, extra: DiffExtra): DiffLine[] {
  const lines: DiffLine[] = [];
  if (extra.name && extra.name[0] !== extra.name[1]) {
    lines.push({ label: '名字', value: `${text(extra.name[0])} → ${text(extra.name[1])}` });
  }
  if (base.responsibility !== draft.responsibility) {
    lines.push({ label: '职责', value: `${text(base.responsibility)} → ${text(draft.responsibility)}` });
  }
  if (extra.image) lines.push({ label: '头像图片', value: extra.image === 'uploaded' ? '已上传新图片' : '移除图片' });
  if (extra.look && (extra.look[0].shape !== extra.look[1].shape || extra.look[0].hue !== extra.look[1].hue)) {
    lines.push({ label: '头像 mobé', value: `${lookName(extra.look[0])} → ${lookName(extra.look[1])}` });
  }
  return lines;
}

/** The review page groups for a draft over its base; empty when publishing would change nothing. */
export function diffGroups(
  base: CellDocument | null,
  draft: CellDraft,
  extra: DiffExtra = {},
  names: DiffNames = {},
): readonly DiffGroup[] {
  const before = base ? draftFromCell(base) : { members: [], entry: null, connections: null, responsibility: null };
  const bySection: Readonly<Record<AgentEditTab, DiffLine[]>> = {
    basics: basicsLines(before, draft, extra),
    members: [
      ...memberLines(before, draft, names),
      ...(extra.models ?? []),
      ...(extra.session ? [extra.session] : []),
      ...(extra.cwd && extra.cwd[0] !== extra.cwd[1]
        ? [{ label: '工作目录', value: `${text(extra.cwd[0])} → ${text(extra.cwd[1])}` }]
        : []),
    ],
    flow: flowLines(before, draft),
    run: [],
  };
  return SECTIONS
    .filter((section) => bySection[section].length > 0)
    .map((section) => ({ section, title: SECTION_TITLE[section], lines: bySection[section] }));
}
