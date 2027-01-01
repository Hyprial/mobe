import {
  TransportError,
  type HttpTransport,
  type MethodAccess,
  type MethodAvailability,
  type RequestOptions,
} from '../../client';
import { createGeneratedClient, methodMetadata } from '../../client/generated';
import { watchSubscription } from '../../client/subscription';
import { isCanonicalUserUri } from '../../lib/user-address';
import type { BackendDescriptor, BackendMethod, ManagedBackendConnection } from './types';

/**
 * Common composition only: bind one already-authorized transport generation.
 * Browser bootstrap constructs it after the same-origin session handshake.
 * Passing metadata here neither authenticates nor starts a host. Features
 * receive only a Pick<GeneratedClient, ...> from the returned client.
 * Availability starts with the served catalog. Browser sessions also pin the
 * mutating methods admitted by the verified host; legacy fixtures may omit
 * that list. A present list fails closed for every unlisted write.
 * Streams link the caller's signal to the connection lifetime by hand, not with
 * AbortSignal.any: Android System WebViews before Chrome 116 lack it, and the
 * throw ended every mobile subscription as refused before it opened (#1373).
 * Once the session watcher supervises the stream, every end (refused included)
 * waits for its status check: a current session reopens with the subscription
 * backoff, any other answer stops the stream (#1542). A refusal or terminal
 * catalog frame that arrives before supervision is checked when it starts.
 * Supervision is looked up by the connection's own watchHistory, so the
 * connection object keeps its fail-closed shape (mobile GUI boundary guard).
 * The browser bootstrap calls askForChangeFrames before the first stream opens,
 * so a page load opens one stream, which already asks for agents frames when
 * the catalog allows agent.list (#1544) and for groups frames when it allows
 * conversations.list (#1892). A connection made elsewhere, such as the phone's,
 * starts asking for each when its first consumer appears. The app hands out the
 * group list watch only where conversations.create is served, so a phone never
 * asks an older computer, which sends it no groups frames (#2429).
 * The request then holds for the rest of the connection. A daemon that predates
 * a parameter answers 400. Until a stream with it has opened, each reopen after a
 * 400 leaves out one more unproved parameter, the newest first, under the
 * same status check and backoff as any other, so a daemon that knows agents and
 * not groups keeps its agents frames. Once a stream opens, a parameter it left
 * out is never sent again, chat history streams as before and that list hears
 * nothing: the agent directory polls, the group list is read as it was before
 * the frame. If the form without any gets a 400 too, the parameters were not the
 * reason and the next reopen asks for all of them again. So does a stream for another
 * conversation, because a 400 may have been about the one before. A session or membership
 * refusal says nothing about the parameters, so it leaves none out: a page that
 * waits on a group it is not in yet must still hear about groups once it is added.
 * A reset stands for an agents hint still waiting. The daemon keeps a waiting groups
 * hint across a resync, which speaks of the open conversation only and comes with
 * every message of a group another account hosts, so a resync rereads no group list;
 * any other reset does, because a stream that opened or lost frames proves nothing.
 */
type StreamCheck = () => Promise<boolean>;
/** The hint frames a stream may be asked for, oldest first. */
const CHANGE_HINTS = ['agents', 'groups'] as const;
type ChangeHint = typeof CHANGE_HINTS[number];
const HINT_READS: Readonly<Record<ChangeHint, string>> = { agents: 'agent.list', groups: 'conversations.list' };
/** changed: a reset or the list's own frame, so reread now; lost: no frame can arrive until the next changed. */
export type AgentChangeWatch = (notify: (kind: 'changed' | 'lost') => void) => () => void;
interface StreamControls {
  readonly onCatalog: (recover: () => void) => () => void;
  readonly supervise: (check: StreamCheck) => () => void;
  readonly watchAgents: AgentChangeWatch;
  readonly watchGroups: (notify: () => void) => () => void;
  readonly ask: (hints: readonly ChangeHint[]) => void;
  readonly reopen: () => void;
}
const streamControls = new WeakMap<object, StreamControls>();

/** The connection's agents notices; undefined means no stream, so the directory polls. */
export function agentChanges(connection: Pick<ManagedBackendConnection, 'watchHistory'>): AgentChangeWatch | undefined {
  return connection.watchHistory && streamControls.get(connection.watchHistory)?.watchAgents;
}

/** The connection's group list notices; undefined means no stream. */
export function groupListChanges({ watchHistory }: Pick<ManagedBackendConnection, 'watchHistory'>) {
  return watchHistory && streamControls.get(watchHistory)?.watchGroups;
}

/** Call in the turn that created the connection: the first stream opens in the next microtask. */
export function askForChangeFrames<T extends Pick<ManagedBackendConnection, 'watchHistory' | 'methodAccess'>>(connection: T): T {
  if (connection.watchHistory) {
    streamControls.get(connection.watchHistory)?.ask(
      CHANGE_HINTS.filter(hint => connection.methodAccess(HINT_READS[hint]).available),
    );
  }
  return connection;
}

/** Install the session check on a live stream; undefined means no stream to supervise. */
export function superviseStream(
  connection: Pick<ManagedBackendConnection, 'watchHistory'>,
  check: StreamCheck,
): (() => void) | undefined {
  const watch = connection.watchHistory;
  return watch ? streamControls.get(watch)?.supervise(check) : undefined;
}

export function onCatalogChange({ watchHistory }: ManagedBackendConnection, recover: () => void) {
  return watchHistory && streamControls.get(watchHistory)?.onCatalog(recover);
}

export function reopenSessionStream({ watchHistory }: ManagedBackendConnection): void {
  if (watchHistory) streamControls.get(watchHistory)?.reopen();
}

export function createBackendConnection(
  transport: Pick<HttpTransport, 'invoke'> & Partial<Pick<HttpTransport, 'stream'>> & {
    observeCatalog?: (epoch: string, phase: string) => boolean;
  },
  descriptor: BackendDescriptor,
  lifecycle: Pick<ManagedBackendConnection, 'beginTransition'> = {},
): ManagedBackendConnection {
  if (descriptor.interfaceVersion !== 1
    || !['daemon', 'contract-mock'].includes(descriptor.driver)
    || !['bootstrap', 'restoring', 'ready'].includes(descriptor.phase)
    || typeof descriptor.generation !== 'string' || !descriptor.generation.trim()
    || (descriptor.principalActor !== undefined && (typeof descriptor.principalActor !== 'string' || !descriptor.principalActor.trim()))
    || (descriptor.principalNode !== undefined && (typeof descriptor.principalNode !== 'string' || !descriptor.principalNode.trim()))
    || typeof descriptor.catalogDigest !== 'string' || !descriptor.catalogDigest.trim()) {
    throw new TypeError('invalid backend injection descriptor');
  }
  let methods: readonly BackendMethod[] | null = null;
  if (descriptor.methods !== undefined) {
    const seen = new Set<string>();
    for (const method of descriptor.methods) {
      if (!method || typeof method.name !== 'string' || !method.name.trim()
        || typeof method.callable !== 'boolean'
        || typeof method.state !== 'string' || !method.state.trim()
        || typeof method.mutates !== 'boolean') {
        throw new TypeError('invalid backend catalog method metadata');
      }
      if (seen.has(method.name)) throw new TypeError('duplicate backend catalog method');
      seen.add(method.name);
    }
    methods = Object.freeze(descriptor.methods.map((method) => Object.freeze({
      name: method.name,
      callable: method.callable,
      state: method.state,
      mutates: method.mutates,
      ...(method.mode === 'server-stream' ? { mode: method.mode } : {}),
    })));
  }
  let verifiedWrites: ReadonlySet<string> | null = null;
  if (descriptor.verifiedWrites !== undefined) {
    const seen = new Set<string>();
    for (const method of descriptor.verifiedWrites) {
      if (typeof method !== 'string' || !method.trim() || seen.has(method)) {
        throw new TypeError('invalid verified write metadata');
      }
      if (methods !== null && !methods.some((entry) => entry.name === method && entry.mutates)) {
        throw new TypeError('verified write is not a mutating catalog method');
      }
      seen.add(method);
    }
    verifiedWrites = Object.freeze(new Set(seen));
  }
  const methodStatus = (method: string): MethodAvailability => {
    if (methods === null) return Object.freeze({ available: true });
    const declared = methods.find((entry) => entry.name === method);
    if (declared === undefined) {
      return Object.freeze({
        available: false,
        code: 'METHOD_NOT_FOUND',
        reason: `当前后端目录没有声明 ${method}（METHOD_NOT_FOUND）。`,
      });
    }
    if (!declared.callable) {
      if (declared.state === 'incompatible') {
        return Object.freeze({
          available: false,
          code: 'METHOD_INCOMPATIBLE',
          reason: `方法 ${method} 因版本不相容已停用。`,
        });
      }
      if (declared.state === 'available' && declared.mutates && verifiedWrites !== null && !verifiedWrites.has(method)) {
        return Object.freeze({
          available: false,
          code: 'WRITE_METHOD_UNVERIFIED',
          reason: `当前已验证会话未准入写方法 ${method}（WRITE_METHOD_UNVERIFIED）。`,
        });
      }
      return Object.freeze({
        available: false,
        code: 'METHOD_NOT_CALLABLE',
        reason: `当前后端目录声明 ${method} 不可调用（${declared.state}）。`,
      });
    }
    return Object.freeze({ available: true });
  };
  const methodAccess: MethodAccess = (method) => {
    const catalogStatus = methodStatus(method);
    if (!catalogStatus.available || verifiedWrites === null) return catalogStatus;
    const mutates = methods?.find((entry) => entry.name === method)?.mutates === true;
    if (mutates && !verifiedWrites.has(method)) {
      return Object.freeze({
        available: false,
        code: 'WRITE_METHOD_UNVERIFIED',
        reason: `当前已验证会话未准入写方法 ${method}（WRITE_METHOD_UNVERIFIED）。`,
      });
    }
    return catalogStatus;
  };
  // Copy only public fields. Never retain arbitrary host/session credentials.
  const snapshot: BackendDescriptor = Object.freeze({
    interfaceVersion: 1,
    driver: descriptor.driver,
    phase: descriptor.phase,
    generation: descriptor.generation,
    catalogDigest: descriptor.catalogDigest,
    ...(descriptor.principalActor === undefined ? {} : { principalActor: descriptor.principalActor }),
    ...(descriptor.principalNode === undefined ? {} : { principalNode: descriptor.principalNode }),
    ...(methods === null ? {} : { methods }),
    ...(verifiedWrites === null ? {} : { verifiedWrites: Object.freeze([...verifiedWrites]) }),
  });
  let retired = false;
  const lifetime = new AbortController();
  const streamable = methods?.some(entry => entry.mode === 'server-stream' && entry.callable && !entry.mutates
    && 'stream' in (methodMetadata[entry.name as keyof typeof methodMetadata] ?? {}));
  const client = createGeneratedClient({
    async stream(method, params, signal, receive) {
      if (retired || !transport.stream || !streamable || !methodAccess(method, params).available) return 'refused';
      const combined = linkSignals(signal, lifetime.signal);
      try {
        return await transport.stream(method, params, combined.signal, bytes => {
          if (!combined.signal.aborted) receive(bytes);
        }, snapshot.catalogDigest);
      } finally {
        combined.release();
      }
    },
    async invoke<TResult>(method: string, params: object = {}, options: RequestOptions = {}): Promise<TResult> {
      if (retired) {
        throw new TransportError('configuration', 'BACKEND_CONNECTION_RETIRED',
          'backend connection was retired; obtain the current connection', {
            method, requestId: null, status: null, dispatch: 'not-dispatched',
            catalogDigest: snapshot.catalogDigest, attempts: 0, startedAt: Date.now(), durationMs: 0,
          });
      }
      const availability = methodAccess(method, params);
      if (!availability.available) {
        throw new TransportError('configuration', availability.code ?? 'METHOD_NOT_AVAILABLE',
          availability.reason ?? `${method} is unavailable in the pinned catalog`, {
            method, requestId: null, status: null, dispatch: 'not-dispatched',
            catalogDigest: snapshot.catalogDigest, attempts: 0, startedAt: Date.now(), durationMs: 0,
          });
      }
      // Do not catch/reclassify errors or replay requests. In-flight results keep
      // their original dispatch/receipt semantics after this generation retires.
      return transport.invoke<TResult>(method, params, { ...options, catalogDigest: snapshot.catalogDigest });
    },
  });
  const history = createHistoryWatcher(
    client.daemon.subscribe, Boolean(streamable && transport.stream),
    (epoch, phase) => transport.observeCatalog?.(epoch, phase), lifecycle.beginTransition,
  );
  return Object.freeze({
    descriptor: snapshot,
    watchHistory: streamable ? history.watchHistory : undefined,
    client,
    methods,
    methodStatus,
    methodAccess,
    ...(lifecycle.beginTransition ? { beginTransition: lifecycle.beginTransition } : {}),
    retire() {
      retired = true;
      history.retire();
      lifetime.abort();
    },
  });
}

function linkSignals(first: AbortSignal, second: AbortSignal): { signal: AbortSignal; release(): void } {
  const linked = new AbortController();
  const abort = () => linked.abort();
  if (first.aborted || second.aborted) {
    abort();
    return { signal: linked.signal, release() {} };
  }
  first.addEventListener('abort', abort, { once: true });
  second.addEventListener('abort', abort, { once: true });
  return {
    signal: linked.signal,
    release() {
      first.removeEventListener('abort', abort);
      second.removeEventListener('abort', abort);
    },
  };
}

function createHistoryWatcher(
  subscribe: ManagedBackendConnection['client']['daemon']['subscribe'],
  enabled: boolean,
  observeCatalog: (epoch: string, phase: string) => boolean | undefined,
  beginTransition: ManagedBackendConnection['beginTransition'],
) {
  let retired = false;
  type Watch = NonNullable<ManagedBackendConnection['watchHistory']>;
  let selection: { documentId?: string; directPeer?: string; notify: Parameters<Watch>[1] } | undefined;
  let close: (() => void) | undefined;
  let revision = 0;
  let check: StreamCheck | undefined;
  let recoverCatalog: (() => void) | undefined;
  let pendingCatalog = false;
  let orphaned = false;
  const agentListeners = new Set<Parameters<AgentChangeWatch>[0]>();
  const groupListeners = new Set<() => void>();
  const parameters: Record<ChangeHint, 'unasked' | 'asked' | 'supported' | 'unsupported'> = { agents: 'unasked', groups: 'unasked' };
  let omitted = 0;
  let agentsLive = false;
  let groupsLive = false;
  const visible = () => typeof document !== 'undefined' && document.visibilityState !== 'hidden';
  function recheck() {
    const supervise = check;
    if (!supervise) {
      orphaned = true;
      return;
    }
    void supervise().then(live => { if (live && !retired) update(); });
  }
  function agentsNotice(kind: 'changed' | 'lost') {
    if (kind === 'lost' && !agentsLive) return;
    agentsLive = kind === 'changed';
    for (const notify of [...agentListeners]) notify(kind);
  }
  function groupsNotice() {
    groupsLive = true;
    for (const notify of [...groupListeners]) notify();
  }
  function lost() {
    agentsNotice('lost');
    groupsLive = false;
  }
  const unproved = () => CHANGE_HINTS.filter(hint => parameters[hint] === 'asked');
  function update() {
    orphaned = false;
    lost();
    close?.();
    close = undefined;
    const current = ++revision;
    const scope = selection;
    if (retired || !visible()) return;
    queueMicrotask(() => {
      if (current !== revision || retired || !visible()) return;
      if (!enabled) {
        scope?.notify('interrupted');
        return;
      }
      let sent: readonly ChangeHint[] = [];
      const stop = watchSubscription({
        conversationId: scope?.documentId,
        async open(signal, receive) {
          const params = scope?.directPeer ? { directPeer: scope.directPeer }
            : scope?.documentId ? { conversationId: scope.documentId } : {};
          const trial = unproved();
          const tried = trial.slice(0, Math.max(0, trial.length - omitted));
          sent = CHANGE_HINTS.filter(hint => parameters[hint] === 'supported' || tried.includes(hint));
          const hints = Object.fromEntries(sent.map(hint => [hint, true]));
          const outcome = await subscribe({ ...params, ...hints }, signal, bytes => {
            for (const hint of unproved()) if (trial.includes(hint) && !sent.includes(hint)) parameters[hint] = 'unsupported';
            receive(bytes);
          });
          const end = outcome === 'invalid' ? 'refused' : outcome;
          if (outcome === 'invalid' && !signal.aborted) omitted = tried.length ? omitted + 1 : 0;
          if (current === revision) lost();
          const supervise = check;
          if (signal.aborted) return end;
          if (!supervise) {
            if (end === 'refused') orphaned = true;
            return end;
          }
          return await supervise() ? 'disconnected' : 'refused';
        },
        notice(event) {
          if (current !== revision || retired) return;
          const changed = observeCatalog(event.epoch, event.phase);
          if (changed || event.type === 'catalog') {
            if (!changed) beginTransition?.('reconnect');
            if (current === revision) {
              revision++;
              close?.();
              lost();
            }
            if (event.type === 'catalog' && recoverCatalog) recoverCatalog();
            else {
              pendingCatalog = event.type === 'catalog' && !check && !retired;
              recheck();
            }
            return;
          }
          if (event.type !== 'agents' && event.type !== 'groups') scope?.notify(event.type);
          if (event.type === 'history') return;
          for (const hint of sent) {
            parameters[hint] = 'supported';
            if (event.type !== 'reset' && event.type !== hint) continue;
            if (hint === 'agents') agentsNotice('changed');
            else if (event.type !== 'reset' || event.reason !== 'resync') groupsNotice();
          }
        },
        interrupted() {
          if (current === revision && !retired) scope?.notify('interrupted');
        },
      });
      if (current !== revision || retired) stop();
      else close = stop;
    });
  }
  const watchHistory: Watch = (documentOrPeer, notify) => {
    if (retired) return () => {};
    const scope = isCanonicalUserUri(documentOrPeer)
      ? { directPeer: documentOrPeer, notify } : { documentId: documentOrPeer, notify };
    selection = scope;
    omitted = 0;
    update();
    return () => {
      if (selection !== scope) return;
      selection = undefined;
      omitted = 0;
      update();
    };
  };
  const returned = () => {
    update();
    if (visible()) void check?.();
  };
  const onCatalog = (recover: () => void) => {
    recoverCatalog = recover;
    if (pendingCatalog && !retired) {
      pendingCatalog = orphaned = false;
      recover();
    }
    return () => { if (recoverCatalog === recover) recoverCatalog = undefined; };
  };
  const supervise = (next: StreamCheck) => {
    check = next;
    if (pendingCatalog) {
      queueMicrotask(() => {
        if (retired || !pendingCatalog || check !== next) return;
        pendingCatalog = orphaned = false;
        recheck();
      });
    } else if (orphaned) {
      orphaned = false;
      recheck();
    }
    return () => { if (check === next) check = undefined; };
  };
  const ask = (hints: readonly ChangeHint[]) => {
    const fresh = hints.filter(hint => parameters[hint] === 'unasked');
    if (!fresh.length) return;
    for (const hint of fresh) parameters[hint] = 'asked';
    omitted = 0;
    update();
  };
  const watchAgents: AgentChangeWatch = notify => {
    agentListeners.add(notify);
    if (parameters.agents === 'unasked') ask(['agents']);
    else if (agentsLive) notify('changed');
    return () => { agentListeners.delete(notify); };
  };
  const watchGroups = (notify: () => void) => {
    groupListeners.add(notify);
    if (parameters.groups === 'unasked') ask(['groups']);
    else if (groupsLive) notify();
    return () => { groupListeners.delete(notify); };
  };
  const supervised = typeof document !== 'undefined' && enabled;
  if (supervised) {
    streamControls.set(watchHistory, { onCatalog, supervise, watchAgents, watchGroups, ask, reopen: update });
    document.addEventListener('visibilitychange', returned);
    update();
  }
  return {
    watchHistory,
    retire() {
      retired = true;
      revision++;
      selection = undefined;
      check = undefined;
      recoverCatalog = undefined;
      agentListeners.clear();
      groupListeners.clear();
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', returned);
      close?.();
    },
  };
}
