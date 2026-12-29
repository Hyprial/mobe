import { useLayoutEffect, useMemo, useState } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import type { GuiRoute } from '../../../../state/routes';
import { createGroupIdempotencyKey } from '../../../chat-channels';

export interface GroupTabs {
  membership?: { groupId: string; self: string; local?: string };
  items?: readonly { conversationId: string; title: string }[];
  busy?: boolean;
  error?: string;
  onSelect?: (conversationId: string) => void;
  onCreate?: (title: string) => Promise<boolean>;
  onRefresh?: () => void;
}

type Directory = {
  membership?: GroupTabs['membership'];
  groupId: string;
  owner: boolean;
  items: NonNullable<GroupTabs['items']>;
};

function groupPort({ client, methodAccess }: GuiCapabilities, id: string | null) {
  const conversations = client?.conversations;
  const allowed = (method: string, params?: object) => methodAccess?.(method, params)?.available === true;
  if (!id?.startsWith('g.') || !conversations?.get || !conversations.group?.list
    || !allowed('conversations.get', { conversationId: id }) || !allowed('conversations.group.list')) return;

  const selected = { conversationId: id };
  const api = conversations;

  function readSelected(signal: AbortSignal) {
    if (!allowed('conversations.get', selected)) throw new Error('Group access denied');
    return api.get(selected, { signal });
  }

  async function read(signal: AbortSignal): Promise<Directory> {
    const detail = await readSelected(signal);
    const { groupId } = detail;
    signal.throwIfAborted();
    if (detail.conversationId !== id || !groupId || !allowed('conversations.group.list', { groupId })) {
      throw new Error('Group access denied');
    }
    const result = await api.group.list({ groupId }, { signal });
    const items = result.conversations;
    if (result.groupId !== groupId || items[0]?.conversationId !== groupId
      || !items.some(item => item.conversationId === selected.conversationId)
      || items.some(item => item.groupId !== groupId || !item.conversationId.startsWith('g.'))
      || new Set(items.map(item => item.conversationId)).size !== items.length) {
      throw new Error('Invalid group directory');
    }
    const owner = detail.createdBy === detail.self;
    const member = detail.members?.find(row => row.kind === 'user' && row.memberId === detail.self);
    const root = items[0];
    const selectedRow = items.find(item => item.conversationId === selected.conversationId);
    const membership = member && root.createdBy && detail.createdBy === selectedRow?.createdBy
      && root.createdBy === detail.createdBy && Number.isFinite(member.joinedAtMs) ? {
        groupId, self: detail.self,
        local: owner ? JSON.stringify(['local', groupId, root.createdAtMs, detail.self, member.joinedAtMs]) : undefined,
      } : undefined;
    return { groupId, items, owner, membership };
  }

  const create = allowed('conversations.group.create') && conversations.group.create
    ? function createInGroup(groupId: string, title: string, idempotencyKey: string, signal: AbortSignal) {
      const params = { groupId, title, idempotencyKey };
      if (!allowed('conversations.group.create', params)) throw new Error('Group access denied');
      return conversations.group.create(params, { signal });
    } : undefined;
  return { read, create };
}

export function useGroupTabs(
  capabilities: GuiCapabilities,
  conversationId: string | null,
  navigate: (route: GuiRoute) => void,
  refreshDirectory: () => Promise<void>,
): GroupTabs {
  const { client, methodAccess } = capabilities;
  const scope = useMemo(() => ({
    port: groupPort(capabilities, conversationId),
    pending: undefined as { title: string; key: string } | undefined,
    task: undefined as AbortController | undefined,
    active: false,
  }), [client, methodAccess, conversationId]);
  type State = { scope: typeof scope; directory?: Directory; busy: boolean; error?: string };
  const [state, setState] = useState<State>();
  const port = scope.port;
  const current = state?.scope === scope ? state : undefined;
  const directory = current?.directory;

  async function run(title?: string) {
    if (!port || !scope.active || scope.task) return false;
    const task = new AbortController();
    scope.task = task;
    setState({ scope, busy: true, directory });
    try {
      if (title === undefined) {
        const next = await port.read(task.signal);
        if (!task.signal.aborted) setState({ scope, busy: false, directory: next });
        return false;
      }
      if (!port.create || !directory?.owner) throw new Error('Group creation denied');
      if (scope.pending?.title !== title) scope.pending = { title, key: createGroupIdempotencyKey() };
      const created = await port.create(directory.groupId, title, scope.pending.key, task.signal);
      task.signal.throwIfAborted();
      if (created.groupId !== directory.groupId || created.title !== title
        || created.conversationId === directory.groupId) throw new Error('Unexpected conversation');
      const next = await port.read(task.signal);
      task.signal.throwIfAborted();
      if (next.groupId !== directory.groupId
        || !next.items.some(item => item.conversationId === created.conversationId && item.title === title)) {
        throw new Error('Unconfirmed conversation');
      }
      await refreshDirectory();
      task.signal.throwIfAborted();
      scope.pending = undefined;
      setState({ scope, busy: false, directory: next });
      navigate({ page: 'chat', conversationId: created.conversationId });
      return true;
    } catch {
      if (!task.signal.aborted) setState({
        scope, busy: false, directory: title === undefined ? undefined : directory,
        error: title === undefined ? '无法读取群内对话，请刷新。' : '未确认新对话，请刷新群内对话后核对。',
      });
      return false;
    } finally {
      if (scope.task === task) scope.task = undefined;
    }
  }

  useLayoutEffect(() => {
    scope.active = true;
    if (port) void run();
    return () => {
      scope.active = false;
      scope.task?.abort();
      scope.task = undefined;
    };
  }, [scope]);

  if (!port) return {};
  const busy = current?.busy ?? true;
  return {
    busy, error: current?.error, items: directory?.items,
    membership: !busy && !current?.error ? directory?.membership : undefined,
    onRefresh: () => void run(),
    onSelect: directory ? id => {
      if (scope.active && !scope.task && directory.items.some(row => row.conversationId === id)) {
        navigate({ page: 'chat', conversationId: id });
      }
    } : undefined,
    onCreate: port.create && directory?.owner ? title => {
      const name = title.trim();
      return name && [...name].length <= 200 ? run(name) : Promise.resolve(false);
    } : undefined,
  };
}
