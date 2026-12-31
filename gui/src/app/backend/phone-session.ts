import { TabDrafts } from '../../features/chat-channels';
import { isCanonicalUserUri, readableName, userAddress } from '../../lib/user-address';
import type { ChatRoute, GuiRoute } from '../../state/routes';
import { lostBinding } from './mac-remote-session';
import type { MobileShellState } from './mobile-shell';

type Connected = Extract<MobileShellState, { status: 'connected' }>;
type Offline = Extract<MobileShellState, { status: 'disconnected' }>;

export const phoneStatusUnavailable = {
  code: 'PHONE_STATUS_UNAVAILABLE', dispatch: 'not-dispatched',
  message: '状态查询暂不可用，请重新连接以核实配对。核实前不能发送消息。',
} as const;

function identity(state: Connected) {
  const { targetHost, bindingScope, descriptor } = state;
  if (!bindingScope?.trim() || !descriptor.ownerScope.trim()
    || !state.hosts.some(host => host.targetHost === targetHost && host.active && host.paired)) return;
  return JSON.stringify([targetHost, descriptor.ownerScope, bindingScope]);
}

function canHoldDrafts(state: Offline) {
  return !state.versionMismatch && !state.error.versionMismatch && !lostBinding(state.error)
    && ['IPC_TIMEOUT', 'HOST_BRIDGE_TRANSPORT_ERROR', 'BACKEND_CONNECTION_RETIRED', phoneStatusUnavailable.code]
      .includes(state.error.code);
}

export class PhoneSession {
  private scope?: string;
  private localOwner?: string;
  private target?: string;
  private saved: string | null = null;
  private attempt = 0;
  private pending?: symbol;
  current?: MobileShellState;
  refreshing?: Promise<MobileShellState>;
  ownerName?: string;
  drafts?: { owner: string; store: TabDrafts };
  route?: ChatRoute;

  begin() {
    if (this.pending) return;
    const token = this.pending = Symbol();
    return {
      current: () => token === this.pending,
      finish: () => { if (token === this.pending) this.pending = undefined; },
    };
  }

  leave() {
    this.pending = undefined;
    this.current = undefined;
    this.refreshing = undefined;
    this.clear();
  }

  private clear() {
    this.drafts?.store.retire(true);
    this.drafts = undefined;
    this.saved = null;
    this.target = this.scope = this.ownerName = this.localOwner = this.route = undefined;
    this.attempt = 0;
  }

  remember(source: MobileShellState, route: GuiRoute) {
    if (source !== this.current || !this.scope) return;
    this.route = route.page === 'chat' && route.conversationId && !route.draftId
      ? { page: 'chat', conversationId: route.conversationId, orgId: route.orgId } : undefined;
  }

  accept(next: MobileShellState) {
    this.current = next;
    if (next.status !== 'connected') {
      if (next.status === 'disconnected' && canHoldDrafts(next) && this.target === next.targetHost
        && next.hosts.some(host => host.targetHost === this.target && host.paired)) {
        this.drafts?.store.suspend();
      } else this.clear();
      return;
    }
    const scope = identity(next);
    const resume = !!scope && this.scope === scope;
    if (resume) this.drafts?.store.retire(false);
    else this.clear();
    const name = readableName(next.descriptor.ownerName);
    const owner = next.descriptor.ownerScope.replace(/^user:/, '');
    this.ownerName = name && name !== owner && `u.${name}` !== owner ? name : '我';
    this.attempt = 0;
    if (!scope) return;
    this.target = next.targetHost;
    this.scope = scope;
    const store = new TabDrafts({
      getItem: () => this.saved,
      setItem: (_, value) => { this.saved = value; },
      removeItem: () => { this.saved = null; },
    }, scope, resume, true, account => {
      if (this.current !== next) return false;
      if (isCanonicalUserUri(account) && account !== userAddress(next.descriptor.ownerScope)) return false;
      if (this.localOwner && account !== this.localOwner) return false;
      this.localOwner = account;
      return true;
    });
    this.drafts = { owner: next.descriptor.ownerScope, store };
  }

  matches(next: MobileShellState) {
    return next.status === 'connected' && !!this.scope && identity(next) === this.scope;
  }

  get needsVerification() {
    return this.current?.status === 'disconnected' && this.current.error.code === phoneStatusUnavailable.code;
  }

  get retry() {
    const next = this.current;
    if (!this.scope || next?.status !== 'disconnected' || !canHoldDrafts(next) || this.needsVerification || !next.targetHost
      || next.targetHost !== this.target || next.hosts.filter(host => host.paired).length !== 1) return;
    return { target: next.targetHost, delay: Math.min(30_000, 3000 * 2 ** this.attempt) };
  }

  backoff() {
    this.attempt = Math.min(4, this.attempt + 1);
  }
}
