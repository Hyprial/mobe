/*
 * Decision record (PR 1f/F2): the organization area reports an `unavailable`
 * result as one notification (subject = the control label, warning tone,
 * notice source `method · CODE`) and never as page text; actions the source
 * does not implement have no control; the 组织 destination exists only when
 * the composition has an org source; links to other destinations render only
 * when that destination is available.
 * Decision record (GUI rework F, 2026-12-09): the local notification centre that listed each refusal's
 * `method · CODE` is deleted. The shell cases now assert that the code is on no surface at all: the toast
 * carries the text only and no bell exists until P5 supplies notifications.
 * Decision record (GUI rework P3, 2026-12-09; P3-plan §6.3, owner #19-#23): the new organisation page has no
 * settings, file editing, migration, template, rename, repair or leave controls, so their opener and toast
 * cases left with the old page. Create and join run from the join-or-create dialog; a refused invite has no
 * control at all. Remove member returns with the manage page.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { vi } from 'vitest';
import { App } from '../../../src/App';
import { PageAvailabilityProvider } from '../../../src/app/page-availability';
import { createBackendConnection } from '../../../src/app/backend';
import { createConnectedGuiCapabilities } from '../../../src/app/capabilities';
import { HttpError, TransportError, type RequestDiagnostics } from '../../../src/client';
import { buildOrgDevPreview, type OrgDevScenario } from '../../support/org-scenarios';
import { FixtureApp } from '../../../src/dev/FixtureApp';
import { OrgDomainProvider, type OrgDomainSource } from '../../../src/features/org/impl/domain/context';
import { createOrgLiveSource } from '../../../src/features/org/impl/domain/live-source';
import { orgMethodRefusal } from '../../../src/features/org/impl/api/method-access';
import { UNWIRED_SOURCE } from '../../../src/features/org/impl/domain/context';
import type { OrgGateway, OrgResult } from '../../../src/features/org/impl/domain/types';
import { OrgReminderCards, OrgWorkspace } from '../../../src/features/org';
import { authenticatedTestActions } from '../../support/demo-baseline';
import { expectUnavailableToast } from '../../support/notify-harness';
import { orgBackendFor } from '../../support/org-backend';
import { openOrgTab, openRail, stubRadixPointerApis } from './org-render';

beforeAll(stubRadixPointerApis);

const NEVER_IMPLEMENTED = [
  'claimInvite', 'renameOrg', 'listTemplates', 'previewImport',
  'validateConfig', 'publishCandidate', 'adoptCandidate', 'decideMigration',
  'checkMigration', 'planMigration',
  'submitMigration', 'startMigration', 'cancelMigration', 'rollbackMigration',
] as const;

type Override = Partial<Record<keyof OrgGateway, unknown>>;
type Wrap = (base: OrgGateway, store: Parameters<OrgDomainSource['createGateway']>[0]) => Override;

function previewSource(
  scenario: Exclude<OrgDevScenario, 'off'>,
  { strip = false, override = {}, refusal, wrap }: {
    readonly strip?: boolean;
    readonly override?: Override;
    readonly wrap?: Wrap;
    readonly refusal?: OrgDomainSource['refusal'];
  } = {},
): OrgDomainSource {
  const preview = buildOrgDevPreview(scenario, { latencyMs: 0 });
  if (!preview) throw new Error(`no preview for ${scenario}`);
  return {
    ...preview.source,
    ...(refusal ? { refusal } : {}),
    createGateway: (store) => {
      const gateway: Record<string, unknown> = { ...preview.source.createGateway(store) };
      if (strip) for (const name of ['setCurrentOrg', ...NEVER_IMPLEMENTED]) delete gateway[name];
      const base = gateway as unknown as OrgGateway;
      return { ...gateway, ...override, ...(wrap ? wrap(base, store) : {}) } as unknown as OrgGateway;
    },
  };
}

function renderPreview(source: OrgDomainSource, scenario: Exclude<OrgDevScenario, 'off'> = 'owner') {
  const preview = buildOrgDevPreview(scenario, { latencyMs: 0 });
  if (!preview) throw new Error(`no preview for ${scenario}`);
  const user = userEvent.setup();
  const view = render(
    <OrgDomainProvider source={source}>
      <FixtureApp
        dataMode="fixture"
        agentSeed={preview.agentSeed}
        agentGateway={preview.agentGateway}
        chatSeed={preview.chatSeed}
      />
    </OrgDomainProvider>,
  );
  return { user, view };
}

const unavailable = async (): Promise<OrgResult<never>> => ({ kind: 'unavailable' });

async function openJoinOrCreate(user: ReturnType<typeof userEvent.setup>) {
  await openRail(user, '组织');
  await user.click(await screen.findByRole('button', { name: '当前组织，点击切换' }));
  await user.click(await screen.findByRole('button', { name: '加入或创建组织' }));
  return screen.findByRole('dialog', { name: '加入或创建组织' });
}

describe('an unavailable result is one notification and nothing else', () => {
  it('createOrg: one toast, the dialog stays with its draft and no success', async () => {
    const { user } = renderPreview(previewSource('owner', { override: { createOrg: unavailable } }));
    const dialog = await openJoinOrCreate(user);
    await user.type(within(dialog).getByRole('textbox', { name: '组织名称' }), 'design-team');
    await user.click(within(dialog).getByRole('button', { name: '创建组织' }));

    await waitFor(() => expectUnavailableToast('创建组织暂不可用。'));
    expect(within(dialog).getByRole('button', { name: '创建组织' })).toBeEnabled();
    expect(within(dialog).getByRole('textbox', { name: '组织名称' })).toHaveValue('design-team');
    expect(within(dialog).queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/已创建组织/)).toBeNull();
  });

  it('a join refused at dispatch gives the typed link back', async () => {
    const { user } = renderPreview(previewSource('owner', { override: { joinByLink: unavailable } }));
    const dialog = await openJoinOrCreate(user);
    await user.click(within(dialog).getByRole('tab', { name: '加入' }));
    await user.type(within(dialog).getByRole('textbox', { name: '邀请码或邀请链接' }), 'mobe://join#v2.example-only');
    await user.click(within(dialog).getByRole('button', { name: '加入组织' }));

    await waitFor(() => expectUnavailableToast('加入组织暂不可用。'));
    expect(within(dialog).getByRole('textbox', { name: '邀请码或邀请链接' })).toHaveValue('mobe://join#v2.example-only');
    expect(screen.queryByText(/已加入组织/)).toBeNull();
  });
});

const ORG_LIST = {
  orgs: [{ org: 'group-mobe-dev', spaceId: 'space-team', role: 'owner', devices: 1, state: 'active' }],
  leftOrgs: [],
};

function diagnostics(method: string, dispatch: RequestDiagnostics['dispatch']): RequestDiagnostics {
  return { method, requestId: null, status: null, dispatch, catalogDigest: null, attempts: 0, startedAt: 0, durationMs: 0 };
}

function formalApp(extraMethods: readonly string[] = [], listError?: () => Error) {
  const calls: string[] = [];
  const methods = [
    { name: 'org.list', callable: true, state: 'available', mutates: false },
    { name: 'org.create', callable: true, state: 'available', mutates: true },
    ...extraMethods.map((name) => ({ name, callable: true, state: 'available', mutates: false })),
  ] as const;
  const connection = createBackendConnection({
    async invoke<TResult>(method: string): Promise<TResult> {
      calls.push(method);
      if (method === 'org.list') {
        if (listError) throw listError();
        return ORG_LIST as TResult;
      }
      throw new TransportError('configuration', 'METHOD_NOT_FOUND', 'unexpected', {
        method, requestId: null, status: null, dispatch: 'not-dispatched', catalogDigest: null,
        attempts: 0, startedAt: 0, durationMs: 0,
      });
    },
  }, {
    interfaceVersion: 1, driver: 'contract-mock', phase: 'ready', generation: 'g1', catalogDigest: 'sha256:c',
    methods, verifiedWrites: [],
  });
  const capabilities = {
    ...createConnectedGuiCapabilities(connection),
    account: authenticatedTestActions(),
  };
  return { connection, capabilities, calls };
}

describe('formal composition over the live org source', () => {
  it('renders none of the controls the live source never implements on any tab', async () => {
    const { capabilities } = formalApp(['org.network']);
    const user = userEvent.setup();
    render(<App capabilities={capabilities} initialPage="org" />);
    await screen.findByRole('heading', { level: 1, name: 'mobe-dev' });
    const tabs = within(screen.getByRole('tablist', { name: '组织页签' })).getAllByRole('tab');
    for (const tab of tabs) {
      await user.click(tab);
      const page = document.querySelector('.org-overview') as HTMLElement;
      for (const name of ['设为当前组织', '采信', '校验', '发布候选', '从模板导入', '改名', '离开组织', '修复', '同步组织配置', '新建']) {
        expect(within(page).queryByRole('button', { name })).toBeNull();
      }
    }
  });

  it('the live gateway defines none of the 14 unsupported actions and gates every defined write on the catalog', () => {
    const access = (method: string) => method === 'org.invite'
      ? { available: false as const, code: 'WRITE_METHOD_UNVERIFIED' }
      : { available: true as const };
    const source = createOrgLiveSource(orgBackendFor({ request: async () => ({}) }), access);
    const gateway = source.createGateway({ get: () => source.initial, update: () => undefined });
    for (const name of NEVER_IMPLEMENTED) expect(gateway[name], name).toBeUndefined();
    expect(source.refusal?.('createInvite')).toEqual({ code: 'WRITE_METHOD_UNVERIFIED', source: 'org.invite' });
    expect(source.refusal?.('createOrg')).toBeNull();
    expect(orgMethodRefusal(undefined, 'createInvite')).toBeNull();
  });

  it('a refresh refused before dispatch sends nothing and leaves the snapshot untouched', async () => {
    const requests: string[] = [];
    const access = () => ({ available: false as const, code: 'METHOD_NOT_FOUND' });
    const source = createOrgLiveSource(
      orgBackendFor({ request: async (method) => { requests.push(method); return {}; } }),
      access,
    );
    let snapshot = source.initial;
    const gateway = source.createGateway({ get: () => snapshot, update: (next) => { snapshot = next(snapshot); } });
    await expect(gateway.refresh(null)).resolves.toEqual({
      kind: 'unavailable',
      refusal: { code: 'METHOD_NOT_FOUND', source: 'org.list' },
    });
    expect(requests).toEqual([]);
    expect(snapshot).toBe(source.initial);
  });

  it('no 组织 entry when the catalog refuses org.list', () => {
    const connection = createBackendConnection({ invoke: async () => ({}) as never }, {
      interfaceVersion: 1, driver: 'contract-mock', phase: 'ready', generation: 'g1', catalogDigest: 'sha256:c',
      methods: [{ name: 'org.create', callable: true, state: 'available', mutates: true }],
    });
    const capabilities = {
      ...createConnectedGuiCapabilities(connection),
      account: authenticatedTestActions(),
    };
    expect(capabilities.orgSource).toBeUndefined();
    render(<App capabilities={capabilities} />);
    expect(screen.queryByRole('button', { name: '组织' })).toBeNull();
  });
});

describe('the first read of the organization list', () => {
  it('refused before dispatch: no 组织 entry, no loading text, no toast', async () => {
    const { capabilities, calls } = formalApp([], () => new TransportError(
      'configuration', 'METHOD_NOT_FOUND', 'unexpected', diagnostics('org.list', 'not-dispatched'),
    ));
    render(<App capabilities={capabilities} />);

    await waitFor(() => expect(calls).toContain('org.list'));
    await waitFor(() => expect(screen.queryByRole('button', { name: '组织' })).toBeNull());
    expect(document.body).not.toHaveTextContent('正在读取组织列表');
    expect(document.querySelectorAll('.toast-host .toast')).toHaveLength(0);
  });

  it('dispatched and failed: the page says so and offers 重新读取', async () => {
    const { capabilities } = formalApp([], () => new HttpError(
      'INTERNAL', 'server error', 500, diagnostics('org.list', 'dispatched'),
    ));
    render(<App capabilities={capabilities} initialPage="org" />);

    expect(await screen.findByText('组织读取失败')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重新读取' })).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('正在读取组织列表');
  });
});

describe('controls follow the source: absent when the action is not implemented, present when it is', () => {
  it('the Agent block of the Agent page renders only the blocks that have controls or data', async () => {
    const { user } = renderPreview(previewSource('owner', { strip: true }));
    await openRail(user, 'Agent');
    await user.click(screen.getByLabelText('组织'));
    await user.click(screen.getByRole('option', { name: '全部' }));
    await user.click(screen.getByTestId('contact-agent-ops'));
    await user.click(screen.getByRole('tab', { name: '所属组织' }));
    expect(screen.getByRole('button', { name: '加入组织' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '迁移到组织内的机器' })).toBeNull();
    expect(screen.queryByRole('heading', { name: '迁移' })).toBeNull();
  });
});

describe('the workspace renders nothing without a source', () => {
  it('OrgWorkspace under UNWIRED_SOURCE is empty and the gateway answers without text', async () => {
    const { container } = render(
      <OrgDomainProvider source={UNWIRED_SOURCE}>
        <OrgWorkspace dispatch={vi.fn()} />
      </OrgDomainProvider>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe('links to other destinations render only when the target is available', () => {
  function renderWorkspace(hidden: readonly ('contacts' | 'chat' | 'org')[]) {
    const user = userEvent.setup();
    render(
      <OrgDomainProvider source={previewSource('owner')}>
        <PageAvailabilityProvider hiddenPages={new Set(hidden)}>
          <OrgWorkspace dispatch={vi.fn()} />
        </PageAvailabilityProvider>
      </OrgDomainProvider>,
    );
    return user;
  }

  it('overview and members: unavailable destinations hide their links', async () => {
    const hiddenUser = renderWorkspace(['contacts', 'chat']);
    expect(screen.queryByRole('button', { name: '在此组织新建 Agent' })).toBeNull();
    await openOrgTab(hiddenUser, '成员');
    expect(screen.queryByRole('button', { name: '在此组织新建' })).toBeNull();
    await hiddenUser.click(screen.getByRole('button', { name: '查看成员陈墨' }));
    expect(screen.queryByRole('button', { name: '发消息' })).toBeNull();
    expect(screen.queryByRole('button', { name: '在 Agent 页打开' })).toBeNull();
  });

  it('the same screens keep communication links when the targets are available', async () => {
    const user = renderWorkspace([]);
    expect(screen.queryByRole('button', { name: '在此组织新建 Agent' })).toBeNull();
    await openOrgTab(user, '成员');
    expect(screen.queryByRole('button', { name: '在此组织新建' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '查看成员陈墨' }));
    expect(screen.getByRole('button', { name: '发消息' })).toBeInTheDocument();
  });

  it('start-page reminder cards need the 组织 destination', () => {
    render(
      <OrgDomainProvider source={previewSource('invites')}>
        <PageAvailabilityProvider hiddenPages={new Set(['org'])}>
          <OrgReminderProbe />
        </PageAvailabilityProvider>
      </OrgDomainProvider>,
    );
    expect(screen.queryByRole('button', { name: '查看邀请' })).toBeNull();
  });
});

function OrgReminderProbe() {
  return <OrgReminderCards dispatch={vi.fn()} />;
}

describe('rewritten org strings', () => {
  it('the member invite line is the product rule, without a reason', async () => {
    const { user } = renderPreview(previewSource('member'), 'member');
    await openRail(user, '组织');
    await user.click(await screen.findByRole('tab', { name: '邀请' }));
    expect(screen.getByText('只有所有者可以邀请成员')).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('暂不支持');
  });
});

describe('a refusal is decided before anything opens', () => {
  it('createInvite unavailable at dispatch: one toast named after the control, the form stays', async () => {
    const { user } = renderPreview(previewSource('owner', { override: { createInvite: unavailable } }));
    await openRail(user, '组织');
    await user.click(await screen.findByRole('button', { name: '邀请成员' }));
    await user.click(screen.getByRole('button', { name: '生成邀请链接' }));
    const dialog = await screen.findByRole('dialog', { name: /^邀请成员加入/ });
    await user.type(within(dialog).getByRole('textbox', { name: '对方账号' }), 'user:new');
    await user.click(within(dialog).getByRole('button', { name: '生成邀请链接' }));

    await waitFor(() => expectUnavailableToast('生成邀请链接暂不可用。'));
    expect(within(dialog).getByRole('textbox', { name: '对方账号' })).toHaveValue('user:new');
    expect(screen.queryByRole('dialog', { name: '邀请链接已生成' })).toBeNull();
  });

  it('createInvite refused by the catalog: no invite control, no tab, no dialog and no toast', async () => {
    const { user } = renderPreview(previewSource('owner', {
      refusal: (method) => method === 'createInvite' ? { code: 'METHOD_NOT_FOUND', source: 'catalog.createInvite' } : null,
    }));
    await openRail(user, '组织');
    await screen.findByRole('tablist', { name: '组织页签' });
    expect(screen.queryByRole('button', { name: '邀请成员' })).toBeNull();
    expect(screen.queryByRole('tab', { name: '邀请' })).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.querySelectorAll('.toast-host .toast')).toHaveLength(0);
  });
});
