import { TabDrafts } from '../../features/chat-channels';
import type { MobileBridgeError, MobileShellBridge, MobileShellState } from './mobile-shell';

const commands = [
  'shellState', 'importIntro', 'startPairing', 'pollPairing', 'connectHost', 'switchHost',
  'disconnectHost', 'invoke', 'streamOpen', 'streamRead', 'streamClose', 'suspend',
] as const;

// Absence keeps the old composition. A present but broken native input must never fall through.
// Shape checks grant no authority. The native host must authorize the calling window on every command.
export function readMacRemoteBridge(): MobileShellBridge | null | undefined {
  const input = Object.getOwnPropertyDescriptor(globalThis, '__MOBE_MAC_REMOTE__');
  if (!input) return undefined;
  try {
    const envelope = input.value;
    if (!envelope || !Object.isFrozen(envelope)) return null;
    const bridge = Object.getOwnPropertyDescriptor(envelope, 'bridge')?.value;
    if (!bridge || !Object.isFrozen(bridge)) return null;
    return commands.every(key => typeof Object.getOwnPropertyDescriptor(bridge, key)?.value === 'function')
      ? bridge : null;
  } catch {
    return null;
  }
}

export function lostBinding(error: MobileBridgeError): boolean {
  return error.revoked === true || error.code === 'CALLER_NOT_AUTHORIZED' || error.code === 'PAIRING_REQUIRED';
}

const nonempty = (value: unknown): value is string => typeof value === 'string' && !!value.trim();

function validMismatch(info: MobileBridgeError['versionMismatch']): boolean {
  return info === undefined || (!!info
    && Number.isSafeInteger(info.clientVersion) && info.clientVersion >= 0
    && Number.isSafeInteger(info.daemonVersion) && info.daemonVersion >= 0
    && (info.upgradeSide === 'mobile' || info.upgradeSide === 'daemon'));
}

function validSnapshotError(error: MobileBridgeError): boolean {
  return !!error && nonempty(error.code) && typeof error.message === 'string'
    && (error.dispatch === 'not-dispatched' || error.dispatch === 'dispatched' || error.dispatch === 'unknown')
    && (error.revoked === undefined || typeof error.revoked === 'boolean')
    && validMismatch(error.versionMismatch);
}

// Check the native DTO before normalization or rendering. In particular, missing verifiedWrites
// must never become an unrestricted connection, and malformed poll results must not trigger recovery.
export function validRemoteSnapshot(next: MobileShellState): boolean {
  if (!next || !Array.isArray(next.hosts) || next.hosts.length > 1) return false;
  for (const host of next.hosts) {
    if (!host || !nonempty(host.targetHost) || !/^h\.[a-z2-7]{26}$/.test(host.targetHost)
      || typeof host.label !== 'string' || typeof host.active !== 'boolean' || typeof host.paired !== 'boolean') return false;
  }
  if (next.status === 'unpaired') return next.lastError === undefined || validSnapshotError(next.lastError);
  if (next.status === 'disconnected') {
    return (next.targetHost === undefined || next.targetHost === next.hosts[0]?.targetHost)
      && validSnapshotError(next.error) && validMismatch(next.versionMismatch);
  }
  if (!nonempty(next.targetHost) || next.targetHost !== next.hosts[0]?.targetHost) return false;
  if (next.status === 'pairing_pending') {
    return nonempty(next.installationName) && nonempty(next.daemonVersion) && Number.isSafeInteger(next.expiresAtMs);
  }
  if (next.status !== 'connected') return false;
  const { descriptor: d, lastReconcile, skewNotice } = next;
  if (skewNotice !== undefined && !nonempty(skewNotice?.message)) return false;
  if (lastReconcile !== undefined && ![lastReconcile?.settledCount, lastReconcile?.stillUnknownCount,
    lastReconcile?.skippedUnsupportedCount].every(count => Number.isSafeInteger(count) && count >= 0)) return false;
  if (!next.hosts[0].active || !next.hosts[0].paired || !nonempty(next.bindingScope)
    || d?.interfaceVersion !== 1 || d.driver !== 'daemon' || d.phase !== 'ready'
    || !nonempty(d.generation) || !nonempty(d.ownerScope) || !nonempty(d.catalogDigest) || !nonempty(d.daemonVersion)
    || (d.ownerName !== undefined && typeof d.ownerName !== 'string')
    || (d.capabilities !== undefined && (!Array.isArray(d.capabilities) || !d.capabilities.every(nonempty)))
    || !Array.isArray(d.methods) || !Array.isArray(d.verifiedWrites)) return false;
  const methods = new Map<string, boolean>();
  for (const method of d.methods) {
    if (!method || !nonempty(method.name) || methods.has(method.name) || !nonempty(method.state)
      || typeof method.callable !== 'boolean' || typeof method.mutates !== 'boolean'
      || (method.mode !== undefined && (method.mode !== 'server-stream' || method.mutates
        || !d.capabilities?.includes('server-stream')))) return false;
    methods.set(method.name, method.mutates);
  }
  return new Set(d.verifiedWrites).size === d.verifiedWrites.length
    && d.verifiedWrites.every(name => methods.get(name) === true);
}

// One instance per mounted remote window. Only compare bindingScope in memory. It must be supplied
// with the connected snapshot by the Mac host, remain stable across short losses and rotate on pairing.
export class MacRemoteSession {
  private target?: string;
  private binding?: string;
  private owner?: string;
  private saved: string | null = null;
  private operation?: symbol;
  private stopped = false;
  private revoked = false;
  private lastBinding?: string;
  private pairing = false;
  current?: MobileShellState;
  drafts?: { owner: string; store: TabDrafts };
  viewKey?: string;

  begin(replace = false) {
    if (this.operation && !replace) return undefined;
    const token = Symbol();
    this.operation = token;
    return {
      current: () => token === this.operation,
      finish: () => { if (token === this.operation) this.operation = undefined; },
    };
  }

  private clear() {
    this.drafts?.store.retire(true);
    this.drafts = undefined;
    this.saved = null;
    this.owner = this.binding = this.viewKey = undefined;
  }

  leave() {
    this.operation = undefined;
    this.current = undefined;
    this.clear();
  }

  // Invalidate old callbacks immediately, even while the replacement snapshot is in flight.
  retire(error: MobileBridgeError) {
    this.current = undefined;
    if (lostBinding(error)) this.stop(true);
    else {
      this.drafts?.store.retire(false);
      this.drafts = undefined;
    }
  }

  stop(revoked: boolean) {
    this.stopped = true;
    this.revoked ||= revoked;
    this.clear();
  }

  canWake() {
    return !this.stopped && !!this.owner && !!this.current;
  }

  canReconnect(next: MobileShellState): next is Extract<MobileShellState, { status: 'disconnected' }> & { targetHost: string } {
    return this.canWake() && next.status === 'disconnected' && !!next.targetHost && next.targetHost === this.target
      && next.hosts.length === 1 && next.hosts[0].targetHost === this.target && next.hosts[0].paired
      && !next.versionMismatch && !next.error.versionMismatch && !lostBinding(next.error)
      && ['IPC_TIMEOUT', 'HOST_BRIDGE_TRANSPORT_ERROR', 'BACKEND_CONNECTION_RETIRED'].includes(next.error.code);
  }

  openPairing() {
    this.operation = undefined;
    this.stop(false);
  }

  startPairing(target: string) {
    if (this.target && this.target !== target) return false;
    this.clear();
    this.stopped = true;
    return true;
  }

  // Bind the first target only after native validation. Never adopt a second target in this window.
  accept(next: MobileShellState, expected?: string): 'reset' | 'resume' | 'invalid' {
    const host = next.hosts[0];
    const target = next.status === 'unpaired' ? undefined : next.targetHost;
    if ((target && target !== host?.targetHost) || (expected && expected !== host?.targetHost)
      || (host && this.target && host.targetHost !== this.target)) return 'invalid';
    this.target ??= host?.targetHost;
    if (next.status !== 'connected') {
      this.current = next;
      if (this.canReconnect(next)) {
        this.drafts?.store.retire(false);
        this.drafts = undefined;
        return 'resume';
      }
      const error = next.status === 'disconnected' ? next.error : next.status === 'unpaired' ? next.lastError : undefined;
      this.stop(!!error && lostBinding(error));
      if (next.status === 'pairing_pending') this.pairing = true;
      return 'reset';
    }
    const { bindingScope, descriptor } = next;
    if (!bindingScope || (this.revoked && !this.pairing)
      || (this.pairing && bindingScope === this.lastBinding)) return 'invalid';
    const resume = this.owner === descriptor.ownerScope && this.binding === bindingScope;
    if (resume) this.drafts?.store.retire(false);
    else this.clear();
    this.stopped = this.revoked = this.pairing = false;
    this.lastBinding = bindingScope;
    this.owner = descriptor.ownerScope;
    this.binding = bindingScope;
    this.current = next;
    // The GUI session namespace is local to this mount. Only the native generation goes on the wire.
    this.viewKey = crypto.randomUUID();
    const store = new TabDrafts({
      getItem: () => this.saved,
      setItem: (_, value) => { this.saved = value; },
      removeItem: () => { this.saved = null; },
    }, JSON.stringify([target, this.owner]), resume);
    this.drafts = { owner: this.owner, store };
    return resume ? 'resume' : 'reset';
  }
}
