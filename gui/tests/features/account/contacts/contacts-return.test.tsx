import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { AgentsApi } from '../../../../src/features/agents';
import { authenticatedTestActions } from '../../../support/demo-baseline';
import { harnessRoute, harnessShell, harnessViewedOrg, orgList, renderOrgShell, sidebar } from '../../../support/org/shell-harness';
import { backend, selfMember } from './contacts-harness';

async function selectOrg(name: string) {
  fireEvent.click(await within(sidebar()).findByRole('button', { name: '当前组织，点击切换' }));
  const menu = await screen.findByRole('group', { name: '切换组织' });
  fireEvent.click(within(menu).getByRole('button', { name }));
  await waitFor(() => expect(menu).not.toBeInTheDocument());
}

function roster(spaceId: unknown, user: string) {
  return { members: [
    selfMember(spaceId),
    { space_id: spaceId, user: `user:${user}`, mode: 'ro', added_by: 'user:me', added_at: '2' },
  ] };
}

async function openContacts(read: (spaceId: unknown) => unknown) {
  const orgs = ['group-acme', 'group-lab'];
  const port = backend({
    'org.list': () => orgList(orgs.map(org => ({ org, role: 'owner', current: org === 'group-acme' }))),
    'orgfs.spaces': () => ({
      spaces: orgs.map(org => ({ space_id: `space-${org}`, name: org, owner: 'user:me', created_at: '1' })),
    }),
    'orgfs.members': (_, { spaceId }) => read(spaceId),
  });
  await renderOrgShell(port, { capabilities: {
    agents: { list: async () => [] } as AgentsApi,
    account: { ...authenticatedTestActions(), getAccountState: async () => ({
      account: { status: 'authenticated', owner: 'me' }, device: { status: 'ready' },
    }) },
  } });
  act(() => harnessShell().navigate({ page: 'contacts' }));
  expect(harnessRoute()?.page).toBe('contacts');
  expect(document.querySelector('[data-page="contacts"]')).not.toBeNull();
  await screen.findByText('sun');
}

it.each(['switch', 'navigate'])('reads the roster again on returning to contacts via %s', async path => {
  let member = 'sun';
  let visitor = 'lin';
  const reads: unknown[] = [];
  await openContacts(spaceId => {
    reads.push(spaceId);
    return roster(spaceId, spaceId === 'space-group-lab' ? visitor : member);
  });
  if (path === 'switch') {
    await selectOrg('lab');
    await screen.findByText('lin');
    expect(harnessViewedOrg()).toBe('group-lab');
  } else {
    act(() => harnessShell().navigate({ page: 'feed' }));
    await screen.findByRole('heading', { name: '探针页' });
  }
  expect(screen.queryByText('sun')).toBeNull();
  member = 'zhou';
  const before = reads.length;
  if (path === 'switch') await selectOrg('acme');
  else act(() => harnessShell().navigate({ page: 'contacts' }));
  expect(harnessRoute()?.page).toBe('contacts');
  expect(document.querySelector('[data-page="contacts"]')).not.toBeNull();
  expect(await screen.findByText('zhou')).toBeVisible();
  expect(screen.queryByText('sun')).toBeNull();
  expect(screen.queryByText('lin')).toBeNull();
  expect(reads.slice(before).every(id => id === 'space-group-acme')).toBe(true);
  expect(reads.length).toBeGreaterThan(before);
  if (path === 'switch') {
    visitor = 'wang';
    await selectOrg('lab');
    expect(await screen.findByText('wang')).toBeVisible();
    expect(screen.queryByText('lin')).toBeNull();
  }
});

it('keeps the newer contacts when an old roster arrives after switching away and back', async () => {
  let release!: () => void;
  const delay = new Promise<void>(resolve => { release = resolve; });
  const delivered: string[] = [];
  let pending = false;
  let visitor = 'lin';
  await openContacts(async spaceId => {
    if (spaceId !== 'space-group-lab') return roster(spaceId, 'sun');
    const member = visitor;
    if (harnessViewedOrg() === 'group-lab') {
      if (member === 'lin') {
        pending = true;
        await delay;
      }
      delivered.push(member);
    }
    return roster(spaceId, member);
  });

  await selectOrg('lab');
  await waitFor(() => expect(pending).toBe(true));
  await selectOrg('acme');
  expect(await screen.findByText('sun')).toBeVisible();
  visitor = 'wang';
  await selectOrg('lab');
  expect(await screen.findByText('wang')).toBeVisible();
  expect(delivered).toEqual(['wang']);

  await act(async () => { release(); });
  expect(delivered).toEqual(['wang', 'lin']);
  expect(harnessViewedOrg()).toBe('group-lab');
  expect(harnessRoute()?.page).toBe('contacts');
  expect(screen.getByText('wang')).toBeVisible();
  expect(screen.queryByText('lin')).toBeNull();
  expect(screen.queryByText('sun')).toBeNull();
});
