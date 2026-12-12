/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent fix, 2026-12-12):
 * - This port is the only GUI caller of `user.provider.*`. `agent.provider.*` and `agent.secret.*` are retired
 *   (t1rd ruling 2026-12-09, owner 2026-12-08) and are never called, wrapped or relied on here.
 * - The port exists only when the catalog admits `user.provider.list`; each write is present only when its own
 *   method is admitted (§4.7: an absent port draws no control). A subscription login needs `login` and
 *   `login.status` together, because a login the page cannot follow is worse than none.
 * - `importKey` maps `createOnly: true` to wire `new: true` (create-only preset creation; daemon rejects existing
 *   IDs with MODEL_CONFIGURATION_CONFLICT) and omits `new` otherwise (appends to an existing provider or creates
 *   from a preset if absent), matching contract/identity/provider-key-methods.md.
 * - Every failure becomes a ProviderRequestError carrying the action, so the copy table can tell the two causes
 *   of one code apart by what the user did. `method` is kept so `methodRefusal` names the refused method.
 * - Results are checked against the contract shape; a mismatch is RESULT_INVALID, dispatched for reads and
 *   unknown for writes (the write may have happened).
 * - The secret is passed straight to the client and never kept by the port.
 */
import { accessRefusal, ClientError, type MethodAccess } from '../../../client';
import type { GeneratedClient } from '../../../client/generated';

export interface ProviderCredential {
  readonly kind: 'account' | 'key';
  readonly id: string;
}

export interface ProviderEntry {
  readonly provider: string;
  readonly enabled: boolean;
  readonly accounts: readonly { readonly accountId: string; readonly enabled: boolean }[];
  readonly keys: readonly { readonly keyId: string; readonly enabled: boolean }[];
}

export type LoginState = 'installing' | 'waiting' | 'done' | 'failed' | 'canceled' | 'ready';

export interface LoginFlow {
  readonly operationId: string | null;
  readonly state: LoginState;
  readonly userCode: string | null;
  readonly verificationUrl: string | null;
}

export type ProviderAction = 'list' | 'import-key' | 'begin-login' | 'poll' | 'callback' | 'cancel' | 'remove';
export type ProviderDispatch = 'not-dispatched' | 'dispatched' | 'unknown';

export class ProviderRequestError extends Error {
  readonly code: string;
  readonly action: ProviderAction;
  readonly dispatch: ProviderDispatch;
  readonly method: string | undefined;

  constructor(code: string, action: ProviderAction, dispatch: ProviderDispatch, method?: string) {
    super(`${code}: ${action}`);
    this.name = 'ProviderRequestError';
    this.code = code;
    this.action = action;
    this.dispatch = dispatch;
    this.method = method;
    Object.setPrototypeOf(this, new.target.prototype);
  }
}

export interface ImportKeyInput {
  readonly provider: string;
  readonly secret: string;
  readonly createOnly?: boolean;
}

export interface ProviderAccountsApi {
  readonly list: (signal?: AbortSignal) => Promise<readonly ProviderEntry[]>;
  readonly importKey?: (input: ImportKeyInput) => Promise<void>;
  readonly beginLogin?: (provider: string) => Promise<LoginFlow>;
  readonly loginStatus?: (operationId: string) => Promise<LoginFlow>;
  readonly submitCallback?: (operationId: string, callbackUrl: string) => Promise<LoginFlow>;
  readonly cancelLogin?: (operationId: string) => Promise<void>;
  readonly removeCredential?: (provider: string, credential: ProviderCredential) => Promise<void>;
}

export interface ProviderAccountsInput {
  readonly client: Pick<GeneratedClient, 'user'>;
  readonly methodAccess?: MethodAccess;
}

const LOGIN_STATES: ReadonlySet<string> = new Set(['installing', 'waiting', 'done', 'failed', 'canceled', 'ready']);

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

const optionalString = (value: unknown): value is string | undefined => value === undefined || typeof value === 'string';

function invalid(action: ProviderAction, method: string, write: boolean): ProviderRequestError {
  return new ProviderRequestError('RESULT_INVALID', action, write ? 'unknown' : 'dispatched', method);
}

function toEntry(value: unknown): ProviderEntry | null {
  if (!isRecord(value) || typeof value.provider !== 'string' || typeof value.enabled !== 'boolean') return null;
  if (!Array.isArray(value.accounts) || !Array.isArray(value.keys)) return null;
  const accounts = value.accounts.map((item) =>
    isRecord(item) && typeof item.accountId === 'string' && typeof item.enabled === 'boolean'
      ? { accountId: item.accountId, enabled: item.enabled }
      : null);
  const keys = value.keys.map((item) =>
    isRecord(item) && typeof item.keyId === 'string' && typeof item.enabled === 'boolean'
      ? { keyId: item.keyId, enabled: item.enabled }
      : null);
  if (accounts.includes(null) || keys.includes(null)) return null;
  return {
    provider: value.provider,
    enabled: value.enabled,
    accounts: accounts as ProviderEntry['accounts'][number][],
    keys: keys as ProviderEntry['keys'][number][],
  };
}

function toFlow(value: unknown): LoginFlow | null {
  if (!isRecord(value) || typeof value.state !== 'string' || !LOGIN_STATES.has(value.state)) return null;
  if (!optionalString(value.operationId) || !optionalString(value.userCode) || !optionalString(value.verificationUrl)) return null;
  return {
    operationId: value.operationId || null,
    state: value.state as LoginState,
    userCode: value.userCode || null,
    verificationUrl: value.verificationUrl || null,
  };
}

async function call<T>(action: ProviderAction, method: string, run: () => Promise<T>): Promise<T> {
  try {
    return await run();
  } catch (error) {
    if (error instanceof ProviderRequestError) throw error;
    if (error instanceof ClientError) throw new ProviderRequestError(error.code, action, error.dispatch, method);
    const carrier = isRecord(error) ? error : {};
    const code = typeof carrier.code === 'string' ? carrier.code : 'CLIENT_ERROR';
    const dispatch = carrier.dispatch === 'not-dispatched' || carrier.dispatch === 'dispatched' ? carrier.dispatch : 'unknown';
    throw new ProviderRequestError(code, action, dispatch, method);
  }
}

/** The `user.provider.*` port for one connection, or undefined when the catalog does not admit the list read. */
export function createProviderAccountsApi(input: ProviderAccountsInput): ProviderAccountsApi | undefined {
  const provider = input.client.user?.provider;
  const can = (method: string, handler: unknown) =>
    typeof handler === 'function' && accessRefusal(input.methodAccess, method) === null;
  if (!provider || !can('user.provider.list', provider.list)) return undefined;
  const login = provider.login;
  const canLogin = can('user.provider.login', login);
  const canStatus = canLogin && can('user.provider.login.status', login?.status);

  const api: {
    -readonly [K in keyof ProviderAccountsApi]: ProviderAccountsApi[K];
  } = {
    list: (signal) => call('list', 'user.provider.list', async () => {
      const result: unknown = await provider.list({}, signal ? { signal } : undefined);
      if (!isRecord(result) || !Array.isArray(result.providers)) throw invalid('list', 'user.provider.list', false);
      const entries = result.providers.map(toEntry);
      if (entries.includes(null)) throw invalid('list', 'user.provider.list', false);
      return entries as ProviderEntry[];
    }),
  };

  if (canLogin) {
    api.importKey = ({ provider: name, secret, createOnly }) => call('import-key', 'user.provider.login', async () => {
      const result: unknown = await login({ provider: name, kind: 'api-key', secret, ...(createOnly ? { new: true } : {}) });
      if (!isRecord(result) || typeof result.state !== 'string') throw invalid('import-key', 'user.provider.login', true);
    });
  }
  if (canStatus) {
    api.beginLogin = (name) => call('begin-login', 'user.provider.login', async () => {
      const flow = toFlow(await login({ provider: name, kind: 'subscription' }));
      if (!flow) throw invalid('begin-login', 'user.provider.login', true);
      return flow;
    });
    api.loginStatus = (operationId) => call('poll', 'user.provider.login.status', async () => {
      const flow = toFlow(await login.status({ operationId }));
      if (!flow) throw invalid('poll', 'user.provider.login.status', false);
      return flow;
    });
  }
  if (can('user.provider.login.callback', login?.callback)) {
    api.submitCallback = (operationId, callbackUrl) => call('callback', 'user.provider.login.callback', async () => {
      const flow = toFlow(await login.callback({ operationId, callbackUrl }));
      if (!flow) throw invalid('callback', 'user.provider.login.callback', true);
      return flow;
    });
  }
  if (can('user.provider.login.cancel', login?.cancel)) {
    api.cancelLogin = (operationId) => call('cancel', 'user.provider.login.cancel', async () => {
      const result: unknown = await login.cancel({ operationId });
      if (!isRecord(result) || result.accepted !== true) throw invalid('cancel', 'user.provider.login.cancel', true);
    });
  }
  if (can('user.provider.logout', provider.logout)) {
    api.removeCredential = (name, credential) => call('remove', 'user.provider.logout', async () => {
      const target = credential.kind === 'account' ? { accountId: credential.id } : { keyId: credential.id };
      const result: unknown = await provider.logout({ provider: name, ...target });
      if (!isRecord(result) || result.state !== 'removed') throw invalid('remove', 'user.provider.logout', true);
    });
  }
  return api;
}
