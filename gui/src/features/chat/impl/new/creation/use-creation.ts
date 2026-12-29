import { useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../../app/capabilities';
import { unavailableText, type Notify } from '../../../../../components/notifications';
import type { GroupAdminController, GroupCreateMutationState } from '../../../../chat-channels';
import { orgDisplayName, type useOrgDomain } from '../../../../org';
import { clearGroupDraft } from '../group-draft';
import { validateGroupCreate, type GroupCandidateSeed } from '../new-view-model';
import {
  addToCreatedGroup, agentsAvailable, creationFor, originalCreation, rememberCreation, sameRoot,
  matchesRoster, sameSelection, selectionLabel, unfinished, type ConfirmedGroup,
} from './confirmed';

interface CreationInput {
  readonly capabilities: GuiCapabilities;
  readonly controller: GroupAdminController | null;
  readonly state: GroupCreateMutationState;
  readonly scope: string;
  readonly org: ReturnType<typeof useOrgDomain>;
  readonly orgId: string | null;
  readonly actor?: string;
  readonly candidates: readonly GroupCandidateSeed[];
  readonly notify: Notify;
  readonly finish: (id: string) => void;
}

const noSubscription = () => () => {};

export function useCreation(input: CreationInput) {
  const { controller, scope, candidates, state, org, orgId, actor, capabilities, notify } = input;
  const [dialog, setDialog] = useState<ConfirmedGroup | null>(null);
  const [verification, setVerification] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [unconfirmed, setUnconfirmed] = useState<string>();
  const records = controller && creationFor(controller);
  const readCreated = () => records?.read(scope);
  const created = useSyncExternalStore(records?.subscribe ?? noSubscription, readCreated, readCreated);
  const active = useRef<{ plan?: ConfirmedGroup; refreshing: boolean; invalid: boolean } | null>(null);
  const latest = useRef(candidates);
  useLayoutEffect(() => {
    const running = active.current;
    const refreshing = running?.refreshing && org.snapshot.status === 'loading';
    if (!refreshing) latest.current = candidates;
    if (running?.plan && !sameSelection(running.plan, candidates, refreshing)) running.invalid = true;
  }, [candidates, org.snapshot.status]);
  const summary = org.snapshot.orgs?.find(row => row.id === orgId);
  const retry = originalCreation(controller, state, scope);

  useLayoutEffect(() => {
    setUnconfirmed(undefined);
    setDialog(null);
    setVerification(undefined);
    setBusy(false);
    return () => { active.current = null; };
  }, [scope, controller, org.gateway]);

  function start(plan?: ConfirmedGroup) {
    const operation = { plan, refreshing: false, invalid: false };
    active.current = operation;
    setBusy(true);
    setDialog(null);
    setVerification(undefined);
    return {
      operation,
      live: () => active.current === operation,
      valid: () => active.current === operation && !operation.invalid,
      end() {
        if (active.current !== operation) return;
        active.current = null;
        setBusy(false);
      },
    };
  }

  async function verify() {
    if (active.current || !capabilities.messageRead) return;
    const run = start();
    try {
      const page = await capabilities.messageRead.conversations(undefined, ['group']);
      if (run.live()) setVerification(page.recordAvailable === false
        ? '暂时无法读取群列表。' : '已读取群列表，仍无法确认这次建群的结果。');
    } catch {
      if (run.live()) setVerification('暂时无法读取群列表。');
    } finally {
      run.end();
    }
  }

  async function submit(plan: ConfirmedGroup, replay: boolean) {
    if (!controller || !records || active.current || unconfirmed || records.read(scope)) return;
    const run = start(plan);
    const people = plan.selected.filter(row => row.kind === 'user');
    const current = () => {
      const snapshot = org.currentSnapshot();
      return run.valid() && (!people.length || (snapshot.status === 'ready' && matchesRoster(snapshot, orgId, actor, people)));
    };
    const refresh = async (beforeCreate = false) => {
      if (!orgId || !current()) return false;
      const prior = org.currentSnapshot();
      run.operation.refreshing = beforeCreate;
      try {
        const result = beforeCreate
          ? await org.gateway.refresh(orgId, { requireApplied: true })
          : await org.gateway.loadOrgDetail(orgId, { requireApplied: true });
        const next = org.currentSnapshot();
        if (beforeCreate && next.orgs?.find(row => row.id === orgId) === prior.orgs?.find(row => row.id === orgId)) return false;
        return result.kind === 'ok' && next.details[orgId] !== prior.details[orgId] && current();
      } catch {
        return false;
      } finally {
        run.operation.refreshing = false;
      }
    };
    const stop = () => {
      if (!run.live()) return;
      const text = '无法核对原组织或完整成员名单，请重新确认。';
      if (replay) setVerification(text);
      else notify({ tone: 'warning', text });
    };
    const unsubscribe = people.length ? org.subscribeSnapshot(() => {
      const snapshot = org.currentSnapshot();
      const loading = run.operation.refreshing && snapshot.status === 'loading';
      if ((!loading && snapshot.status !== 'ready') || !matchesRoster(snapshot, orgId, actor, people)) {
        run.operation.invalid = true;
      }
    }) : undefined;
    try {
      if (replay) {
        try {
          if (!await agentsAvailable(capabilities, plan)) return stop();
        } catch {
          return stop();
        }
      }
      if (people.length && !await refresh(true)) return stop();
      if (!current() || !sameSelection(plan, latest.current)) return stop();
      const previous = controller.getSnapshot().create;
      if (replay ? originalCreation(controller, previous, scope) !== plan
        : previous.status === 'unknown' || previous.status === 'pending') return;
      const receipt = replay ? controller.retryCreateGroup() : controller.createGroup(plan.title, plan.local);
      rememberCreation(controller, plan);
      const root = await receipt;
      if (!root) {
        if (!run.live()) return;
        if (controller.getSnapshot().create.status === 'rejected') notify({ tone: 'error', text: unavailableText('创建群聊') });
        return;
      }
      if (records.pending?.plan === plan) records.pending = undefined;
      if (people.length) {
        const owner = plan.owner;
        if (!owner || !sameRoot(root, root.conversationId, owner) || root.title !== plan.title
          || !root.members.some(row => row.memberId === owner && row.manager)) {
          if (run.live()) setUnconfirmed('无法确认创建的群聊，已停止添加。请先核对群列表。');
          return;
        }
        const id = root.conversationId;
        clearGroupDraft(capabilities.groupAdmin, capabilities.chatSession, orgId);
        records.remember(scope, {
          id, message: `群聊「${plan.title}」已创建。添加流程尚未完成，请在原群核对：${people.map(selectionLabel).join('、')}。`,
        });
        if (!run.live()) return;
        if (!current()) {
          records.remember(scope, { id, message: unfinished(people) });
          return;
        }
        const warning = await addToCreatedGroup(controller, plan, root.conversationId, owner, current, refresh);
        if (!run.live()) return;
        if (warning || !current()) {
          records.remember(scope, { id, message: warning ?? unfinished([]) });
          return;
        }
        records.remember(scope, undefined);
      }
      if (run.live()) input.finish(root.conversationId);
    } finally {
      unsubscribe?.();
      run.end();
    }
  }

  function create(name: string, ids: readonly string[]) {
    const valid = validateGroupCreate(name, ids);
    if (!valid.ok) {
      notify({ tone: 'warning', text: valid.error.toast });
      return;
    }
    const selected: GroupCandidateSeed[] = [];
    for (const id of valid.members) {
      const row = candidates.find(item => item.id === id && !item.blocked);
      if (!row) {
        notify({ tone: 'warning', text: '成员名单有变化，请重新选择。' });
        return;
      }
      selected.push(row);
    }
    const owner = orgId ? org.snapshot.details[orgId]?.people?.find(row => row.isMe)?.id : undefined;
    void submit({ scope, title: valid.title, selected, owner, orgName: summary && orgDisplayName(summary),
      local: selected.filter(row => row.kind === 'agent').map(row => row.id) }, false);
  }

  return {
    busy,
    create,
    partial: busy ? undefined : created?.message ?? unconfirmed,
    onOpenCreated: created && !busy ? () => {
      if (records?.read(scope) !== created) return;
      records.remember(scope, undefined);
      input.finish(created.id);
    } : undefined,
    verification: verification ?? (state.status === 'unknown' && !retry ? '无法核对原建群信息，不能直接重试。' : undefined),
    retryConfirmation: dialog && dialog === retry ? {
      title: dialog.title, organization: dialog.orgName, members: dialog.selected.map(selectionLabel),
    } : undefined,
    onVerifyCreate: capabilities.messageRead ? verify : undefined,
    onRetryCreate: retry ? () => setDialog(retry) : undefined,
    onConfirmRetry: dialog && dialog === retry ? () => { void submit(dialog, true); } : undefined,
    onCancelRetry: () => setDialog(null),
  };
}
