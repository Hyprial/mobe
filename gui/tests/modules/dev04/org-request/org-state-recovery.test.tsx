import { act, screen, waitFor } from '@testing-library/react';
import { DomainError, TransportError } from '../../../../src/client';
import { createOrgLiveSourceForPort } from '../../../support/org-backend';
import { stubRadixPointerApis } from '../org-render';
import {
  LIST_EMPTY, LIST_OWNER_AND_MEMBER, SAMPLE_ADDRESS_RESULT, SAMPLE_ORG_ID, callsFor,
  diagnostics, fakePort, networkResult, openManage, renderLive,
} from './helpers';

beforeAll(stubRadixPointerApis);

const org = 'group-mobe-dev';
const toggle = () => screen.getByRole('switch', { name: /接受申请/ });
const address = () => screen.getByRole('button', { name: '显示组织地址' });

function missingReply(method: string) {
  return new TransportError('timeout', 'REQUEST_TIMEOUT', 'timeout', diagnostics('unknown', method));
}

function session(port: ReturnType<typeof fakePort>) {
  const source = createOrgLiveSourceForPort(port);
  let snapshot = source.initial;
  const gateway = source.createGateway({
    get: () => snapshot,
    update: (next) => { snapshot = next(snapshot); },
  });
  return { gateway, current: () => snapshot };
}

it('reads the list after an uncertain create without repeating the write or claiming publication', async () => {
  let created = false;
  const port = fakePort((method) => {
    if (method === 'org.list') return created ? LIST_OWNER_AND_MEMBER : LIST_EMPTY;
    if (method === 'org.create') {
      created = true;
      throw missingReply(method);
    }
    return {};
  });
  const { gateway, current } = session(port);
  await gateway.refresh(null);
  expect(await gateway.createOrg('mobe-dev', undefined, SAMPLE_ORG_ID)).toMatchObject({
    kind: 'failed', unknown: true, message: expect.stringContaining('组织已出现在列表中'),
  });
  expect(callsFor(port, 'org.create')).toHaveLength(1);
  expect(current().orgs?.[0]?.spaceId).toBe(SAMPLE_ORG_ID);
});

it.each([true, false])('reads the current policy after a missing receipt for %s', async (accept) => {
  let actual = !accept;
  const port = fakePort((method) => {
    if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
    if (method === 'org.network') return networkResult({ [org]: actual });
    if (method === 'org.request_policy.set') {
      actual = accept;
      throw missingReply(method);
    }
    return {};
  });
  const { user } = await renderLive(port);
  openManage();
  await user.click(await screen.findByRole('switch', { name: /接受申请/ }));
  expect(await screen.findByText(/结果未知/)).toHaveTextContent(accept ? '已开启' : '已关闭');
  expect(toggle()).toHaveAttribute('aria-checked', String(accept));
  expect(callsFor(port, 'org.request_policy.set')).toHaveLength(1);
});

it('reflects a remote closure when address lookup is refused', async () => {
  const port = fakePort((method) => {
    if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
    if (method === 'org.network') return networkResult({ [org]: true });
    if (method === 'org.address') {
      throw new DomainError('ORG_REQUESTS_CLOSED', 'closed', null, diagnostics('dispatched', method));
    }
    return {};
  });
  const { user } = await renderLive(port);
  openManage();
  await user.click(address());
  expect(await screen.findByRole('alert')).toHaveTextContent('已关闭加入申请');
  expect(toggle()).toHaveAttribute('aria-checked', 'false');
  expect(callsFor(port, 'org.request_policy.set')).toHaveLength(0);
});

it.each([true, false])('invalidates a visible or in-flight address on closure, ready=%s', async (ready) => {
  let resolve!: (value: unknown) => void;
  const pending = new Promise((done) => { resolve = done; });
  const port = fakePort((method) => {
    if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
    if (method === 'org.network') return networkResult({ [org]: true });
    if (method === 'org.address') return pending;
    if (method === 'org.request_policy.set') return { org, accept: false };
    return {};
  });
  const { user } = await renderLive(port);
  openManage();
  await user.click(address());
  const result = () => document.querySelector('[data-org-address-result]');
  if (ready) {
    await act(async () => { resolve(SAMPLE_ADDRESS_RESULT); });
    await waitFor(() => expect(result()).not.toBeNull());
  }
  await user.click(toggle());
  expect(toggle()).toHaveAttribute('aria-checked', 'false');
  if (!ready) await act(async () => { resolve(SAMPLE_ADDRESS_RESULT); });
  expect(result()).toBeNull();
});

it('shows a fresh address after the issuer reports an externally reopened mailbox', async () => {
  const port = fakePort((method) => {
    if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
    if (method === 'org.network') return networkResult({ [org]: false });
    if (method === 'org.address') return SAMPLE_ADDRESS_RESULT;
    return {};
  });
  const { user } = await renderLive(port);
  openManage();
  expect(toggle()).toHaveAttribute('aria-checked', 'false');
  await user.click(address());
  expect(toggle()).toHaveAttribute('aria-checked', 'true');
  expect(screen.getByText(SAMPLE_ADDRESS_RESULT.address)).toBeInTheDocument();
  expect(callsFor(port, 'org.request_policy.set')).toHaveLength(0);
});

it('does not let a delayed address refusal roll back a newer policy write', async () => {
  let refuse!: (error: Error) => void;
  const pending = new Promise((_, reject) => { refuse = reject; });
  const port = fakePort((method) => {
    if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
    if (method === 'org.network') return networkResult({ [org]: false });
    if (method === 'org.address') return pending;
    if (method === 'org.request_policy.set') return { org, accept: true };
    return {};
  });
  const { gateway, current } = session(port);
  await gateway.refresh(null);
  const read = gateway.getOrgAddress!(org);
  await gateway.setRequestPolicy!(org, true);
  refuse(new DomainError('ORG_REQUESTS_CLOSED', 'closed', null, diagnostics('dispatched', 'org.address')));
  expect(await read).toMatchObject({ kind: 'failed' });
  expect(current().details[org].acceptRequests).toBe(true);
});

it('does not let a late empty-list check replace a successful create', async () => {
  let finish!: (result: unknown) => void;
  const slow = new Promise((resolve) => { finish = resolve; });
  let lists = 0;
  const port = fakePort((method) => {
    if (method === 'org.list') return [LIST_EMPTY, slow, LIST_OWNER_AND_MEMBER][lists++];
    return {};
  });
  const { gateway, current } = session(port);
  await gateway.refresh(null);
  const pending = gateway.refresh(null, { checkEmpty: true });
  await gateway.refresh(null);
  finish(LIST_EMPTY);
  await pending;
  await gateway.refresh(null, { checkEmpty: true });
  expect(current().orgs?.[0]?.id).toBe(org);
  expect(lists).toBe(3);
});
