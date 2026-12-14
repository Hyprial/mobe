/**
 * Decision record (F2 private browser bridge, 2026-12-14):
 * - Python owns authenticated daemons and both GUI hosts. This process receives only the six-field
 *   private stdin contract, owns Chromium and two isolated contexts, and returns derived booleans.
 * - Real daemon sessions and served build/live-source assets are checked independently in both contexts.
 * - No response, locator, identity, launch URL, browser log, trace, screenshot, or raw error is emitted.
 * - Registry stops mirror the Python runner's exact classifiers. Any uncertain capture after org.request
 *   starts is REGISTRY_OUTCOME_UNKNOWN and never triggers an automatic write replay.
 */
import { rename, unlink, writeFile } from 'node:fs/promises';
import { isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
import { browserExecutable } from '../../support/browser.mjs';
import { assertNoCredentialLeak, openOrgDialog, sidebarPill } from './org-page.mjs';

const INPUT_LIMIT_BYTES = 32_768;
const DEFAULT_TIMEOUT_MS = 30_000;
const REQUEST_TIMEOUT_MS = 90_000;
const PENDING_TIMEOUT_MS = 120_000;
const MAX_REQUEST_ATTEMPTS = 20;
const REQUEST_PATH = '/daemon/request/org.request';
const ADDRESS_PATH = '/daemon/request/org.address';
const ADDRESS_FIELDS = ['authorityServerPublic', 'issuer', 'mailboxId', 'orgId'];
const INPUT_FIELDS = ['mode', 'authorityLaunchUrl', 'joinerLaunchUrl', 'orgName', 'orgId', 'orgAddress'];
const BLOCKED_CODES = new Set(['BRIDGE_INPUT_INVALID', 'BROWSER_UNAVAILABLE']);
const SAFE_CODES = new Set([
  ...BLOCKED_CODES,
  'GUI_ACCEPTANCE_FAILED',
  'ORG_REGISTRY_UNAVAILABLE',
  'REGISTRY_OUTCOME_UNKNOWN',
]);
const REGISTRY_TOUCHING_METHODS = new Set([
  'org.create', 'org.request_policy.set', 'org.request', 'org.leave', 'org.remove', 'org.delete',
]);
const BROWSER_ENV_NAMES = new Set([
  'PATH', 'HOME', 'USER', 'LOGNAME', 'SHELL', 'LANG', 'LC_ALL', 'LC_CTYPE',
  'TMPDIR', 'TMP', 'TEMP', 'PLAYWRIGHT_BROWSERS_PATH', 'MOBE_BROWSER_EXECUTABLE',
  'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'LD_LIBRARY_PATH', 'DYLD_LIBRARY_PATH',
  'FONTCONFIG_PATH', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME',
  'XDG_RUNTIME_DIR', 'DISPLAY',
]);

export class ProbeFailure extends Error {
  constructor(code = 'GUI_ACCEPTANCE_FAILED', stopReason = undefined) {
    const safeCode = SAFE_CODES.has(code) ? code : 'GUI_ACCEPTANCE_FAILED';
    super(safeCode);
    this.name = 'ProbeFailure';
    this.code = safeCode;
    this.stopReason = safeCode === 'ORG_REGISTRY_UNAVAILABLE'
      ? 'registry_unavailable'
      : safeCode === 'REGISTRY_OUTCOME_UNKNOWN' ? 'registry_outcome_unknown' : stopReason;
  }
}

function fail(code = 'GUI_ACCEPTANCE_FAILED', stopReason = undefined) {
  throw new ProbeFailure(code, stopReason);
}

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function canonicalJson(value) {
  return JSON.stringify(value).replace(/[\u007f-\uffff]/g, (character) =>
    `\\u${character.charCodeAt(0).toString(16).padStart(4, '0')}`);
}

function decodeAddress(raw) {
  const match = /^mobe-org:v2:([A-Za-z0-9_-]+)$/.exec(raw);
  if (!match || match[1].length % 4 === 1) return null;
  try {
    const bytes = Buffer.from(match[1], 'base64url');
    if (bytes.toString('base64url') !== match[1]) return null;
    const payload = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    const decoded = JSON.parse(payload);
    if (!isRecord(decoded)) return null;
    const keys = Object.keys(decoded);
    if (keys.length !== ADDRESS_FIELDS.length || !ADDRESS_FIELDS.every((field) => keys.includes(field))) return null;
    const fields = Object.fromEntries(ADDRESS_FIELDS.map((field) => [field, decoded[field]]));
    if (!/^nodekey:[0-9a-f]{64}$/.test(fields.authorityServerPublic)
        || fields.authorityServerPublic === `nodekey:${'0'.repeat(64)}`
        || typeof fields.issuer !== 'string'
        || !/^https:\/\//i.test(fields.issuer)
        || fields.issuer.trim() !== fields.issuer
        || fields.issuer.replace(/\/+$/, '') !== fields.issuer
        || typeof fields.mailboxId !== 'string'
        || !/^[A-Za-z0-9._:-]{1,128}$/.test(fields.mailboxId)
        || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(fields.orgId)) {
      return null;
    }
    const issuer = new URL(fields.issuer);
    if (issuer.protocol !== 'https:' || !issuer.host || issuer.search || issuer.hash) return null;
    return canonicalJson(fields) === payload ? fields : null;
  } catch {
    return null;
  }
}

function parseLaunch(raw) {
  if (typeof raw !== 'string' || raw.length === 0 || raw.length > 8_192) fail('BRIDGE_INPUT_INVALID');
  try {
    const parsed = new URL(raw);
    const loopback = ['127.0.0.1', 'localhost', '::1', '[::1]'].includes(parsed.hostname);
    const params = new URLSearchParams(parsed.hash.slice(1));
    const grants = params.getAll('grant');
    if (parsed.protocol !== 'http:' || !loopback || parsed.username || parsed.password || parsed.search
        || grants.length !== 1 || grants[0].length < 32 || grants[0].length > 4_096
        || [...params.keys()].some((key) => key !== 'grant')) {
      fail('BRIDGE_INPUT_INVALID');
    }
    return { origin: parsed.origin, grant: grants[0] };
  } catch (error) {
    if (error instanceof ProbeFailure) throw error;
    fail('BRIDGE_INPUT_INVALID');
  }
}

export function validateBridgeInput(value) {
  if (!isRecord(value)) fail('BRIDGE_INPUT_INVALID');
  const keys = Object.keys(value);
  if (keys.length !== INPUT_FIELDS.length || !INPUT_FIELDS.every((field) => keys.includes(field))) {
    fail('BRIDGE_INPUT_INVALID');
  }
  if (value.mode !== 'build' && value.mode !== 'live-source') fail('BRIDGE_INPUT_INVALID');
  if (typeof value.orgName !== 'string' || value.orgName.length > 63
      || !/^group-[a-z0-9-]+$/.test(value.orgName) || value.orgName.endsWith('-acl')) {
    fail('BRIDGE_INPUT_INVALID');
  }
  if (typeof value.orgId !== 'string'
      || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(value.orgId)) {
    fail('BRIDGE_INPUT_INVALID');
  }
  if (typeof value.orgAddress !== 'string' || value.orgAddress.length > 4_096) fail('BRIDGE_INPUT_INVALID');
  const addressFields = decodeAddress(value.orgAddress);
  if (addressFields === null || addressFields.orgId !== value.orgId) fail('BRIDGE_INPUT_INVALID');
  const authority = parseLaunch(value.authorityLaunchUrl);
  const joiner = parseLaunch(value.joinerLaunchUrl);
  if (value.authorityLaunchUrl === value.joinerLaunchUrl || authority.origin === joiner.origin) {
    fail('BRIDGE_INPUT_INVALID');
  }
  return {
    config: {
      mode: value.mode,
      authorityLaunchUrl: value.authorityLaunchUrl,
      joinerLaunchUrl: value.joinerLaunchUrl,
      orgName: value.orgName,
      orgId: value.orgId,
      orgAddress: value.orgAddress,
    },
    addressFields,
  };
}

export function parseBridgeInput(text) {
  if (typeof text !== 'string' || Buffer.byteLength(text, 'utf8') > INPUT_LIMIT_BYTES) fail('BRIDGE_INPUT_INVALID');
  try {
    return validateBridgeInput(JSON.parse(text));
  } catch (error) {
    if (error instanceof ProbeFailure) throw error;
    fail('BRIDGE_INPUT_INVALID');
  }
}

export function buildSyntheticV1Address(orgName, fields) {
  const payload = canonicalJson({
    authorityServerPublic: fields.authorityServerPublic,
    issuer: fields.issuer,
    mailboxId: fields.mailboxId,
    org: orgName,
  });
  return `mobe-org:v1:${Buffer.from(payload, 'utf8').toString('base64url')}`;
}

export function registryStopReason(method, body) {
  if (!isRecord(body) || body.ok !== false) return null;
  if (body.code === 'ORG_REGISTRY_UNAVAILABLE' || body.code === 'REGISTRY_UNAVAILABLE') {
    return 'registry_unavailable';
  }
  const message = typeof body.message === 'string'
    ? body.message
    : typeof body.error === 'string' ? body.error : null;
  if (body.code === 'DAEMON_ERROR' && message === 'organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)') {
    return 'registry_unavailable';
  }
  if (!REGISTRY_TOUCHING_METHODS.has(method)) return null;
  if (body.code === 'DAEMON_ERROR' && body.data == null
      && message === `${method} handler raised an undeclared error code`) {
    return 'registry_outcome_unknown';
  }
  if (method === 'org.create' && body.code === 'unavailable'
      && isRecord(body.data) && body.data.leg === 'org-registry-claim') {
    return 'registry_outcome_unknown';
  }
  return null;
}

function throwRegistryStop(method, body) {
  const reason = registryStopReason(method, body);
  if (reason === 'registry_unavailable') fail('ORG_REGISTRY_UNAVAILABLE', reason);
  if (reason === 'registry_outcome_unknown') fail('REGISTRY_OUTCOME_UNKNOWN', reason);
}

export function joinedResultMatches(config, result) {
  return isRecord(result) && result.org === config.orgName && result.spaceId === config.orgId;
}

export function chromiumEnvironment(source = process.env) {
  const env = {};
  for (const name of BROWSER_ENV_NAMES) {
    if (typeof source[name] === 'string') env[name] = source[name];
  }
  env.NO_PROXY = '127.0.0.1,localhost,::1';
  env.no_proxy = '127.0.0.1,localhost,::1';
  return env;
}

async function writeChromiumPid(directory, pid) {
  if (typeof directory !== 'string' || !isAbsolute(directory)) throw new Error('TMPDIR must be absolute');
  const target = join(directory, 'chromium.pid');
  const temporary = `${target}.tmp`;
  try {
    await writeFile(temporary, `${pid}\n`, { encoding: 'ascii', mode: 0o600, flag: 'wx' });
    await rename(temporary, target);
  } catch (error) {
    await unlink(temporary).catch(() => undefined);
    throw error;
  }
}

export async function launchOwnedBrowser({
  runtime = chromium,
  environment = process.env,
  executablePath = browserExecutable(),
} = {}) {
  const server = await runtime.launchServer({
    executablePath,
    headless: true,
    host: '127.0.0.1',
    args: ['--no-sandbox'],
    env: chromiumEnvironment(environment),
  });
  try {
    const pid = server.process()?.pid;
    if (typeof pid !== 'number' || !Number.isSafeInteger(pid) || pid <= 0) {
      throw new Error('Chromium returned an invalid process id');
    }
    await writeChromiumPid(environment.TMPDIR, pid);
    const browser = await runtime.connect(server.wsEndpoint());
    return { browser, server };
  } catch (error) {
    await server.close().catch(() => undefined);
    throw error;
  }
}

function observeContext(context, origin, expectedAddress = null) {
  const state = {
    paths: [],
    orgRequests: [],
    crossOrigin: false,
    authorization: false,
    grantInUrl: false,
    pageErrors: 0,
    captureInvalid: false,
  };
  context.on('request', (request) => {
    try {
      const url = new URL(request.url());
      if (url.protocol !== 'http:' && url.protocol !== 'https:') return;
      if (url.origin !== origin) state.crossOrigin = true;
      if (Object.hasOwn(request.headers(), 'authorization')) state.authorization = true;
      if (url.search.includes('grant=') || url.hash.includes('grant=')) state.grantInUrl = true;
      if (state.paths.length < 2_048) state.paths.push(url.pathname);
      if (url.origin === origin && url.pathname === REQUEST_PATH && state.orgRequests.length < MAX_REQUEST_ATTEMPTS + 1) {
        let exactAddress = false;
        try {
          const params = JSON.parse(request.postData() ?? '{}');
          exactAddress = isRecord(params) && Object.keys(params).length === 1 && params.address === expectedAddress;
        } catch {
          exactAddress = false;
        }
        state.orgRequests.push({ exactAddress });
      }
    } catch {
      state.captureInvalid = true;
    }
  });
  context.on('pageerror', () => { state.pageErrors += 1; });
  return state;
}

function checkServedMode(state, mode) {
  const live = state.paths.includes('/src/main.tsx') && state.paths.includes('/@vite/client');
  const built = state.paths.some((path) => path.startsWith('/assets/') && path.endsWith('.js'));
  if (mode === 'live-source' ? !live : !built || live) fail();
}

async function openHandoff(context, launchUrl, mode, expectedAddress = null) {
  const launch = parseLaunch(launchUrl);
  const observed = observeContext(context, launch.origin, expectedAddress);
  const page = await context.newPage();
  page.setDefaultTimeout(DEFAULT_TIMEOUT_MS);
  const sessionResponse = page.waitForResponse(
    (response) => new URL(response.url()).origin === launch.origin
      && new URL(response.url()).pathname === '/daemon/session',
    { timeout: DEFAULT_TIMEOUT_MS },
  );
  const navigation = page.goto(launchUrl, { waitUntil: 'domcontentloaded', timeout: DEFAULT_TIMEOUT_MS });
  const [response] = await Promise.all([sessionResponse, navigation]);
  const session = await response.json().catch(() => null);
  if (!isRecord(session) || session.ok !== true || session.driver !== 'daemon' || session.phase !== 'ready') fail();
  await page.locator('.app-frame').waitFor();
  const current = new URL(page.url());
  if (current.origin !== launch.origin || current.hash !== '') fail();
  checkServedMode(observed, mode);
  return { page, observed, grant: launch.grant };
}

async function checkContextBoundary(page, observed, grant) {
  if (observed.crossOrigin || observed.authorization || observed.grantInUrl
      || observed.pageErrors !== 0 || observed.captureInvalid) {
    fail();
  }
  await assertNoCredentialLeak({ page, sentAuthorization: () => observed.authorization }, [grant]);
}

async function authorityCheck(context, input, facts) {
  const { config } = input;
  const { page, observed, grant } = await openHandoff(context, config.authorityLaunchUrl, config.mode);
  const displayName = config.orgName.startsWith('group-') ? config.orgName.slice(6) : config.orgName;
  const pill = sidebarPill(page);
  await pill.waitFor();
  await pill.click();
  const switcher = page.getByRole('group', { name: '切换组织' });
  const row = switcher.locator(`[data-org="${config.orgName}"]`);
  await row.waitFor();
  await row.getByRole('button', { name: `管理 ${displayName}`, exact: true }).click();
  await page.getByRole('heading', { name: `管理组织 · ${displayName}`, exact: true }).waitFor();
  await page.locator('[data-org-section="basics"]').waitFor();
  const answerPromise = page.waitForResponse(
    (response) => new URL(response.url()).origin === new URL(config.authorityLaunchUrl).origin
      && new URL(response.url()).pathname === ADDRESS_PATH,
    { timeout: DEFAULT_TIMEOUT_MS },
  );
  await page.getByRole('button', { name: '显示组织地址', exact: true }).click();
  const answer = await answerPromise;
  const body = await answer.json().catch(() => null);
  throwRegistryStop('org.address', body);
  if (!isRecord(body) || body.ok !== true || !joinedAddress(body.result, config)) fail();
  const addressText = page.locator('[data-org-address-text]');
  await addressText.waitFor();
  if (await addressText.textContent() !== config.orgAddress) fail();
  await page.getByRole('button', { name: '复制组织地址', exact: true }).click();
  await page.getByRole('status').filter({ hasText: '已复制' }).waitFor();
  if (await page.evaluate(() => navigator.clipboard.readText()) !== config.orgAddress) fail();
  await checkContextBoundary(page, observed, grant);
  facts.addressMatches = true;
}

function joinedAddress(result, config) {
  if (!isRecord(result) || result.org !== config.orgName || result.address !== config.orgAddress) return false;
  const decoded = decodeAddress(result.address);
  return decoded !== null && decoded.orgId === config.orgId;
}

async function joinCheck(context, input, facts) {
  const { config, addressFields } = input;
  const { page, observed, grant } = await openHandoff(context, config.joinerLaunchUrl, config.mode, config.orgAddress);
  const dialog = await openOrgDialog(page);
  const requestTab = dialog.getByRole('tab', { name: '申请加入', exact: true });
  if (await requestTab.count()) await requestTab.click();
  const addressInput = dialog.getByLabel('组织地址', { exact: true });
  await addressInput.fill(buildSyntheticV1Address(config.orgName, addressFields));
  await dialog.getByRole('button', { name: '申请加入', exact: true }).click();
  await dialog.getByText('请粘贴有效的 mobe-org:v2: 组织地址', { exact: true }).waitFor();
  if (await addressInput.getAttribute('aria-invalid') !== 'true' || observed.orgRequests.length !== 0) fail();
  facts.v1Rejected = true;
  await addressInput.fill(config.orgAddress);
  let mutationStarted = false;
  try {
    const displayName = config.orgName.startsWith('group-') ? config.orgName.slice(6) : config.orgName;
    const deadline = Date.now() + PENDING_TIMEOUT_MS;
    for (let attempt = 0; attempt < MAX_REQUEST_ATTEMPTS; attempt += 1) {
      const before = observed.orgRequests.length;
      const responsePromise = page.waitForResponse(
        (response) => new URL(response.url()).origin === new URL(config.joinerLaunchUrl).origin
          && new URL(response.url()).pathname === REQUEST_PATH,
        { timeout: REQUEST_TIMEOUT_MS },
      );
      const action = attempt === 0
        ? dialog.getByRole('button', { name: '申请加入', exact: true })
        : dialog.getByRole('button', { name: '再次查询', exact: true });
      try {
        await Promise.all([responsePromise, action.click({ timeout: Math.max(1, deadline - Date.now()) })]);
      } catch (error) {
        mutationStarted ||= observed.orgRequests.length > before;
        if (mutationStarted) fail('REGISTRY_OUTCOME_UNKNOWN', 'registry_outcome_unknown');
        throw error;
      }
      mutationStarted ||= observed.orgRequests.length > before;
      if (observed.orgRequests.length !== before + 1 || !observed.orgRequests.at(-1).exactAddress) {
        fail(mutationStarted ? 'REGISTRY_OUTCOME_UNKNOWN' : 'GUI_ACCEPTANCE_FAILED', mutationStarted ? 'registry_outcome_unknown' : undefined);
      }
      const response = await responsePromise;
      const body = await response.json().catch(() => null);
      throwRegistryStop('org.request', body);
      if (!isRecord(body) || typeof body.ok !== 'boolean'
          || !['not-dispatched', 'dispatched', 'unknown'].includes(body.dispatch)
          || (body.ok === true && (body.dispatch !== 'dispatched' || body.method !== 'org.request'))
          || (body.ok === false && typeof body.code !== 'string')
          || body.dispatch === 'unknown' || body.code === 'ORG_ACTOR_TIMEOUT') {
        fail('REGISTRY_OUTCOME_UNKNOWN', 'registry_outcome_unknown');
      }
      if (body.ok === false) {
        if (body.code === 'REQUEST_PENDING' && body.dispatch === 'dispatched' && Date.now() < deadline) continue;
        fail();
      }
      if (!joinedResultMatches(config, body.result)) fail();
      await dialog.getByRole('status').filter({ hasText: `已加入 ${displayName}` }).waitFor();
      facts.joinedExpectedOrg = true;
      await dialog.getByRole('button', { name: '完成', exact: true }).click();
      await dialog.waitFor({ state: 'hidden' });
      await page.getByRole('heading', { name: displayName, exact: true }).waitFor();
      await checkContextBoundary(page, observed, grant);
      return;
    }
    fail();
  } catch (error) {
    mutationStarted ||= observed.orgRequests.length > 0;
    if (error instanceof ProbeFailure) throw error;
    if (mutationStarted) fail('REGISTRY_OUTCOME_UNKNOWN', 'registry_outcome_unknown');
    fail();
  }
}

function resultFor(code, facts) {
  const status = code === null ? 'PASS' : BLOCKED_CODES.has(code) ? 'BLOCKED' : 'FAIL';
  const result = {
    status,
    ...(code === null ? {} : { code }),
    addressMatches: facts.addressMatches === true,
    v1Rejected: facts.v1Rejected === true,
    joinedExpectedOrg: facts.joinedExpectedOrg === true,
  };
  if (code === 'ORG_REGISTRY_UNAVAILABLE') result.stopReason = 'registry_unavailable';
  if (code === 'REGISTRY_OUTCOME_UNKNOWN') result.stopReason = 'registry_outcome_unknown';
  return result;
}

export async function runProbe(value, dependencies = {}) {
  const input = validateBridgeInput(value);
  const facts = { addressMatches: false, v1Rejected: false, joinedExpectedOrg: false };
  const launch = dependencies.launchBrowser ?? launchOwnedBrowser;
  const authority = dependencies.checkAuthority ?? authorityCheck;
  const join = dependencies.checkJoin ?? joinCheck;
  let launched;
  try {
    launched = await launch();
  } catch {
    return resultFor('BROWSER_UNAVAILABLE', facts);
  }
  const { browser, server } = launched;
  const contexts = [];
  let failure = null;
  let cleanupFailed = false;
  try {
    const authorityContext = await browser.newContext({ viewport: { width: 1366, height: 900 } });
    contexts.push(authorityContext);
    await authorityContext.grantPermissions(['clipboard-read', 'clipboard-write'], {
      origin: parseLaunch(input.config.authorityLaunchUrl).origin,
    });
    await authority(authorityContext, input, facts);
    const joinerContext = await browser.newContext({ viewport: { width: 1366, height: 900 } });
    contexts.push(joinerContext);
    await join(joinerContext, input, facts);
  } catch (error) {
    failure = error instanceof ProbeFailure ? error.code : 'GUI_ACCEPTANCE_FAILED';
  }
  for (const context of contexts.reverse()) {
    try { await context.close(); } catch { cleanupFailed = true; }
  }
  try { await browser.close(); } catch { cleanupFailed = true; }
  try { await server.close(); } catch { cleanupFailed = true; }
  if (failure === null && (cleanupFailed || !facts.addressMatches || !facts.v1Rejected || !facts.joinedExpectedOrg)) {
    failure = 'GUI_ACCEPTANCE_FAILED';
  }
  return resultFor(failure, facts);
}

async function readStdin() {
  let size = 0;
  const chunks = [];
  for await (const chunk of process.stdin) {
    const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    size += bytes.length;
    if (size > INPUT_LIMIT_BYTES) fail('BRIDGE_INPUT_INVALID');
    chunks.push(bytes);
  }
  return Buffer.concat(chunks).toString('utf8');
}

async function main() {
  let result;
  try {
    if (process.argv.length !== 2) fail('BRIDGE_INPUT_INVALID');
    const input = parseBridgeInput(await readStdin());
    result = await runProbe(input.config);
  } catch (error) {
    const code = error instanceof ProbeFailure ? error.code : 'BRIDGE_INPUT_INVALID';
    result = resultFor(code, {});
  }
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

if (fileURLToPath(import.meta.url) === resolve(process.argv[1] ?? '')) await main();
