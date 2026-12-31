import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { RouteModule } from '../../../src/app/routes';
import { ObjectOrgPill } from '../../../src/components/shell';
import type { ObjectPanelSubject } from '../../../src/state/routes';
import {
  agentTarget,
  harnessRoute,
  harnessShell,
  notServed,
  orgList,
  orgPortDouble,
  renderOrgShell,
  sidebar,
} from '../../support/org/shell-harness';

const panelModule: RouteModule = {
  id: 'agents',
  pages: {},
  panels: {
    agent: ({ subject }) => <PanelProbe subject={subject} />,
    group: ({ subject }) => <PanelProbe subject={subject} />,
    person: ({ subject }) => <PanelProbe subject={subject} />,
  },
};

function PanelProbe({ subject }: { readonly subject: ObjectPanelSubject }) {
  return (
    <section aria-label="对象面板探针">
      <ObjectOrgPill subject={subject} />
    </section>
  );
}

function directory() {
  return orgPortDouble((method) => {
    if (method === 'org.list') {
      return orgList([
        { org: 'group-acme', role: 'owner', current: true },
        { org: 'group-beta', role: 'member' },
      ]);
    }
    if (method === 'targets') {
      return {
        targets: [
          agentTarget('a.both', ['group-acme', 'group-beta']),
          agentTarget('a.alone'),
        ],
      };
    }
    return notServed(method);
  });
}

async function panelFor(subject: ObjectPanelSubject): Promise<HTMLElement> {
  await renderOrgShell(directory(), { panel: subject, extraModules: [panelModule] });
  await within(sidebar()).findByRole('button', { name: '当前组织，点击切换' });
  return screen.getByRole('region', { name: '对象面板探针' });
}

describe('the organisation route module', () => {
  it.each(['org', 'org-manage'] as const)('hides the %s page while the source is unwired', async (page) => {
    await renderOrgShell(directory(), { capabilities: { orgSource: undefined } });

    act(() => harnessShell().navigate({ page }));

    await waitFor(() => expect(harnessRoute()?.page).toBe(page));
    expect(document.querySelector('[data-shell-page]')?.getAttribute('data-shell-page')).toBe('settings');
  });

  it('does not offer management from the switcher when the page is hidden', async () => {
    await renderOrgShell(directory(), { hiddenPages: ['org-manage'] });
    fireEvent.click(await within(sidebar()).findByRole('button', { name: '当前组织，点击切换' }));
    const switcher = screen.getByRole('group', { name: '切换组织' });
    expect(within(switcher).getByRole('button', { name: 'acme' })).toBeInTheDocument();
    expect(within(switcher).queryByRole('button', { name: '管理 acme' })).toBeNull();
  });
});

describe('the object organisation pill', () => {
  it('draws nothing for an Agent when the organisation source is unwired', async () => {
    const port = directory();
    await renderOrgShell(port, {
      panel: { kind: 'agent', agentId: 'a.both' },
      extraModules: [panelModule],
      capabilities: { orgSource: undefined },
    });
    const panel = screen.getByRole('region', { name: '对象面板探针' });
    expect(within(panel).queryByRole('button')).toBeNull();
    expect(port.calls).toEqual([]);
  });

  it('closes the old panel and names the viewed organisation first when the agent is reopened', async () => {
    const subject = { kind: 'agent', agentId: 'a.both' } as const;
    const prior = await panelFor(subject);
    act(() => harnessShell().setCurrentOrgId('group-beta'));
    expect(prior).not.toBeInTheDocument();
    act(() => harnessShell().openPanel(subject));
    const panel = await screen.findByRole('region', { name: '对象面板探针' });
    const pill = await within(panel).findByRole('button', { name: '组织 beta，另有 1 个' });
    fireEvent.click(pill);

    await waitFor(() => expect(harnessRoute()).toEqual({ page: 'org', orgId: 'group-beta' }));
  });

  it('offers join or create for an agent in no organisation', async () => {
    const panel = await panelFor({ kind: 'agent', agentId: 'a.alone' });

    fireEvent.click(await within(panel).findByRole('button', { name: '加入或创建组织' }));

    expect(await screen.findByRole('dialog', { name: '加入或创建组织' })).toBeInTheDocument();
  });

  it('draws nothing for a group conversation', async () => {
    const panel = await panelFor({ kind: 'group', conversationId: 'g1' });

    expect(within(panel).queryByRole('button')).toBeNull();
  });

  it('draws nothing for a person who shares no read organisation', async () => {
    const panel = await panelFor({ kind: 'person', userId: 'nobody' });

    expect(within(panel).queryByRole('button')).toBeNull();
  });
});
