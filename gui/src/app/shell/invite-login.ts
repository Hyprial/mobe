/*
 * Keep the invitation in this document across the first sign-in's App re-key.
 * Only an explicit click after the account is shown can take it for org.join.
 * Login replies may arrive from the retired App, so match the held intent and
 * ignore late failures only after the confirmation has actually rendered.
 */
import { useLayoutEffect, useRef, useSyncExternalStore } from 'react';
import type { Notify } from '../../components/notifications';
import type { AccountSnapshot, useAccountSettings } from '../../features/account';
import type { GuiPage } from '../../state/routes';

const TIMEOUT = 180_000;
const NOT_SUBMITTED = '未提交加入申请。';
const CHECK_LOGIN = '请先检查登录状态。' + NOT_SUBMITTED;
const LOGIN_ENDING: Record<NonNullable<AccountSnapshot['endedLogins']>[number]['ending'], string> = {
  'start-failed': '未能获取授权页，请检查网络或登录服务后重试。',
  failed: '登录未完成，请检查登录状态。',
  denied: '授权未获允许，请重新登录。',
  expired: '授权已过期，请重新登录。',
  cancelled: '授权已取消。',
  stopped: '授权后服务未就绪，请检查状态后重试。',
};

type Intent = { readonly link: string; readonly page: GuiPage; readonly deadline: number };
type Held = { readonly kind: 'login'; readonly intent: Intent; readonly owner?: string; readonly shown?: true; readonly operationId?: string };
type State = Held | { readonly kind: 'joining'; readonly owner: string; readonly view: object }
  | { readonly kind: 'notice'; readonly text: string } | null;

function timeoutNotice(held: Held): State {
  return { kind: 'notice', text: (held.shown ? '确认已超时，' : '登录等待已超时，') + NOT_SUBMITTED };
}

/** One invitation in this document, including during replacement of the bootstrap shell. */
export function createInviteLogin() {
  let state: State = null;
  let timer: number | undefined;
  const listeners = new Set<() => void>();
  function set(next: State) {
    if (next?.kind !== 'login') window.clearTimeout(timer);
    state = next;
    for (const listener of listeners) listener();
  }
  return {
    get: () => state,
    set,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    start(link: string, page: GuiPage) {
      const intent = { link, page, deadline: Date.now() + TIMEOUT };
      set({ kind: 'login', intent });
      timer = window.setTimeout(() => {
        if (state?.kind === 'login' && state.intent === intent) set(timeoutNotice(state));
      }, TIMEOUT);
      return intent;
    },
  };
}

export type InviteLogin = ReturnType<typeof createInviteLogin>;

export function useInviteLogin(store: InviteLogin, account: ReturnType<typeof useAccountSettings>, page: GuiPage, canJoin: boolean, notify: Notify) {
  const state = useSyncExternalStore(store.subscribe, store.get);
  const view = useRef(null);
  const { account: current, device, endedLogins } = account.snapshot;
  const expired = current.status === 'authenticated' && current.loginExpired === true;
  const owner = current.status === 'authenticated' && !expired ? current.owner?.trim() || undefined : undefined;
  const pending = state?.kind === 'login' ? state : null;
  const endedLogin = endedLogins?.find(row => row.operationId === pending?.operationId);
  const onPage = pending?.intent.page === page;
  const signedIn = !account.busy && account.statusLoaded && !!owner;
  const ready = signedIn && device.status === 'ready';
  const usable = onPage && ready && canJoin && pending?.owner === owner;
  const waitingForDevice = onPage && signedIn && !ready && pending?.owner === owner;

  useLayoutEffect(() => {
    if (store.get() !== state) return;
    if (state?.kind === 'notice') {
      store.set(null);
      notify({ tone: 'warning', text: state.text });
    } else if (state?.kind === 'joining' && (state.view !== view || state.owner !== owner)) {
      store.set(null);
    } else if (pending) {
      let reason: string | undefined;
      if (!onPage) reason = '已离开登录页面，';
      else if (account.statusLoaded) {
        if (expired) reason = LOGIN_ENDING.expired;
        else if (pending.owner !== undefined && owner !== undefined && owner !== pending.owner) reason = '账号已变化，';
        else if (pending.owner !== undefined && current.status === 'unauthenticated') reason = '已退出登录，';
        else if (!pending.shown && endedLogin) reason = LOGIN_ENDING[endedLogin.ending];
        else if (!pending.shown && !pending.operationId && !account.busy && current.status === 'failed'
          && current.loginEnding === 'start-failed') reason = LOGIN_ENDING[current.loginEnding];
        else if (pending.owner === undefined && owner !== undefined) store.set({ ...pending, owner });
      }
      if (reason) store.set({ kind: 'notice', text: reason + NOT_SUBMITTED });
    }
  }, [store, state, pending, onPage, owner, current, expired, endedLogin, account.statusLoaded, account.busy, notify]);

  const activeIntent = (intent: Intent) => {
    const active = store.get();
    return active?.kind === 'login' && active.intent === intent ? active : null;
  };

  return {
    authorizing: pending !== null && !usable && !waitingForDevice,
    unavailable: pending !== null && ready && !canJoin,
    waitingForDevice,
    confirming: pending !== null && !usable && !account.busy && account.hasLogin,
    owner: usable ? owner ?? null : state?.kind === 'joining' && state.view === view && state.owner === owner ? state.owner : null,
    asking: usable,
    mayStart: account.hasLogin && !account.busy && !account.snapshot.pendingLogin && !pending,
    start(link: string) {
      if (store.get()?.kind === 'login') return;
      const intent = store.start(link, page);
      void account.run('login', undefined, {
        onOperation(id) {
          const active = activeIntent(intent);
          if (!active) return;
          if (id !== null) store.set({ ...active, operationId: id });
          else if (!active.shown) store.set({ kind: 'notice', text: CHECK_LOGIN });
        },
        onResult(result) {
          const active = activeIntent(intent);
          if (!active || active.shown || result.status !== 'failed') return;
          store.set({ kind: 'notice', text: LOGIN_ENDING[result.loginEnding ?? 'failed'] + NOT_SUBMITTED });
        },
      });
    },
    markShown() {
      const active = usable && pending && activeIntent(pending.intent);
      if (active && !active.shown) store.set({ ...active, shown: true });
    },
    take() {
      const active = usable && pending && activeIntent(pending.intent);
      if (!active || !active.shown || !owner) return undefined;
      if (Date.now() >= active.intent.deadline) {
        store.set(timeoutNotice(active));
        return undefined;
      }
      store.set({ kind: 'joining', owner, view });
      return active.intent.link;
    },
    close() { store.set(null); },
    async cancel(replace = false) {
      store.set(null);
      const cancelled = await account.cancel();
      const text = cancelled ? (replace ? '已清除原邀请，' : '已取消登录，') : '登录可能已提交或结果未确认，';
      notify({ tone: 'warning', text: text + NOT_SUBMITTED });
    },
  };
}
