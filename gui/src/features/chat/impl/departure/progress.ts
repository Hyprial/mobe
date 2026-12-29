/**
 * #3057. One subscription per GUI connection. The daemon owns membership and pending work.
 * In memory only, retain an unanswered confirmation's admission across reconnects. On reload query the daemon.
 */
import { useSyncExternalStore } from 'react';
import type { GuiCapabilities } from '../../../../app/capabilities';
import { assertMethodAvailable, ClientError, DomainError, methodRefusal } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { ConversationsMembersLeaveResult } from '../../../../client/generated/types';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { currentGroupSender } from '../controller/shared-connected-chat';

export type Admission = ConversationsMembersLeaveResult['item'];
type Api = GeneratedClient['conversations']['members']['leave'];
type Action = 'confirm' | 'retry' | 'cancel' | 'check';
const METHOD = 'conversations.members.leave';

export interface Departure {
  item: Admission;
  uncertain: boolean;
  unreadable?: boolean;
  busy?: Action;
  error?: string;
}

interface Progress {
  rows: ReadonlyMap<string, Departure>;
  stale: boolean;
}

export function active(item: Admission) {
  return item.phase === 'member' || item.phase === 'rejoined';
}

export function processing(row: Departure) {
  return row.uncertain || ['waiting', 'verifying', 'retry', 'retrying'].includes(row.item.phase);
}

export function restricted(row?: Departure) {
  return !!row && (row.uncertain || row.unreadable || !active(row.item) || !row.item.available);
}

export function admissionKey(item: Admission) {
  return JSON.stringify([item.account, item.conversationId, item.joinId, item.version]);
}

function matches(actor: string, item: Admission) {
  return item.account?.startsWith('user:') && (!actor.startsWith('user:') || item.account === actor)
    && item.conversationId?.startsWith('g.') && typeof item.available === 'boolean' && typeof item.needsHelp === 'boolean'
    && (item.phase === 'unverified' || (item.joinId && item.version && item.organization
      && (active(item) || ['left', 'removed', 'superseded'].includes(item.phase)
      || (item.operationId && ['waiting', 'verifying', 'retry', 'retrying'].includes(item.phase)))));
}

const unanswered = new Set<string>();

function receipt(item: Admission, remember?: boolean) {
  const key = admissionKey(item);
  if (remember === true) unanswered.add(key);
  if (remember === false) unanswered.delete(key);
  return unanswered.has(key);
}

function reconcile(item: Admission, previous?: Departure): Departure {
  const same = previous && admissionKey(previous.item) === admissionKey(item);
  if (previous && (!same || !active(item))) receipt(previous.item, false);
  const uncertain = active(item) && ((same && previous.uncertain) || receipt(item));
  return { item, uncertain, error: same && previous.item.phase === item.phase ? previous.error : undefined };
}

class Departures {
  private readonly listeners = new Set<() => void>();
  private snapshot: Progress = { rows: new Map(), stale: false };
  private refreshTimer?: ReturnType<typeof setTimeout>;
  private unwatch?: () => void;
  private read?: AbortController;
  private again = false;
  private epoch = 0;
  private restoreUntil = 0;
  report!: ReturnType<typeof useNotifyUnavailable>;

  constructor(private readonly capabilities: GuiCapabilities, private readonly api: Api, private readonly actor: string) {}

  getSnapshot = () => this.snapshot;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    if (this.listeners.size === 1) {
      this.unwatch = this.capabilities.watchGroupList?.(this.refresh);
      window.addEventListener('focus', this.onVisible);
      document.addEventListener('visibilitychange', this.onVisible);
      this.refresh();
    }
    return () => {
      this.listeners.delete(listener);
      if (this.listeners.size) return;
      this.unwatch?.();
      window.removeEventListener('focus', this.onVisible);
      document.removeEventListener('visibilitychange', this.onVisible);
      clearTimeout(this.refreshTimer);
      this.read?.abort();
      this.read = undefined;
    };
  };

  private onVisible = () => {
    if (document.visibilityState !== 'hidden') this.refresh();
  };

  private publish(rows: Map<string, Departure>, stale = false) {
    if (stale) {
      for (const [id, row] of rows) {
        if (!row.busy && active(row.item)) rows.set(id, { ...row, unreadable: true });
      }
    }
    const drafts = this.capabilities.chatDrafts?.store;
    for (const id of this.snapshot.rows.keys()) {
      if (!rows.has(id)) drafts?.groupAccess(id, undefined, false);
    }
    for (const [id, next] of rows) {
      const old = this.snapshot.rows.get(id);
      if (old === next) continue;
      const admission = active(next.item) && !next.uncertain ? admissionKey(next.item) : undefined;
      drafts?.groupAccess(id, admission && JSON.stringify([next.item.organization, admission]), !restricted(next), next.item.account);
      if ((restricted(next) && !restricted(old)) || (old && old.item.joinId !== next.item.joinId)) {
        currentGroupSender(this.capabilities)?.clearTransient(id);
      }
    }
    this.snapshot = { rows, stale };
    this.listeners.forEach(listener => listener());
  }

  private update(row: Departure) {
    this.epoch++;
    this.publish(new Map(this.snapshot.rows).set(row.item.conversationId, row), this.snapshot.stale);
  }

  private async load(signal: AbortSignal) {
    const items = new Map<string, Admission>();
    let after: string | null = null;
    do {
      const params = { limit: 100, ...(after ? { after } : {}) };
      assertMethodAvailable(this.capabilities.methodAccess, METHOD + '.status', params);
      const page = await this.api.status(params, { signal });
      signal.throwIfAborted();
      for (const item of page.items) {
        if (!matches(this.actor, item) || items.has(item.conversationId)) throw new Error('Invalid membership');
        items.set(item.conversationId, item);
      }
      if (page.next !== null && (!page.next || page.next <= (after ?? ''))) throw new Error('Invalid cursor');
      after = page.next;
    } while (after);
    return items;
  }

  invalidateRead() {
    if (!this.read) return;
    this.read.abort();
    this.read = undefined;
    this.refresh();
  }

  refresh = () => {
    if (!this.listeners.size) return;
    if (this.read) {
      this.again = true;
      return;
    }
    clearTimeout(this.refreshTimer);
    const task = this.read = new AbortController();
    const epoch = this.epoch;
    this.again = false;
    void this.load(task.signal).then(items => {
      if (task.signal.aborted || this.epoch !== epoch) return;
      const rows = new Map<string, Departure>();
      for (const [id, item] of items) {
        const old = this.snapshot.rows.get(id);
        if (old && !old.busy && processing(old) && active(item) && !item.available && admissionKey(old.item) !== admissionKey(item)) {
          this.restoreUntil = Date.now() + 30_000;
        }
        const unchanged = old?.busy && old.item.phase === item.phase && admissionKey(old.item) === admissionKey(item);
        rows.set(id, unchanged ? old : reconcile(item, old));
      }
      for (const [id, old] of this.snapshot.rows) {
        if (!rows.has(id) && (old.busy || processing(old))) rows.set(id, old);
      }
      this.publish(rows);
    }).catch(() => {
      if (!task.signal.aborted && epoch === this.epoch) this.publish(new Map(this.snapshot.rows), true);
    }).finally(() => {
      if (task.signal.aborted) return;
      this.read = undefined;
      if (this.again || epoch !== this.epoch) return this.refresh();
      const rows = [...this.snapshot.rows.values()];
      const pending = rows.some(processing);
      const restoring = Date.now() < this.restoreUntil && rows.some(row => active(row.item) && !row.item.available);
      const unwatched = !this.unwatch && rows.some(row => active(row.item));
      if (this.listeners.size && (pending || restoring || this.snapshot.stale || unwatched)) {
        const recent = rows.some(row => processing(row) && !row.item.needsHelp);
        const delay = recent || restoring ? 2_000 : this.snapshot.stale ? 10_000 : pending ? 15_000 : 60_000;
        this.refreshTimer = setTimeout(this.onVisible, delay);
      }
    });
  };

  async act(action: Action, item: Admission) {
    const { conversationId, joinId, version, operationId } = item;
    const row = this.snapshot.rows.get(conversationId);
    if (!row || row.busy || !this.listeners.size || admissionKey(row.item) !== admissionKey(item)
      || row.item.phase !== item.phase) return;
    if (action === 'check') {
      if (!processing(row) || row.uncertain) return this.refresh();
    } else if (!joinId || !version
      || (action === 'confirm' && !active(item))
      || (action === 'retry' && (item.phase !== 'retry' || !operationId))
      || (action === 'cancel' && item.phase !== 'waiting' && !row.uncertain)) return;
    const wasUnknown = row.uncertain;
    const confirming = action === 'confirm';
    if (confirming) receipt(item, true);
    const working: Departure = { item, busy: action, uncertain: confirming || wasUnknown };
    this.update(working);
    try {
      if (action === 'check') {
        const params = { conversationId, recheck: true };
        assertMethodAvailable(this.capabilities.methodAccess, METHOD + '.status', params);
        await this.api.status(params);
        if (this.snapshot.rows.get(conversationId) === working) this.update({ item, uncertain: wasUnknown });
      } else {
        const params = { conversationId, joinId: joinId!, version: version!,
          ...(action === 'retry' ? { operationId: operationId! } : {}) };
        const cancel = action === 'cancel';
        assertMethodAvailable(this.capabilities.methodAccess, METHOD + (cancel ? '.cancel' : ''), params);
        const { item: next } = await (cancel ? this.api.cancel(params) : this.api(params));
        if (this.snapshot.rows.get(conversationId) !== working) return;
        if (!matches(this.actor, next) || next.account !== item.account || next.conversationId !== conversationId
          || next.joinId !== joinId || (cancel ? !active(next) || next.version === version
            : active(next) || next.version !== version)) throw new Error('Unconfirmed departure');
        if (cancel && !next.available) this.restoreUntil = Date.now() + 30_000;
        receipt(item, false);
        this.update({ item: next, uncertain: false });
      }
    } catch (error) {
      if (this.snapshot.rows.get(conversationId) !== working) return;
      const refusal = methodRefusal(error);
      const failed = refusal || (error instanceof ClientError && error.dispatch === 'not-dispatched')
        || (error instanceof DomainError
        && ['DAEMON_UNAVAILABLE', 'INVALID_ARGUMENT', 'CALLER_NOT_AUTHORIZED'].includes(error.code));
      const uncertain = wasUnknown || (confirming && !failed);
      if (!uncertain) receipt(item, false);
      const message = confirming ? uncertain ? undefined : '未能保存退出请求，请重试'
        : action === 'cancel' ? '未能确认取消，正在核对进度。' : '暂时无法确认退出结果，请重新核实。';
      this.update({ item, uncertain, error: message });
      if (refusal && this.listeners.size) this.report('退出群聊', refusal);
    } finally {
      this.refresh();
    }
  }
}

const stores = new WeakMap<GuiCapabilities, Departures>();

export function invalidateMembershipRead(capabilities: GuiCapabilities) {
  stores.get(capabilities)?.invalidateRead();
}

const subscribeNone = () => () => {};
const empty: Progress = { rows: new Map(), stale: false };
const noProgress = () => empty;

export function useDepartures(capabilities: GuiCapabilities) {
  const report = useNotifyUnavailable();
  const actor = capabilities.chatSession?.actor;
  const api = capabilities.client?.conversations?.members?.leave;
  let actions: Departures | undefined;
  if (typeof api === 'function' && typeof api.status === 'function' && typeof api.cancel === 'function'
    && actor && (actor.startsWith('u.') || actor.startsWith('user:'))
    && [METHOD, METHOD + '.status', METHOD + '.cancel'].every(name => capabilities.methodAccess?.(name).available)) {
    actions = stores.get(capabilities);
    if (!actions) stores.set(capabilities, actions = new Departures(capabilities, api, actor));
    actions.report = report;
  }
  const progress = useSyncExternalStore(actions?.subscribe ?? subscribeNone, actions?.getSnapshot ?? noProgress);
  return { actions, ...progress };
}

export function useRestrictedGroups(capabilities: GuiCapabilities): readonly string[] {
  const { rows } = useDepartures(capabilities);
  return [...rows].filter(([, row]) => restricted(row)).map(([id]) => id).sort();
}

export type PanelDeparture =
  | { readonly key: string; readonly refresh: () => void }
  | { readonly key: string; readonly item: Admission };

export function usePanelDeparture(capabilities: GuiCapabilities, id: string, self?: string): PanelDeparture | undefined {
  const { rows, actions, stale } = useDepartures(capabilities);
  const row = rows.get(id);
  if (!actions || !row || row.item.account !== self || restricted(row)) return;
  if (stale) return { key: 'refresh', refresh: actions.refresh };
  return { key: admissionKey(row.item), item: row.item };
}
