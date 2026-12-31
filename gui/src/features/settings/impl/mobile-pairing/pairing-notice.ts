import { useEffect, useSyncExternalStore } from 'react';
import type { MobilePairingApi, MobilePairingApiInput, MobilePairingSession, MobilePairingStatus } from '../api/mobile-pairing-api';

interface PairingNotice {
  readonly id: string;
  readonly unseen: boolean;
}

type Scope = string | null | undefined;

class PairingNotices {
  private readonly listeners = new Set<() => void>();
  private request: string | undefined;
  private notice: PairingNotice | null = null;
  private sequence = 0;
  private owner: Scope;
  private api?: MobilePairingApi;
  private session = 0;
  private revision = 0;
  private polling?: ReturnType<typeof setTimeout>;
  private expiry?: ReturnType<typeof setTimeout>;
  private read?: AbortController;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  get = (owner: Scope) => this.owner === owner ? this.notice : null;

  private publish(notice: PairingNotice | null) {
    if (this.notice === notice) return;
    this.notice = notice;
    for (const listener of this.listeners) listener();
  }

  seen = (id: string) => {
    if (this.notice?.id === id && this.notice.unseen) this.publish({ ...this.notice, unseen: false });
  };

  defer = (request: string | undefined) => {
    if (request === this.request && this.notice) this.seen(this.notice.id);
  };

  private reset() {
    ++this.revision;
    clearTimeout(this.polling);
    clearTimeout(this.expiry);
    this.read?.abort();
    this.read = undefined;
    this.request = undefined;
    this.publish(null);
  }

  private track(id: string | undefined, expiresAt: number, claimed: boolean) {
    if (!this.api || typeof id !== 'string' || !/^[0-9a-f]{32}$/.test(id)
      || !Number.isSafeInteger(expiresAt) || expiresAt <= Date.now()) {
      this.reset();
      return;
    }
    if (this.request !== id) {
      this.reset();
      this.request = id;
      this.expiry = setTimeout(() => this.reset(), expiresAt - Date.now());
    }
    this.schedule();
    if (!claimed) this.publish(null);
    else if (!this.notice) this.publish({ id: `local-pair-${++this.sequence}`, unseen: true });
  }

  async observe(read: Promise<MobilePairingStatus>) {
    const revision = ++this.revision;
    const status = await read;
    if (this.api && this.revision === revision) {
      const pending = status.pending;
      if (pending?.status === 'PENDING_CONFIRM' && status.targetHost && pending.targetHost === status.targetHost) {
        this.track(pending.pairingId, pending.expiresAtMs, Boolean(pending.clientPublic));
      } else this.reset();
    }
    return status;
  }

  async created(write: Promise<MobilePairingSession>) {
    const session = this.session;
    const previous = this.request;
    const result = await write;
    if (this.api && session === this.session && this.request === previous) {
      this.track(result.pairingId, result.expiresAtMs, false);
    }
    return result;
  }

  async decided<T>(id: string | undefined, write: Promise<T>) {
    const session = this.session;
    const result = await write;
    if (this.api && session === this.session && (!this.request || this.request === id)) this.reset();
    return result;
  }

  private schedule() {
    clearTimeout(this.polling);
    if (this.request && document.visibilityState !== 'hidden') this.polling = setTimeout(this.refresh, 2000);
  }

  refresh = () => {
    if (!this.api || this.read || document.visibilityState === 'hidden') return;
    const read = new AbortController();
    this.read = read;
    void this.api.status(read.signal).catch(() => {
      if (this.read === read) this.schedule();
    }).finally(() => {
      if (this.read === read) this.read = undefined;
    });
  };

  watch(api: MobilePairingApi, owner: Scope) {
    this.api = api;
    this.owner = owner;
    const session = ++this.session;
    document.addEventListener('visibilitychange', this.refresh);
    window.addEventListener('focus', this.refresh);
    this.refresh();
    return () => {
      if (this.session !== session) return;
      ++this.session;
      document.removeEventListener('visibilitychange', this.refresh);
      window.removeEventListener('focus', this.refresh);
      this.api = undefined;
      this.read?.abort();
      this.read = undefined;
      this.reset();
    };
  }
}

const clients = new WeakMap<MobilePairingApiInput['client'], PairingNotices>();

export function noticesFor(client: MobilePairingApiInput['client']) {
  let store = clients.get(client);
  if (!store) {
    store = new PairingNotices();
    clients.set(client, store);
  }
  return store;
}

const inactive = () => () => {};

export function usePairingNotice(api: MobilePairingApi | undefined, owner: Scope, mode: 'badge' | 'popover' | 'page') {
  const store = api?.notices;
  const get = () => store?.get(owner) ?? null;
  const notice = useSyncExternalStore(store?.subscribe ?? inactive, get, get);
  useEffect(() => {
    if (!api || !store) return;
    if (mode === 'badge') return store.watch(api, owner);
    store.refresh();
  }, [api, store, mode, owner]);
  useEffect(() => {
    if (mode === 'popover' && notice) store?.seen(notice.id);
  }, [mode, notice, store]);
  return notice;
}
