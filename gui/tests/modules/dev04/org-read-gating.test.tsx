/*
 * Decision record (unavailable copy to notifications, PR 1f/F6, 2026-11-15):
 * in the formal build a detail read that the served catalog refuses is no
 * port, not a failure. The tab built only on that read is not rendered (and
 * nothing links into it): 机器 needs org.network, 成员 needs org.network or
 * orgfs.members, 文件 needs orgfs.spaces and orgfs.ls. A read that
 * was dispatched and failed keeps its text and its 刷新.
 * GUI rework P3 (2026-12-09): the new organisation page (tablist 组织页签) keeps
 * the catalog rule for 文件. 成员 and 机器 appear only when their data arrived,
 * 拓扑 is never offered (owner #19), 统计 and 设置 are no tabs, and 邀请 needs
 * org.invite. The old workspace cases left with the old page.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../../../src/App';
import { createBackendConnection } from '../../../src/app/backend';
import { createConnectedGuiCapabilities } from '../../../src/app/capabilities';
import { HttpError, type RequestDiagnostics } from '../../../src/client';
import { authenticatedTestActions } from '../../support/demo-baseline';
import { stubRadixPointerApis } from './org-render';

beforeAll(stubRadixPointerApis);

const ORG_LIST = {
  orgs: [{ org: 'group-mobe-dev',
      name: 'mobe-dev',
    spaceId: 'space-team', role: 'owner', devices: 1, state: 'active' }],
  leftOrgs: [],
};

function diagnostics(method: string): RequestDiagnostics {
  return { method, requestId: null, status: 503, dispatch: 'dispatched', catalogDigest: null, attempts: 1, startedAt: 0, durationMs: 0 };
}

function formalApp(extraMethods: readonly string[]) {
  const methods = [
    { name: 'org.list', callable: true, state: 'available', mutates: false },
    ...extraMethods.map((name) => ({ name, callable: true, state: 'available', mutates: false })),
  ] as const;
  const connection = createBackendConnection({
    async invoke<TResult>(method: string): Promise<TResult> {
      if (method === 'org.list') return ORG_LIST as TResult;
      throw new HttpError('SERVICE_UNAVAILABLE', 'read failed', 503, diagnostics(method));
    },
  }, {
    interfaceVersion: 1, driver: 'contract-mock', phase: 'ready', generation: 'g1', catalogDigest: 'sha256:c',
    methods, verifiedWrites: [],
  });
  return {
    ...createConnectedGuiCapabilities(connection),
    account: authenticatedTestActions(),
  };
}

function tabNames(): string[] {
  const tabs = screen.getByRole('tablist', { name: '组织页签' });
  return within(tabs).getAllByRole('tab').map((tab) => (tab.textContent ?? '').trim());
}

async function openFormal(extraMethods: readonly string[]) {
  const user = userEvent.setup();
  render(<App capabilities={formalApp(extraMethods)} initialPage="org" />);
  await screen.findByRole('heading', { level: 1, name: 'mobe-dev' });
  await screen.findByRole('tablist', { name: '组织页签' });
  return user;
}

describe('formal organization detail reads follow the served catalog', () => {
  it('renders no 机器, 成员, 文件 or 邀请 tab when their reads and the invite are refused', async () => {
    await openFormal([]);
    expect(tabNames()).toEqual(['概览', '子组织']);
    expect(document.body.textContent).not.toMatch(/文件列表读取失败/);
  });

  it('keeps a dispatched file-list failure as its text with a refresh control', async () => {
    const user = await openFormal(['orgfs.spaces', 'orgfs.ls', 'orgfs.read']);
    expect(tabNames()).toContain('文件');
    await user.click(screen.getByRole('tab', { name: '文件' }));
    expect((await screen.findAllByText(/文件列表读取失败/)).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: '刷新' })).toBeInTheDocument();
  });

  it('still offers 文件 when file content is refused but listing is served', async () => {
    await openFormal(['orgfs.spaces', 'orgfs.ls']);
    expect(tabNames()).toContain('文件');
  });
});
