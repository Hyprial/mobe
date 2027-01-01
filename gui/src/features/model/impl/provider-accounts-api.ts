/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent fix, 2026-12-12; P4 catalog & switch, 2026-12-12):
 * - This port is the only GUI caller of `user.provider.*`. `agent.provider.*` and `agent.secret.*` are retired
 *   (t1rd ruling 2026-12-09, owner 2026-12-08) and are never called, wrapped or relied on here.
 * - The port exists only when the catalog admits `user.provider.list`; each read/write is present only when its
 *   own method is admitted (§4.7: an absent port draws no control). A subscription login needs `login` and
 *   `login.status` together, because a login the page cannot follow is worse than none.
 * - `catalog` validates closed choice and capability objects per `contract/identity/provider-key-methods.md`.
 * - `setEnabled` validates scope (`provider` or `key`, never `account`) and fields before dispatch, sends only
 *   the exact closed wire payload, and verifies the returned target echo matches; a mismatched echo fails as
 *   `RESULT_INVALID` with `dispatch: 'unknown'`.
 * - `importKey` maps `createOnly: true` to wire `new: true` (create-only preset creation; daemon rejects existing
 *   IDs with MODEL_CONFIGURATION_CONFLICT) and omits `new` otherwise (appends to an existing provider or creates
 *   from a preset if absent), matching contract/identity/provider-key-methods.md.
 * - Every failure becomes a ProviderRequestError carrying the action, so the copy table can tell the two causes
 *   of one code apart by what the user did. `method` is kept so `methodRefusal` names the refused method.
 * - Results are checked against the contract shape; a mismatch is RESULT_INVALID, dispatched for reads and
 *   unknown for writes (the write may have happened).
 * - The secret is passed straight to the client and never kept by the port.
 */
import { accessRefusal, ClientError, DomainError, type MethodAccess } from '../../../client';
import type { GeneratedClient } from '../../../client/generated';
import type {
  UserProviderCatalogResult,
  UserProviderSetEnabledParams,
  UserProviderUpdateParams,
} from '../../../client/generated/types';

export interface ProviderCredential {
  readonly kind: 'account' | 'key';
  readonly id: string;
}

export interface ProviderEntry {
  readonly provider: string;
  readonly icon?: string;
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

export type ProviderAction =
  | 'list'
  | 'catalog'
  | 'import-key'
  | 'begin-login'
  | 'poll'
  | 'callback'
  | 'cancel'
  | 'remove'
  | 'update'
  | 'set-enabled';
export type ProviderDispatch = 'not-dispatched' | 'dispatched' | 'unknown';

const SERVICE_REASONS = [
  'service-missing', 'service-unavailable', 'service-manager-unavailable', 'gateway-offline', 'gateway-identity',
  'authorization-rejected', 'management-unavailable', 'gateway-timeout', 'gateway-response',
] as const;

export class ProviderRequestError extends Error {
  readonly code: string;
  readonly action: ProviderAction;
  readonly dispatch: ProviderDispatch;
  readonly method: string | undefined;
  readonly reason?: (typeof SERVICE_REASONS)[number];

  constructor(code: string, action: ProviderAction, dispatch: ProviderDispatch, method?: string, reason?: unknown) {
    super(`${code}: ${action}`);
    this.name = 'ProviderRequestError';
    this.code = code;
    this.action = action;
    this.dispatch = dispatch;
    this.method = method;
    if (code === 'SERVICE_UNAVAILABLE') this.reason = SERVICE_REASONS.find(item => item === reason);
    Object.setPrototypeOf(this, new.target.prototype);
  }
}

class ReadParameterRefusal extends ProviderRequestError {}

export function refusedReadParameter(error: unknown, method: string): boolean {
  if (error instanceof ReadParameterRefusal) return error.method === method;
  return error instanceof DomainError && error.code === 'INVALID_ARGUMENT' && error.dispatch === 'not-dispatched'
    && error.responseMethod === method && error.diagnostics.method === method && error.diagnostics.status === 400;
}

export interface ImportKeyInput {
  readonly provider: string;
  readonly secret: string;
  readonly createOnly?: boolean;
}

export interface AccountChange {
  readonly impactAfter?: 'unknown';
  readonly unavailable?: readonly { agentId: string; member: string; model: string; main: boolean }[];
}

export interface ProviderAccountsApi {
  readonly impact?: GeneratedClient['user']['provider']['impact'];
  readonly models?: GeneratedClient['user']['provider']['models'];
  readonly tools?: Pick<GeneratedClient['user']['provider']['tools'], 'inspect'>
    & Partial<Omit<GeneratedClient['user']['provider']['tools'], 'inspect'>>;
  readonly list: (signal?: AbortSignal, permission?: 'allow-start') => Promise<readonly ProviderEntry[]>;
  readonly catalog?: (signal?: AbortSignal) => Promise<UserProviderCatalogResult>;
  readonly importKey?: (input: ImportKeyInput) => Promise<void>;
  readonly beginLogin?: (provider: string) => Promise<LoginFlow>;
  readonly loginStatus?: (operationId: string) => Promise<LoginFlow>;
  readonly submitCallback?: (operationId: string, callbackUrl: string) => Promise<LoginFlow>;
  readonly cancelLogin?: (operationId: string) => Promise<void>;
  readonly removeCredential?: (provider: string, credential: ProviderCredential, impactVersion?: string) => Promise<void | AccountChange>;
  readonly setEnabled?: (target: UserProviderSetEnabledParams) => Promise<void | AccountChange>;
  readonly update?: (target: UserProviderUpdateParams) => Promise<void>;
}

export interface ProviderAccountsInput {
  readonly client: Pick<GeneratedClient, 'user'>;
  readonly methodAccess?: MethodAccess;
}

const LOGIN_STATES: ReadonlySet<string> = new Set(['installing', 'waiting', 'done', 'failed', 'canceled', 'ready']);
const PROVIDER_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

const optionalString = (value: unknown): value is string | undefined => value === undefined || typeof value === 'string';

const boundedString = (value: unknown): value is string =>
  typeof value === 'string' && value.length >= 1 && value.length <= 512;

function hasExactKeys(record: Readonly<Record<string, unknown>>, expected: readonly string[]): boolean {
  const keys = Object.keys(record);
  return keys.length === expected.length && expected.every((key) => Object.hasOwn(record, key));
}

function invalid(action: ProviderAction, method: string, write: boolean): ProviderRequestError {
  return new ProviderRequestError('RESULT_INVALID', action, write ? 'unknown' : 'dispatched', method);
}

function toChoice(value: unknown): UserProviderCatalogResult['choices'][number] | null {
  if (!isRecord(value) || !hasExactKeys(value, ['provider', 'label', 'kind'])) return null;
  if (typeof value.provider !== 'string' || !PROVIDER_NAME.test(value.provider)) return null;
  if (!boundedString(value.label)) return null;
  if (value.kind !== 'api-key' && value.kind !== 'subscription') return null;
  return { provider: value.provider, label: value.label, kind: value.kind };
}

function toKeyCapability(value: unknown): UserProviderCatalogResult['capabilities'][number]['keys'][number] | null {
  if (!isRecord(value) || !hasExactKeys(value, ['keyId', 'canRemove', 'canSetEnabled'])) return null;
  if (!boundedString(value.keyId) || typeof value.canRemove !== 'boolean' || typeof value.canSetEnabled !== 'boolean') {
    return null;
  }
  return { keyId: value.keyId, canRemove: value.canRemove, canSetEnabled: value.canSetEnabled };
}

function toAccountCapability(
  value: unknown,
): UserProviderCatalogResult['capabilities'][number]['accounts'][number] | null {
  if (!isRecord(value) || !hasExactKeys(value, ['accountId', 'canRemove', 'canSetEnabled'])) return null;
  if (!boundedString(value.accountId) || typeof value.canRemove !== 'boolean' || typeof value.canSetEnabled !== 'boolean') {
    return null;
  }
  return { accountId: value.accountId, canRemove: value.canRemove, canSetEnabled: value.canSetEnabled };
}

function toCapability(value: unknown): UserProviderCatalogResult['capabilities'][number] | null {
  if (!isRecord(value) || !hasExactKeys(value, ['provider', 'canImportKey', 'canAddAccount', 'canSetEnabled', 'keys', 'accounts'])) {
    return null;
  }
  if (
    typeof value.provider !== 'string'
    || !PROVIDER_NAME.test(value.provider)
    || typeof value.canImportKey !== 'boolean'
    || typeof value.canAddAccount !== 'boolean'
    || typeof value.canSetEnabled !== 'boolean'
    || !Array.isArray(value.keys)
    || !Array.isArray(value.accounts)
  ) {
    return null;
  }
  const keys = value.keys.map(toKeyCapability);
  const accounts = value.accounts.map(toAccountCapability);
  if (keys.includes(null) || accounts.includes(null)) return null;
  return {
    provider: value.provider,
    canImportKey: value.canImportKey,
    canAddAccount: value.canAddAccount,
    canSetEnabled: value.canSetEnabled,
    keys: keys as UserProviderCatalogResult['capabilities'][number]['keys'],
    accounts: accounts as UserProviderCatalogResult['capabilities'][number]['accounts'],
  };
}

type Directory = NonNullable<UserProviderCatalogResult['directory']>;

function validDirectory(value: unknown): value is Directory {
  if (!isRecord(value) || Object.keys(value).some((k) => !['providers', 'presets', 'groups'].includes(k))) return false;
  const strings = (items: unknown) => Array.isArray(items) && items.every(boundedString);
  const named = (row: unknown): row is Record<string, unknown> =>
    isRecord(row) && boundedString(row.name) && boundedString(row.provider) && PROVIDER_NAME.test(row.provider);
  const model = (row: unknown): row is Record<string, unknown> =>
    isRecord(row) && boundedString(row.name) && boundedString(row.id)
    && [row.context, row.output].every((n) => n === undefined || (typeof n === 'number' && Number.isSafeInteger(n) && n > 0));
  if (value.groups !== undefined && (!Array.isArray(value.groups) || !value.groups.every(model))) return false;
  if (!Array.isArray(value.presets) || !value.presets.every((row) =>
    named(row) && optionalString(row.icon) && optionalString(row.category)
    && (row.added === undefined || typeof row.added === 'boolean'))) return false;
  return Array.isArray(value.providers) && value.providers.every((row) =>
    named(row) && typeof row.subscription === 'boolean' && optionalString(row.host)
    && (row.revision === undefined || typeof row.revision === 'string' && /^[0-9a-f]{64}$/.test(row.revision))
    && (row.selected === undefined || strings(row.selected))
    && (row.canEditModels === undefined || typeof row.canEditModels === 'boolean')
    && (row.mode === undefined || ['all', 'selected', 'usage', 'best', 'free'].some((mode) => row.mode === mode))
    && [row.ready, row.keyOptional, row.hasKey, row.listOff, row.unlisted].every((b) => b === undefined || typeof b === 'boolean')
    && (row.fallback === undefined || strings(row.fallback)) && (row.protocols === undefined || strings(row.protocols))
    && (row.models === undefined || (Array.isArray(row.models) && row.models.every((entry) =>
      model(entry) && typeof entry.on === 'boolean' && (entry.efforts === undefined || strings(entry.efforts))
      && optionalString(entry.defaultName)
      && (entry.selectedEfforts === undefined || strings(entry.selectedEfforts))
      && [entry.images, entry.noAPI, entry.imageOverride, entry.unknownEfforts]
        .every((b) => b === undefined || typeof b === 'boolean')))));
}

function toCatalog(value: unknown): UserProviderCatalogResult | null {
  if (!isRecord(value)) return null;
  const directory = value.directory;
  if (directory !== undefined && !validDirectory(directory)) return null;
  if (!hasExactKeys(value, directory ? ['choices', 'capabilities', 'directory'] : ['choices', 'capabilities'])) return null;
  if (!Array.isArray(value.choices) || !Array.isArray(value.capabilities)) return null;
  const choices = value.choices.map(toChoice);
  const capabilities = value.capabilities.map(toCapability);
  if (choices.includes(null) || capabilities.includes(null)) return null;
  return {
    choices: choices as UserProviderCatalogResult['choices'],
    capabilities: capabilities as UserProviderCatalogResult['capabilities'],
    ...(directory ? { directory } : {}),
  };
}

function toSetEnabledPayload(target: UserProviderSetEnabledParams): UserProviderSetEnabledParams {
  if (!isRecord(target)) {
    throw new ProviderRequestError('INVALID_ARGUMENT', 'set-enabled', 'not-dispatched', 'user.provider.setEnabled');
  }
  if (target.scope !== 'provider' && target.scope !== 'key') {
    throw new ProviderRequestError('UNSUPPORTED_CAPABILITY', 'set-enabled', 'not-dispatched', 'user.provider.setEnabled');
  }
  if (typeof target.provider !== 'string' || !PROVIDER_NAME.test(target.provider) || typeof target.enabled !== 'boolean') {
    throw new ProviderRequestError('INVALID_ARGUMENT', 'set-enabled', 'not-dispatched', 'user.provider.setEnabled');
  }
  if (target.scope === 'provider') {
    const validKeys = Object.entries(target).every(
      ([key, val]) => key === 'provider' || key === 'scope' || key === 'enabled' || val === undefined,
    );
    if (!validKeys || target.keyId !== undefined) {
      throw new ProviderRequestError('INVALID_ARGUMENT', 'set-enabled', 'not-dispatched', 'user.provider.setEnabled');
    }
    return { provider: target.provider, scope: 'provider', enabled: target.enabled };
  }
  const validKeys = Object.entries(target).every(
    ([key, val]) => key === 'provider' || key === 'scope' || key === 'enabled' || key === 'keyId' || val === undefined,
  );
  if (!validKeys || !boundedString(target.keyId)) {
    throw new ProviderRequestError('INVALID_ARGUMENT', 'set-enabled', 'not-dispatched', 'user.provider.setEnabled');
  }
  return { provider: target.provider, scope: 'key', keyId: target.keyId, enabled: target.enabled };
}

function versionField(impactVersion?: string) {
  if (impactVersion === undefined) return {};
  if (!/^[0-9a-f]{64}$/.test(impactVersion)) {
    throw new ProviderRequestError('INVALID_ARGUMENT', 'set-enabled', 'not-dispatched');
  }
  return { impactVersion };
}

function afterChange(result: AccountChange): AccountChange {
  if (result.impactAfter === undefined && Array.isArray(result.unavailable)
    && result.unavailable.every(row => isRecord(row) && boundedString(row.agentId)
      && boundedString(row.member) && boundedString(row.model) && typeof row.main === 'boolean')) {
    return { unavailable: result.unavailable };
  }
  return { impactAfter: 'unknown' };
}

function matchesSetEnabledResult(expected: UserProviderSetEnabledParams, actual: unknown): boolean {
  if (!isRecord(actual)) return false;
  if (expected.scope === 'provider') {
    return hasExactKeys(actual, ['provider', 'scope', 'enabled'])
      && actual.provider === expected.provider
      && actual.scope === 'provider'
      && actual.enabled === expected.enabled;
  }
  return hasExactKeys(actual, ['provider', 'scope', 'keyId', 'enabled'])
    && actual.provider === expected.provider
    && actual.scope === 'key'
    && actual.keyId === expected.keyId
    && actual.enabled === expected.enabled;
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
    ...(typeof value.icon === 'string' && /^[a-z0-9][a-z0-9-]{0,63}$/.test(value.icon) ? { icon: value.icon } : {}),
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
    if (error instanceof ClientError) {
      if ((action === 'list' || action === 'catalog') && refusedReadParameter(error, method)) {
        throw new ReadParameterRefusal(error.code, action, error.dispatch, method);
      }
      const reason = error instanceof DomainError && isRecord(error.data) ? error.data.reason : undefined;
      throw new ProviderRequestError(error.code, action, error.dispatch, method, reason);
    }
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
    list: (signal, permission) => call('list', 'user.provider.list', async () => {
      const result: unknown = await provider.list(permission === 'allow-start' ? {} : { connectOnly: true },
        signal ? { signal } : undefined);
      if (!isRecord(result) || !Array.isArray(result.providers)) throw invalid('list', 'user.provider.list', false);
      const entries = result.providers.map(toEntry);
      if (entries.includes(null)) throw invalid('list', 'user.provider.list', false);
      return entries as ProviderEntry[];
    }),
  };

  if (can('user.provider.models', provider.models)) api.models = provider.models;
  const tools = provider.tools;
  if (can('user.provider.tools.inspect', tools?.inspect)) {
    const canInstall = can('user.provider.tools.install', tools.install)
      && can('user.provider.tools.operation', tools.operation) && can('user.provider.tools.cancel', tools.cancel);
    api.tools = canInstall ? tools : { inspect: tools.inspect };
  }
  if (can('user.provider.catalog', provider.catalog)) {
    const readCatalog = provider.catalog;
    api.catalog = (signal) => call('catalog', 'user.provider.catalog', async () => {
      const parsed = toCatalog(await readCatalog({ includeDirectory: true, connectOnly: true }, signal ? { signal } : undefined));
      if (!parsed) throw invalid('catalog', 'user.provider.catalog', false);
      return parsed;
    });
  }
  if (canLogin) {
    api.importKey = ({ provider: name, secret, createOnly }) => call('import-key', 'user.provider.login', async () => {
      const result: unknown = await login({ provider: name, kind: 'api-key', secret, ...(createOnly ? { new: true } : {}) });
      if (!isRecord(result) || result.state !== 'ready' || result.provider !== name) {
        throw invalid('import-key', 'user.provider.login', true);
      }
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
  if (can('user.provider.impact', provider.impact)) api.impact = provider.impact;
  if (can('user.provider.logout', provider.logout)) {
    api.removeCredential = (name, credential, impactVersion) => call('remove', 'user.provider.logout', async () => {
      const target = credential.kind === 'account' ? { accountId: credential.id } : { keyId: credential.id };
      const result = await provider.logout({ provider: name, ...target, ...versionField(impactVersion) });
      if (!isRecord(result) || result.state !== 'removed') throw invalid('remove', 'user.provider.logout', true);
      if (impactVersion !== undefined) {
        if (result.provider !== name || result.keyId !== target.keyId || result.accountId !== target.accountId) {
          throw invalid('remove', 'user.provider.logout', true);
        }
        return afterChange(result);
      }
    });
  }
  if (can('user.provider.update', provider.update)) {
    const update = provider.update;
    api.update = (target) => call('update', 'user.provider.update', async () => {
      const result: unknown = await update(target);
      if (!isRecord(result) || result.provider !== target.provider || result.action !== target.action) {
        throw invalid('update', 'user.provider.update', true);
      }
    });
  }
  if (can('user.provider.setEnabled', provider.setEnabled)) {
    const writeEnabled = provider.setEnabled;
    api.setEnabled = (target) => call('set-enabled', 'user.provider.setEnabled', async () => {
      if (!isRecord(target) || (target.enabled && target.impactVersion !== undefined)) {
        throw new ProviderRequestError('INVALID_ARGUMENT', 'set-enabled', 'not-dispatched', 'user.provider.setEnabled');
      }
      const { impactVersion, ...change } = target;
      const payload = toSetEnabledPayload(change);
      const result = await writeEnabled({ ...payload, ...versionField(impactVersion) });
      if (impactVersion !== undefined && isRecord(result)) {
        const { unavailable, impactAfter, ...echo } = result;
        if (!matchesSetEnabledResult(payload, echo)) throw invalid('set-enabled', 'user.provider.setEnabled', true);
        return afterChange({ unavailable, impactAfter });
      }
      if (!matchesSetEnabledResult(payload, result)) throw invalid('set-enabled', 'user.provider.setEnabled', true);
    });
  }
  return api;
}
