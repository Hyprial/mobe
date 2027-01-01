/**
 * 测试专用：用真实 AppShell 与产品 org 路由模块渲染组织入口，组织数据走 createOrgLiveSource +
 * 生成客户端（fake request port 记录每一次请求）。探针模块的 feed 页取 ctx.shell，并给一个
 * 「探针刷新」按钮调用外壳内组织域的 gateway.refresh，用来模拟列表在别处发生变化。
 */
import { useReducer } from 'react';
import { render, screen, within } from '@testing-library/react';
import { AppShell } from '../../../src/app/AppShell';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { createRouteRegistry, type RouteModule, type ShellApi } from '../../../src/app/routes';
import { orgModule } from '../../../src/app/routes/org';
import { DomainError, type RequestDiagnostics } from '../../../src/client';
import { createOrgLiveSource, useOrgDomain, type OrgGateway } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import type { GuiPage, GuiRoute, ObjectPanelSubject } from '../../../src/state/routes';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../demo-baseline';
import { orgBackendFor } from '../org-backend';

export interface RecordedCall {
  readonly method: string;
  readonly params: Record<string, unknown>;
}

export type OrgHandler = (method: string, params: Record<string, unknown>) => unknown;

export interface OrgPortDouble {
  readonly calls: RecordedCall[];
  handler: OrgHandler;
  request(method: string, params: Record<string, unknown>): Promise<unknown>;
}

export function orgPortDouble(handler: OrgHandler): OrgPortDouble {
  const port: OrgPortDouble = {
    calls: [],
    handler,
    async request(method, params) {
      port.calls.push({ method, params });
      return port.handler(method, params);
    },
  };
  return port;
}

export function domainError(code: string, method: string, dispatch: RequestDiagnostics['dispatch'] = 'not-dispatched'): DomainError {
  return new DomainError(code, code, null, {
    method,
    requestId: null,
    status: null,
    dispatch,
    catalogDigest: null,
    attempts: 1,
    startedAt: 0,
    durationMs: 1,
  });
}

/** What a dialog with this button says, and the daemon's cause, when `org.create` stopped after the save (#1672). */
export const CREATE_TO_REPEAT = {
  saved: {
    text: (button: string) => `组织已保存，但还没建完。请再点一次「${button}」，不要关闭这个窗口。`,
    cause: 'The organization was saved, but creation did not finish (ORG_NETWORK_ERROR: no answer). Repeat with the same spaceId, name and parent.',
  },
  unknown: {
    text: (button: string) => `组织可能已经保存，但还不能确定。请再点一次「${button}」来确认，不会重复创建；不要关闭这个窗口。`,
    cause: 'The organization may have been saved, but creation did not finish (ORG_NETWORK_ERROR: no answer). Repeat with the same spaceId, name and parent.',
  },
} as const;

/** The button a dialog's text tells the user to press: the one whose label is quoted in the text. */
export function quotedButton(dialog: HTMLElement, alert: HTMLElement): HTMLElement {
  return within(dialog).getByRole('button', { name: /「([^」]+)」/.exec(alert.textContent ?? '')?.[1] ?? 'no button is named' });
}

export function createToRepeat(commitState: keyof typeof CREATE_TO_REPEAT): DomainError {
  const { diagnostics } = domainError('SUBMIT_OUTCOME_UNKNOWN', 'org.create', 'dispatched');
  return new DomainError('SUBMIT_OUTCOME_UNKNOWN', CREATE_TO_REPEAT[commitState].cause, { commitState }, diagnostics);
}

export const notServed = (method: string): never => {
  throw domainError('NOT_FOUND', method);
};

export interface OrgRow {
  readonly org: string;
  readonly name?: string | null;
  readonly spaceId?: string;
  readonly role?: 'owner' | 'member' | null;
  readonly parent?: string;
  readonly current?: boolean;
}

export function orgList(rows: readonly OrgRow[]) {
  return {
    ok: true,
    leftOrgs: [],
    notices: [],
    orgs: rows.map((row) => ({
      org: row.org,
      name: row.name === undefined ? row.org.replace(/^group-/, '') : row.name,
      spaceId: row.spaceId ?? `space-${row.org}`,
      role: row.role === undefined ? 'member' : row.role,
      devices: 1,
      state: 'active',
      kind: 'work',
      current: row.current ?? false,
      authorityDevice: null,
      ...(row.parent ? { parent: row.parent, tailnetId: 'tn' } : { tailnetId: 'tn' }),
    })),
  };
}

function space(spaceId: string, name: string) {
  return { spaceId, name, owner: 'user:me', createdAt: '2026-12-09T09:30:00Z' };
}

export function acmeOwnerRead(method: string, params: Record<string, unknown>) {
  const owner = 'user:test@example.invalid';
  const spaceId = 'space-group-acme';
  const created = '2026-12-09T09:30:00Z';
  if (method === 'org.network' && params.org === 'group-acme') {
    const self = { deviceId: 'dev-a', owner };
    return {
      orgs: ['group-acme'], unavailableOrgs: [], dataProblems: [], self,
      paneStatus: { directory: { available: true }, mappedPeers: { available: false }, sidecar: { available: false } },
      directory: { 'group-acme': [{ ...self, presence: 'online', updatedAt: created }] },
    };
  }
  if (method === 'orgfs.spaces') return { spaces: [{ space_id: spaceId, name: 'acme', owner, created_at: created }] };
  if (method === 'orgfs.members' && params.spaceId === spaceId) {
    return { members: [{
      space_id: spaceId, user: owner, mode: 'rw', added_by: owner, added_at: created, uidRef: 'u.ou_cccccccccccccccc',
    }] };
  }
  return notServed(method);
}

export const CREATE_SPACE_ID = '11111111-1111-4111-8111-111111111111';
export const CREATE_ACL_SPACE_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
export const JOIN_SPACE_ID = '22222222-2222-4222-8222-222222222222';

/** A well-formed org.create result; `overrides` replaces the publish flags and the like. */
export function createResult(org: string, overrides: Record<string, unknown> = {}) {
  const spaceId = typeof overrides.spaceId === 'string' ? overrides.spaceId : CREATE_SPACE_ID;
  return {
    org,
    name: org.replace(/^group-/, ''),
    spaceId,
    aclSpaceId: CREATE_ACL_SPACE_ID,
    space: space(spaceId, org),
    aclSpace: space(CREATE_ACL_SPACE_ID, `${org}-acl`),
    existed: false,
    aclExisted: false,
    tailnetInitialized: true,
    published: true,
    devicePublished: true,
    ...overrides,
  };
}

/** A well-formed org.join result with all four steps done. */
export function joinResult(org: string) {
  return {
    org,
    spaceId: JOIN_SPACE_ID,
    steps: [
      { kind: 'connect-inviter', ok: true, detail: 'tailnet redeemed' },
      { kind: 'join-org', ok: true, detail: 'joined both spaces' },
      { kind: 'register-device', ok: true, detail: 'registered this device' },
      { kind: 'connect-members', ok: true, detail: 'mapped 1 member device(s)' },
    ],
  };
}

/** A targets row for an agent in the given organisations. */
export function agentTarget(agentId: string, orgs?: readonly string[]) {
  return {
    targetKind: 'agent',
    targetUri: `agent:me:node-a:${agentId}`,
    actor: `agent:me:node-a:${agentId}`,
    status: 'online',
    deliverable: true,
    agentId,
    displayName: agentId,
    ...(orgs ? { orgs: [...orgs] } : {}),
  };
}

let probeShell: ShellApi | undefined;
let probeGateway: OrgGateway | undefined;

export function refreshOrgList() {
  if (!probeGateway) throw new Error('the probe page was not rendered');
  return probeGateway.refresh(null);
}

const probeModule: RouteModule = {
  id: 'feed',
  pages: {
    feed: (ctx) => {
      probeShell = ctx.shell;
      return <ProbePage />;
    },
  },
};

function ProbePage() {
  const domain = useOrgDomain();
  probeGateway = domain.gateway;
  return (
    <section>
      <h1>探针页</h1>
      <button type="button" onClick={() => void domain.gateway.refresh(null)}>探针刷新</button>
    </section>
  );
}

/** The ShellApi the probe page last saw; the probe page renders on every shell render while it is the route. */
export function harnessShell(): ShellApi {
  if (!probeShell) throw new Error('the probe page was not rendered');
  return probeShell;
}

let routeNow: GuiRoute | null = null;

/** The committed route, read from the reducer state. */
export function harnessRoute(): GuiRoute | null {
  return routeNow;
}

let viewedNow: string | null = null;

/** The committed shell organisation, read from the reducer state (the probe page stops rendering off the feed). */
export function harnessViewedOrg(): string | null {
  return viewedNow;
}

export interface OrgShellOptions {
  readonly panel?: ObjectPanelSubject;
  readonly extraModules?: readonly RouteModule[];
  readonly capabilities?: Partial<GuiCapabilities>;
  readonly hiddenPages?: readonly GuiPage[];
}

export function mountOrgShell(port: OrgPortDouble, options: OrgShellOptions = {}) {
  probeShell = undefined;
  probeGateway = undefined;
  routeNow = null;
  viewedNow = null;
  const registry = createRouteRegistry([orgModule, probeModule, ...(options.extraModules ?? [])]);
  const capabilities: GuiCapabilities = {
    ...AUTHENTICATED_TEST_CAPABILITIES,
    orgSource: createOrgLiveSource(orgBackendFor(port), () => ({ available: true })),
    ...options.capabilities,
  };
  const Harness = () => {
    const [state, dispatch] = useReducer(appReducer, undefined, () => {
      const start = appReducer(createEmptyState(), { type: 'navigate', page: 'feed' });
      return options.panel ? appReducer(start, { type: 'shell-panel', subject: options.panel }) : start;
    });
    routeNow = state.route ?? null;
    viewedNow = state.shell?.currentOrgId ?? null;
    const hidden = new Set<GuiPage>(options.hiddenPages);
    if (!registry.pages.settings) hidden.add('settings');
    return <AppShell state={state} dispatch={dispatch} registry={registry} hiddenPages={hidden} />;
  };
  const view = render(
    <GuiCapabilitiesProvider value={capabilities}>
      <Harness />
    </GuiCapabilitiesProvider>,
  );
  return view;
}

export async function renderOrgShell(port: OrgPortDouble, options: OrgShellOptions = {}) {
  const view = mountOrgShell(port, options);
  await screen.findByRole('heading', { level: 1, name: '探针页' });
  return view;
}

export function sidebar(): HTMLElement {
  return screen.getByRole('navigation', { name: '侧栏' });
}
