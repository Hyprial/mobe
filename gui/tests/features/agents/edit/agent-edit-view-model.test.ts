/**
 * GUI rework P2 (2026-12-09; P2-plan §1.1–§1.6, §2.3): the edit page view model.
 * Runtime words follow the snapshot phase, the entry picker needs two harness members, adapter candidates are the
 * free adapters plus the member's own, connection targets follow the role rule, the review page is empty or a diff
 * from r<n> to r<n+1>, and create-only fields are absent while editing.
 */
import { describe, expect, it } from 'vitest';

import {
  buildAgentEditViewModel,
  runtimeOf,
  type AgentEditSource,
  type CellSnapshot,
} from '../../../../src/features/agents/impl/edit/agent-edit-view-model';
import {
  draftFromCell,
  emptyDraft,
  removeMember,
  setResponsibility,
  type CellDocument,
} from '../../../../src/features/agents/impl/edit/cell-draft';

function cell(): CellDocument {
  return {
    cellId: 'c.1',
    revision: 4,
    members: [
      { ref: 'lead', role: 'harness' },
      { ref: 'helper', role: 'harness' },
      { ref: 'lark', role: 'adapter' },
    ],
    params: {
      'cell.members': {
        lead: { kind: 'claude', model: 'opus', allow: ['Bash(ls)', 'Read'], deny: ['Write'] },
        helper: { kind: 'codex', model: 'gpt' },
        lark: { adapter: 'lark-research' },
      },
      'cell.entry': 'lead',
      'cell.connections': [
        { from: 'lead', on: 'user', to: 'lark', route: 'chat-a' },
        { from: 'lead', on: ['done'], to: 'helper' },
      ],
      responsibility: '整理周报',
    },
  };
}

function snapshot(members: readonly { name: string; phase: string; lastError?: string | null }[]): CellSnapshot {
  return { members: members.map((member) => ({ role: 'harness', running: false, lastError: null, ...member })) } as unknown as CellSnapshot;
}

function directoryRow(main: boolean): NonNullable<AgentEditSource['agentDirectory']>[number] {
  return {
    actor: 'research', uri: 'agent:team:node:research', agentId: 'a.research', displayName: 'Research', owner: 'team',
    host: 'node', provider: null, model: null, harness: null, preferredHarness: null, capabilities: [],
    runState: { runtime: 'offline' }, cwd: null, homeMtimeMs: null, createdAtMs: null,
    hasLastSessionId: null, lastActiveAtMs: null, main,
  };
}

function source(overrides: Partial<AgentEditSource> = {}): AgentEditSource {
  const base = cell();
  return {
    mode: { kind: 'edit', agentId: 'research' },
    status: 'ready',
    tab: 'basics',
    base,
    snapshot: null,
    draft: draftFromCell(base),
    agentId: 'research',
    displayName: 'Research',
    baseDisplayName: 'Research',
    look: { shape: 'bean', hue: 'blue' },
    baseLook: { shape: 'bean', hue: 'blue' },
    image: null,
    ownerName: 'Alice',
    responsibilitySupported: true,
    readOnlyStructure: false,
    adapters: [
      { adapterId: 'lark-research', name: 'Research 机器人', agent: 'research', online: true },
      { adapterId: 'lark-ops', name: 'Ops 机器人', agent: 'ops', online: false },
      { adapterId: 'lark-free', name: '空闲机器人', agent: null, online: true },
    ],
    routes: { 'lark-research': ['chat-a', 'chat-b'] },
    cwd: '~/work/research',
    startAfterCreate: true,
    runState: '运行中 · 本机',
    editor: null,
    review: false,
    publish: { state: 'idle' },
    ...overrides,
  };
}

describe('agent edit view model', () => {
  it.each([
    ['missing', 'uncreated'],
    ['starting', 'starting'],
    ['ready', 'ready'],
    ['in-turn', 'ready'],
    ['stopping', 'stopped'],
    ['stopped', 'stopped'],
    ['failed', 'failed'],
    [undefined, 'uncreated'],
  ] as const)('phase %s reads as %s', (phase, runtime) => {
    expect(runtimeOf(phase)).toBe(runtime);
  });

  it('lists harness and adapter members with runtime, entry and adapter names', () => {
    const model = buildAgentEditViewModel(source({
      snapshot: snapshot([{ name: 'lead', phase: 'in-turn' }, { name: 'helper', phase: 'failed', lastError: 'exit 1' }]),
    }));
    expect(model.title).toBe('编辑 Research');
    expect(model.revision).toBe(4);
    expect(model.members.harness).toEqual([
      { ref: 'lead', displayName: 'lead', kind: 'claude', kindLabel: 'Claude Code', model: 'opus', isDefault: false, isEntry: true, runtime: 'ready', lastError: null },
      { ref: 'helper', displayName: 'helper', kind: 'codex', kindLabel: 'Codex', model: 'gpt', isDefault: false, isEntry: false, runtime: 'failed', lastError: 'exit 1' },
    ]);
    expect(model.members.adapters).toEqual([
      { ref: 'lark', adapterId: 'lark-research', adapterName: 'Research 机器人', route: 'chat-a', online: true },
    ]);
    expect(model.members.entry).toEqual({ value: 'lead', options: ['lead', 'helper'] });
    expect(model.flow.connections.map((row) => row.label)).toEqual([
      'lead → lark · 推送给你 · chat-a',
      'lead → helper · 完成后交给',
    ]);
    expect(model.basics.responsibility).toBe('整理周报');
    expect(model.run).toEqual({ cwd: '~/work/research', cwdVisible: true, cwdEditable: false, sessionRef: null, observedCwd: null, observedCellRevision: null, startAfterCreate: null, runState: '运行中 · 本机' });
  });

  it('marks the registered harness as the default display name', () => {
    const uri = 'agent:team:node:a.research';
    const base = { ...cell(), members: [{ ref: uri, role: 'harness' }, ...cell().members] };
    const model = buildAgentEditViewModel(source({
      base,
      draft: draftFromCell(base),
      agentDirectory: [{
        actor: 'research', uri, agentId: 'a.research', displayName: 'Research', owner: 'team', host: 'node',
        provider: null, model: null, harness: null, preferredHarness: null, capabilities: [],
        runState: { runtime: 'offline' }, cwd: null, homeMtimeMs: null, createdAtMs: null,
        hasLastSessionId: null, lastActiveAtMs: null,
      }],
    }));
    expect(model.members.harness[0]).toMatchObject({ ref: uri, displayName: '默认 harness', isDefault: true });
    expect(model.editor).toBeNull();
  });

  it('drops the entry picker with one harness member and names the reply path in the empty flow hint', () => {
    const base = cell();
    const draft = removeMember(draftFromCell(base), 'helper');
    expect(buildAgentEditViewModel(source({ draft })).members.entry).toBeNull();
    const bare = removeMember(draft, 'lark');
    expect(buildAgentEditViewModel(source({ draft })).flow.emptyHint).toBe('推送走接入的默认路由');
    expect(buildAgentEditViewModel(source({ draft: bare })).flow.emptyHint).toBe('只在 mobe 里回复');
  });

  it('hides the responsibility field when the key is not supported', () => {
    expect(buildAgentEditViewModel(source({ responsibilitySupported: false })).basics.responsibility).toBeNull();
  });

  it('opens a harness editor with rule counts, the draft selection and the active binding', () => {
    const active = { harness: 'claude', model: 'opus' } as const;
    const model = buildAgentEditViewModel(source({
      editor: { kind: 'member', ref: 'lead' },
      agentDirectory: [directoryRow(false)],
      modelEditor: { active, selection: { harness: 'pi', model: 'group/work' }, saveBlocked: null },
    }));
    expect(model.editor).toMatchObject({
      kind: 'harness', ref: 'lead', displayName: 'lead · harness', harness: 'pi', model: 'group/work', allow: 2, deny: 1, activeModel: active,
    });
    expect(buildAgentEditViewModel(source({ editor: { kind: 'member', ref: 'helper' } })).editor).toMatchObject({ allow: 0, deny: 0, activeModel: null });
  });

  it('gives a saved member the command that opens its terminal, and Jev none', () => {
    const open = (ref: string, overrides: Partial<AgentEditSource> = {}) =>
      buildAgentEditViewModel(source({ editor: { kind: 'member', ref }, agentDirectory: [directoryRow(false)], ...overrides })).editor;
    const actor = directoryRow(false).actor;
    expect(open('lead')).toMatchObject({ attachCommand: `mobe agent tui attach ${actor} --member lead` });
    expect(open('lead', { modelEditor: { selection: { harness: 'jev', model: '' }, active: null, saveBlocked: null } }))
      .toMatchObject({ attachCommand: null });
    expect(open('lead', { mode: { kind: 'create' }, agentId: null, agentDirectory: null })).toMatchObject({ attachCommand: null });
    expect(open('lead', { modelEditor: { selection: { harness: 'agy' as 'jev', model: '' }, active: null, saveBlocked: null } }))
      .toMatchObject({ attachCommand: `mobe agent tui attach ${actor} --member lead` });
    expect(open('lead', { base: null })).toMatchObject({ attachCommand: null });
  });

  it.each([
    ['permission', '等你确认权限'], ['question', '等你回答问题'], ['auth', '等你登录'],
    [null, '在等你处理（原因没有报告）'], ['later-kind', '在等你处理（原因没有报告）'],
  ])('says what a blocked terminal of kind %s waits for', (statusKind, text) => {
    const live = snapshot([{ name: 'lead', phase: 'ready' }, { name: 'helper', phase: 'ready' }])!;
    const members = live.members.map((member) => member.name === 'lead'
      ? { ...member, terminal: { status: 'blocked' as const, statusKind: statusKind as 'auth' | null, statusSinceMs: null, waitingForTurnEnd: false } }
      : member);
    const model = buildAgentEditViewModel(source({ editor: { kind: 'member', ref: 'lead' }, snapshot: { ...live, members } }));
    expect(model.editor).toMatchObject({ waiting: text });
    expect(model.members.harness.map((row) => row.waiting)).toEqual([text, undefined]);
  });

  it.each([
    ['agy', 'question', '等你回答问题。如果是第一次启动，请打开终端，完成 agy 的首次设置和登录', '等你回答问题'],
    ['agy', 'auth', '等你登录。如果是第一次启动，请打开终端，完成 agy 的首次设置和登录', '等你登录'],
    ['agy', 'permission', '等你确认权限', '等你确认权限'],
    ['claude', 'question', '等你回答问题', '等你回答问题'],
  ])('names the first setup on the card of a waiting %s member of kind %s', (kind, statusKind, card, row) => {
    const live = snapshot([{ name: 'lead', phase: 'ready' }])!;
    const members = live.members.map((member) => ({
      ...member, kind, terminal: { status: 'blocked' as const, statusKind: statusKind as 'auth', statusSinceMs: null, waitingForTurnEnd: false },
    }));
    const model = buildAgentEditViewModel(source({ editor: { kind: 'member', ref: 'lead' }, snapshot: { ...live, members } }));
    expect(model.editor).toMatchObject({ waiting: card });
    expect(model.members.harness[0]?.waiting).toBe(row);
  });

  it.each([
    ['ready and waiting', 'ready', 'blocked', [], '等你确认权限'],
    ['only online through the directory', 'missing', 'blocked', ['lead'], '等你确认权限'],
    ['not running', 'missing', 'blocked', [], undefined],
    ['stopped', 'stopped', 'blocked', ['lead'], undefined],
    ['failed', 'failed', 'blocked', ['lead'], undefined],
    ['running again', 'in-turn', 'working', [], undefined],
    ['without a terminal field', 'ready', null, [], undefined],
  ])('shows a wait only for a running member: %s', (_case, phase, status, onlineMembers, text) => {
    const live = snapshot([{ name: 'lead', phase }])!;
    const terminal = status === null ? undefined
      : { status: status as 'blocked', statusKind: 'permission' as const, statusSinceMs: null, waitingForTurnEnd: false };
    const model = buildAgentEditViewModel(source({
      editor: { kind: 'member', ref: 'lead' }, onlineMembers, snapshot: { ...live, members: [{ ...live.members[0]!, terminal }] },
    }));
    expect((model.editor as { waiting?: string }).waiting).toBe(text);
    expect(model.members.harness[0]!.waiting).toBe(text);
  });

  it.each([
    ['trust', '等你在终端里确认是否信任这个文件夹'], ['starting', '正在启动'],
    ['silent', '还没到输入框，可能在等你确认，请打开终端看看'], [null, undefined],
  ])('says why a running terminal has no state yet: %s', (statusKind, text) => {
    const waiting = (phase: string, status: string | null = null) => {
      const live = snapshot([{ name: 'lead', phase }])!;
      const terminal = { status, statusKind, statusSinceMs: null, waitingForTurnEnd: false } as never;
      const model = buildAgentEditViewModel(source({
        editor: { kind: 'member', ref: 'lead' }, snapshot: { ...live, members: [{ ...live.members[0]!, terminal }] },
      }));
      expect((model.editor as { waiting?: string }).waiting).toBe(model.members.harness[0]!.waiting);
      return model.members.harness[0]!.waiting;
    };
    expect(['ready', 'missing', 'starting'].map((phase) => waiting(phase))).toEqual([text, text, text]);
    expect(['stopped', 'failed'].map((phase) => waiting(phase))).toEqual([undefined, undefined]);
    expect(waiting('ready', 'idle')).toBeUndefined();
    if (statusKind === 'trust') expect(waiting('ready', 'blocked')).toBe(text);
  });

  it.each([
    ['at work', 'claude', 'in-turn', 'working', null, true, '新设置在这一轮结束后生效，到时程序会重新启动'],
    ['at work after a question', 'agy', 'in-turn', 'working', 'question', true, '新设置在这一轮结束后生效，到时程序会重新启动'],
    ['at a question', 'claude', 'in-turn', 'blocked', 'permission', true, '等你确认权限'],
    ['at a question without a reason', 'claude', 'in-turn', 'blocked', null, true, '在等你处理（原因没有报告）'],
    ['before its input box', 'codex', 'ready', null, 'trust', true, '等你在终端里确认是否信任这个文件夹'],
    ['at work with nothing to apply', 'claude', 'in-turn', 'working', null, false, undefined],
    ['stopping', 'claude', 'stopping', 'working', null, true, undefined],
    ['stopped', 'claude', 'stopped', 'working', null, true, undefined],
    ['failed', 'claude', 'failed', 'working', null, true, undefined],
  ])('says that new settings wait for the end of the turn: %s', (_case, kind, phase, status, statusKind, waitingForTurnEnd, text) => {
    const live = snapshot([{ name: 'lead', phase }])!;
    const terminal = { status, statusKind, statusSinceMs: null, waitingForTurnEnd } as never;
    const model = buildAgentEditViewModel(source({
      editor: { kind: 'member', ref: 'lead' }, snapshot: { ...live, members: [{ ...live.members[0]!, kind, terminal }] },
    }));
    expect(model.members.harness[0]!.waiting).toBe(text);
    expect((model.editor as { waiting?: string }).waiting).toBe(text);
  });

  it('gives no deny count unless the Agent is known to be an ordinary one', () => {
    const editor = { kind: 'member', ref: 'lead' } as const;
    const deny = (agentDirectory: AgentEditSource['agentDirectory']) =>
      buildAgentEditViewModel(source({ editor, agentDirectory })).editor;
    expect(deny([directoryRow(false)])).toMatchObject({ allow: 2, deny: 1 });
    expect(deny([directoryRow(true)])).toMatchObject({ allow: 2, deny: null });
    expect(deny(null)).toMatchObject({ allow: 2, deny: null });
    expect(buildAgentEditViewModel(source({
      editor, mode: { kind: 'create' }, agentId: null, agentDirectory: null,
    })).editor).toMatchObject({ allow: 2, deny: 1 });
  });

  it('offers free adapters plus the member’s own and names who holds the rest', () => {
    const model = buildAgentEditViewModel(source({ editor: { kind: 'member', ref: 'lark' } }));
    expect(model.editor).toEqual({
      kind: 'adapter',
      ref: 'lark',
      adapterId: 'lark-research',
      route: 'chat-a',
      candidates: [
        { adapterId: 'lark-research', name: 'Research 机器人' },
        { adapterId: 'lark-free', name: '空闲机器人' },
      ],
      occupied: [{ adapterId: 'lark-ops', name: 'Ops 机器人', holder: '已绑定给 ops' }],
      routes: ['chat-a', 'chat-b'],
    });
  });

  it('marks an adapter held by another member of this draft', () => {
    const base = cell();
    const draft = draftFromCell(base);
    const withSecond = {
      ...draft,
      members: [...draft.members, { ref: 'lark-2', role: 'adapter', data: { adapter: 'lark-free' } }],
    };
    const model = buildAgentEditViewModel(source({ draft: withSecond, editor: { kind: 'member', ref: 'lark' } }));
    expect(model.editor).toMatchObject({
      candidates: [{ adapterId: 'lark-research', name: 'Research 机器人' }],
      occupied: [
        { adapterId: 'lark-ops', name: 'Ops 机器人', holder: '已绑定给 ops' },
        { adapterId: 'lark-free', name: '空闲机器人', holder: '本 Agent 的另一个成员' },
      ],
    });
  });

  it('limits connection targets by trigger', () => {
    const user = buildAgentEditViewModel(source({ editor: { kind: 'connection', index: 0 } }));
    expect(user.editor).toMatchObject({ kind: 'connection', on: 'user', from: 'lead', to: 'lark', fromOptions: ['lead', 'helper'], toOptions: ['lark'], routes: ['chat-a', 'chat-b'] });
    const done = buildAgentEditViewModel(source({ editor: { kind: 'connection', index: 1 } }));
    expect(done.editor).toMatchObject({ on: 'done', toOptions: ['helper'], routes: null });
    expect(buildAgentEditViewModel(source({ editor: { kind: 'connection', index: 9 } })).editor).toBeNull();
  });

  it('reviews an unchanged draft as no change and a changed one as r<n> → r<n+1>', () => {
    const same = buildAgentEditViewModel(source({ review: true }));
    expect(same.review).toEqual({ kind: 'no-change', revision: 4 });
    expect(same.dirty).toBe(false);
    const changed = buildAgentEditViewModel(source({ review: true, draft: setResponsibility(draftFromCell(cell()), '写日报') }));
    expect(changed.review).toMatchObject({ kind: 'diff', from: 4 });
    expect(changed.review?.kind === 'diff' ? changed.review.groups[0]?.lines : []).toEqual([{ label: '职责', value: '整理周报 → 写日报' }]);
    expect(changed.dirty).toBe(true);
    expect(buildAgentEditViewModel(source({ displayName: 'Research 2' })).dirty).toBe(true);
  });

  it('does not make an unchanged stopped directory dirty just by showing its launch mode', () => {
    const model = buildAgentEditViewModel(source({ cwd: '/work/old', baseCwd: '/work/old', cwdEditable: true, sessionRef: 'session-1', review: true }));
    expect(model.review).toEqual({ kind: 'no-change', revision: 4 });
    expect(model.dirty).toBe(false);
  });

  it('names the first create harness as the default harness', () => {
    const model = buildAgentEditViewModel(source({
      mode: { kind: 'create' },
      base: null,
      agentId: null,
      displayName: '',
      draft: { members: [{ ref: 'harness', role: 'harness', data: null }], entry: null, connections: null, responsibility: null },
    }));
    expect(model.members.harness[0]).toMatchObject({ displayName: '默认 harness', isDefault: true });
    expect(model.editor).toBeNull();
  });

  it('builds the create page with editable working directory and start switch only with a harness member', () => {
    const create = (overrides: Partial<AgentEditSource> = {}) => buildAgentEditViewModel(source({
      mode: { kind: 'create' },
      base: null,
      agentId: null,
      draft: emptyDraft(),
      displayName: '',
      baseDisplayName: null,
      baseLook: null,
      cwd: '',
      ...overrides,
    }));
    const empty = create();
    expect(empty.title).toBe('创建 Agent');
    expect(empty.revision).toBeNull();
    expect(empty.dirty).toBe(false);
    expect(empty.run).toEqual({ cwd: '', cwdVisible: true, cwdEditable: true, sessionRef: null, observedCwd: null, observedCellRevision: null, startAfterCreate: null, runState: null });
    const named = create({ displayName: 'Ops', draft: draftFromCell(cell()), review: true });
    expect(named.run.startAfterCreate).toBe(true);
    expect(named.review).toMatchObject({ kind: 'diff', from: null });
    expect(named.dirty).toBe(true);
  });
});
