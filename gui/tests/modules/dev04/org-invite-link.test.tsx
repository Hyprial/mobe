/**
 * Decision record (dev-invite-link, 2026-12-09):
 * - Covers recipient-free one-time org.invite({ org }) link generation, inline
 *   display, expiry + one-time notice, clipboard copy & copy failure, separate
 *   failure vs unknown rendering, secret non-leakage & clearing on org switch
 *   and unmount, org.join MEMBER_CONFLICT handling, and removal of received
 *   invites / claimInvite.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  DomainError,
  TransportError,
  type DispatchState,
  type RequestDiagnostics,
} from '../../../src/client';
import { FixtureApp } from '../../../src/dev/FixtureApp';
import { createFixtureGateway } from '../../../src/dev/org/fixture-gateway';
import { ORG_DEV_SCENARIOS } from '../../../src/dev/org/scenarios';
import { ownerSnapshot } from '../../../src/dev/org/fixture-data';
import { ORG_COPY } from '../../../src/features/org/impl/domain/copy';
import { OrgDomainProvider } from '../../../src/features/org/impl/domain/context';
import { createUnwiredGateway } from '../../../src/features/org/impl/domain/unwired';
import {
  ORG_RESULT_INVALID,
  OrgResultShapeError,
} from '../../../src/features/org/impl/api/org-request-api';
import {
  createOrgLiveSourceForPort,
  createOrgRequestApiForPort,
} from '../../support/org-backend';
import { openOrgTab, openRail, stubRadixPointerApis } from './org-render';

beforeAll(stubRadixPointerApis);

const DIAGNOSTICS: RequestDiagnostics = {
  method: 'org.invite',
  requestId: null,
  status: null,
  dispatch: 'unknown',
  catalogDigest: null,
  attempts: 1,
  startedAt: 0,
  durationMs: 1,
};

function diagnostics(dispatch: DispatchState, method = 'org.invite'): RequestDiagnostics {
  return { ...DIAGNOSTICS, method, dispatch };
}

function fakePort(result: (method: string, params: Record<string, unknown>) => unknown) {
  const calls: { method: string; params: Record<string, unknown> }[] = [];
  return {
    calls,
    async request(method: string, params: Record<string, unknown>) {
      calls.push({ method, params });
      return result(method, params);
    },
  };
}

function callsFor(port: ReturnType<typeof fakePort>, method: string) {
  return port.calls.filter((call) => call.method === method);
}

const V3_INVITE_RESULT = {
  org: 'group-mobe-dev',
  spaceId: 'space-mobe-dev',
  aclSpaceId: 'space-mobe-dev-acl',
  link: 'mobe://join#v3.example-payload',
  deepLink: 'mobe://join#v3.example-payload',
  command: "mobe org join 'mobe://join#v3.example-payload'",
  invite: 'mobe-invite:v3:example-payload',
  expiresAt: '2026-11-02T10:30:00Z',
};

const LIST_TWO_OWNED_ORGS = {
  orgs: [
    {
      org: 'group-mobe-dev',
      spaceId: 'space-mobe-dev',
      role: 'owner',
      devices: 2,
      state: 'active',
      authorityDevice: true,
    },
    {
      org: 'group-acme-lab',
      spaceId: 'space-acme-lab',
      role: 'owner',
      devices: 1,
      state: 'active',
      authorityDevice: true,
    },
  ],
  leftOrgs: [],
};

const LIST_EMPTY = { orgs: [], leftOrgs: [] };

function localClock(iso: string): string {
  const when = new Date(iso);
  const pad = (value: number) => String(value).padStart(2, '0');
  const time = `${pad(when.getHours())}:${pad(when.getMinutes())}`;
  const now = new Date();
  const sameDay = (a: Date, b: Date) =>
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate();
  if (sameDay(when, now)) return time;
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  if (sameDay(when, tomorrow)) return `次日 ${time}`;
  return `${pad(when.getMonth() + 1)}-${pad(when.getDate())} ${time}`;
}

function renderLive(port: ReturnType<typeof fakePort>) {
  const source = createOrgLiveSourceForPort(port);
  const user = userEvent.setup();
  const view = render(
    <OrgDomainProvider source={source}>
      <FixtureApp dataMode="fixture" firstRunMode="complete" />
    </OrgDomainProvider>,
  );
  return { user, source, view };
}

describe('recipient-free one-time invite link (v3 contract)', () => {
  it('calls org.invite with { org } only and accepts P1 v3 response without user/member/aclMember', async () => {
    const port = fakePort(() => V3_INVITE_RESULT);
    const api = createOrgRequestApiForPort(port) as unknown as {
      invite(org: string): Promise<{ link: string; joinCommand: string; expiresAt: string }>;
    };
    const result = await api.invite('group-mobe-dev');
    expect(port.calls).toEqual([
      { method: 'org.invite', params: { org: 'group-mobe-dev' } },
    ]);
    expect(result).toEqual({
      link: V3_INVITE_RESULT.link,
      joinCommand: V3_INVITE_RESULT.command,
      expiresAt: localClock(V3_INVITE_RESULT.expiresAt),
    });
  });

  it('removes member account input, generates inline link with expiry & one-time hint, copies link without leaking secret', async () => {
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {});
    const infoSpy = vi.spyOn(console, 'info').mockImplementation(() => {});
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const port = fakePort((method) => {
      if (method === 'org.invite') return V3_INVITE_RESULT;
      return LIST_TWO_OWNED_ORGS;
    });
    const href = window.location.href;
    const { user } = renderLive(port);
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);
    try {
      await openRail(user, '组织');
      expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
      await openOrgTab(user, '邀请');

      expect(screen.queryByLabelText(/成员账号/)).toBeNull();
      expect(screen.queryByRole('tab', { name: /^我收到的邀请/ })).toBeNull();

      const generateBtn = screen.getByRole('button', { name: '生成邀请链接' });
      await user.click(generateBtn);

      expect(callsFor(port, 'org.invite')).toEqual([
        { method: 'org.invite', params: { org: 'group-mobe-dev' } },
      ]);

      expect(await screen.findByText(V3_INVITE_RESULT.link)).toBeInTheDocument();
      expect(screen.queryByRole('dialog')).toBeNull();
      const expectedClock = localClock(V3_INVITE_RESULT.expiresAt);
      expect(
        screen.getByText(new RegExp(`1 小时内有效，只能使用一次.*${expectedClock}`)),
      ).toBeInTheDocument();

      const copyBtn = screen.getByRole('button', { name: '复制' });
      await user.click(copyBtn);
      expect(writeText).toHaveBeenCalledWith(V3_INVITE_RESULT.link);
      expect(await screen.findByText(/已复制/)).toBeInTheDocument();

      expect(window.location.href).toBe(href);
      expect(window.localStorage.length).toBe(0);
      expect(window.sessionStorage.length).toBe(0);
      const toastText = document.querySelector('.toast-host')?.textContent ?? '';
      expect(toastText).not.toContain(V3_INVITE_RESULT.link);
      for (const spy of [logSpy, infoSpy, warnSpy, errorSpy]) {
        const joined = spy.mock.calls.flat().map(String).join(' ');
        expect(joined).not.toContain(V3_INVITE_RESULT.link);
      }
    } finally {
      logSpy.mockRestore();
      infoSpy.mockRestore();
      warnSpy.mockRestore();
      errorSpy.mockRestore();
      writeText.mockRestore();
    }
  });

  it('shows an explicit alert when clipboard copy fails', async () => {
    const port = fakePort((method) => {
      if (method === 'org.invite') return V3_INVITE_RESULT;
      return LIST_TWO_OWNED_ORGS;
    });
    const { user } = renderLive(port);
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('clipboard denied'));
    try {
      await openRail(user, '组织');
      expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
      await openOrgTab(user, '邀请');
      await user.click(screen.getByRole('button', { name: '生成邀请链接' }));
      expect(await screen.findByText(V3_INVITE_RESULT.link)).toBeInTheDocument();

      await user.click(screen.getByRole('button', { name: '复制' }));
      const alert = await screen.findByRole('alert');
      expect(alert).toHaveTextContent(ORG_COPY.copyFailed);
    } finally {
      writeText.mockRestore();
    }
  });

  it('shows failure as danger alert and unknown outcome as warning status without faking success', async () => {
    const failPort = fakePort((method) => {
      if (method === 'org.invite') {
        throw new DomainError(
          'AUTHORITY_REQUIRED',
          'only the tailnet authority may mint an invite',
          null,
          diagnostics('dispatched', 'org.invite'),
        );
      }
      return LIST_TWO_OWNED_ORGS;
    });
    const first = renderLive(failPort);
    await openRail(first.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(first.user, '邀请');
    await first.user.click(screen.getByRole('button', { name: '生成邀请链接' }));

    const failAlert = await screen.findByRole('alert');
    expect(failAlert).toHaveTextContent('邀请链接未生成：只有组织的管理设备能生成邀请。');
    expect(screen.queryByText(V3_INVITE_RESULT.link)).toBeNull();
    first.view.unmount();

    const unknownPort = fakePort((method) => {
      if (method === 'org.invite') {
        throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.invite'));
      }
      return LIST_TWO_OWNED_ORGS;
    });
    const second = renderLive(unknownPort);
    await openRail(second.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(second.user, '邀请');
    await second.user.click(screen.getByRole('button', { name: '生成邀请链接' }));

    const unknownNotice = await screen.findByText(ORG_COPY.inviteUnknown);
    expect(unknownNotice.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(V3_INVITE_RESULT.link)).toBeNull();
    expect(callsFor(unknownPort, 'org.invite')).toHaveLength(1);
  });

  it('clears generated invite link when switching org or unmounting the section', async () => {
    const port = fakePort((method) => {
      if (method === 'org.invite') return V3_INVITE_RESULT;
      return LIST_TWO_OWNED_ORGS;
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(user, '邀请');
    await user.click(screen.getByRole('button', { name: '生成邀请链接' }));
    expect(await screen.findByText(V3_INVITE_RESULT.link)).toBeInTheDocument();

    await user.click(screen.getByLabelText('查看组织'));
    await user.click(screen.getByRole('option', { name: 'acme-lab' }));
    expect(screen.getByRole('heading', { name: 'acme-lab' })).toBeInTheDocument();
    expect(screen.queryByText(V3_INVITE_RESULT.link)).toBeNull();

    await user.click(screen.getByRole('button', { name: '生成邀请链接' }));
    expect(await screen.findByText(V3_INVITE_RESULT.link)).toBeInTheDocument();

    await openOrgTab(user, '概览');
    await openOrgTab(user, '邀请');
    expect(screen.queryByText(V3_INVITE_RESULT.link)).toBeNull();
  });

  it('discards an in-flight invite response if the user switches org before it settles', async () => {
    let resolveInvite!: (value: unknown) => void;
    const pendingInvite = new Promise((resolve) => {
      resolveInvite = resolve;
    });
    const port = fakePort((method) => {
      if (method === 'org.invite') return pendingInvite;
      return LIST_TWO_OWNED_ORGS;
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(user, '邀请');
    await user.click(screen.getByRole('button', { name: '生成邀请链接' }));

    await user.click(screen.getByLabelText('查看组织'));
    await user.click(screen.getByRole('option', { name: 'acme-lab' }));
    expect(screen.getByRole('heading', { name: 'acme-lab' })).toBeInTheDocument();

    resolveInvite(V3_INVITE_RESULT);
    await waitFor(() => expect(callsFor(port, 'org.invite')).toHaveLength(1));
    expect(screen.queryByText(V3_INVITE_RESULT.link)).toBeNull();
  });

  it('maps org.join MEMBER_CONFLICT to a readable alert without retry or joined state', async () => {
    const port = fakePort((method) => {
      if (method === 'org.join') {
        throw new DomainError(
          'MEMBER_CONFLICT',
          'the claimed user already belongs to the organization',
          null,
          diagnostics('dispatched', 'org.join'),
        );
      }
      return LIST_EMPTY;
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByText(ORG_COPY.noOrgsTitle)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: ORG_COPY.joinByLink }));
    const link = screen.getByLabelText(/^邀请链接/, { selector: 'input' });
    await user.type(link, 'mobe://join#v3.already-member');
    await user.click(screen.getByRole('button', { name: ORG_COPY.join }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('加入未完成：当前账号已是该组织成员');
    expect(within(alert).queryByRole('button', { name: '重试' })).toBeNull();
    expect(link).toHaveValue('');
    expect(screen.queryByText(/^已加入/)).toBeNull();
  });

  it('exposes no claimInvite or received-invites entries in OrgSwitcher or gateways', async () => {
    const unwired = createUnwiredGateway() as unknown as Record<string, unknown>;
    expect('claimInvite' in unwired).toBe(false);

    let snap = ownerSnapshot();
    const fixtureGateway = createFixtureGateway(
      { get: () => snap, update: (fn) => { snap = fn(snap); } },
      { latencyMs: 0 },
    ) as unknown as Record<string, unknown>;
    expect('claimInvite' in fixtureGateway).toBe(false);
    expect('receivedInvites' in (snap as unknown as Record<string, unknown>)).toBe(false);
    expect(ORG_DEV_SCENARIOS.some((s) => (s.value as string) === 'invites')).toBe(false);

    const port = fakePort(() => LIST_TWO_OWNED_ORGS);
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^组织切换器：/ }));
    expect(screen.queryByRole('menuitem', { name: /待处理邀请/ })).toBeNull();
  });

  it('ignores a stale clipboard copy resolution after regenerating a new invite link', async () => {
    let inviteCount = 0;
    const port = fakePort((method) => {
      if (method === 'org.invite') {
        inviteCount += 1;
        const link = `mobe://join#v3.link-${inviteCount}`;
        return {
          ...V3_INVITE_RESULT,
          link,
          deepLink: link,
          command: `mobe org join '${link}'`,
        };
      }
      return LIST_TWO_OWNED_ORGS;
    });
    const { user } = renderLive(port);
    let resolveFirstCopy!: () => void;
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockImplementationOnce(
      () => new Promise<void>((resolve) => {
        resolveFirstCopy = resolve;
      }),
    );
    try {
      await openRail(user, '组织');
      expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
      await openOrgTab(user, '邀请');

      await user.click(screen.getByRole('button', { name: '生成邀请链接' }));
      expect(await screen.findByText('mobe://join#v3.link-1')).toBeInTheDocument();

      await user.click(screen.getByRole('button', { name: '复制' }));
      expect(writeText).toHaveBeenCalledWith('mobe://join#v3.link-1');

      await user.click(screen.getByRole('button', { name: '生成邀请链接' }));
      expect(await screen.findByText('mobe://join#v3.link-2')).toBeInTheDocument();

      await act(async () => {
        resolveFirstCopy();
        await Promise.resolve();
      });
      expect(screen.queryByText(/已复制/)).toBeNull();
    } finally {
      writeText.mockRestore();
    }
  });

  it('formats same-day, next-day, and other-day local expiry and rejects non-RFC3339 expiresAt', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date(2026, 11, 9, 23, 30, 0));
      const sameDayIso = new Date(2026, 11, 9, 23, 55, 0).toISOString();
      const nextDayIso = new Date(2026, 11, 10, 0, 30, 0).toISOString();
      const otherDayIso = new Date(2026, 11, 12, 9, 15, 0).toISOString();

      const sameDay = await createOrgRequestApiForPort(
        fakePort(() => ({ ...V3_INVITE_RESULT, expiresAt: sameDayIso })),
      ).invite('group-mobe-dev');
      expect(sameDay.expiresAt).toBe('23:55');

      const nextDay = await createOrgRequestApiForPort(
        fakePort(() => ({ ...V3_INVITE_RESULT, expiresAt: nextDayIso })),
      ).invite('group-mobe-dev');
      expect(nextDay.expiresAt).toBe('次日 00:30');

      const otherDay = await createOrgRequestApiForPort(
        fakePort(() => ({ ...V3_INVITE_RESULT, expiresAt: otherDayIso })),
      ).invite('group-mobe-dev');
      expect(otherDay.expiresAt).toBe('12-12 09:15');
    } finally {
      vi.useRealTimers();
    }

    for (const badExpiry of [
      '2026-11-02',
      '12345',
      '2026-11-02T10:30:00',
      '2026-11-02 10:30:00Z',
      '2026-02-30T10:30:00Z',
      'not-a-time',
    ]) {
      const err = await createOrgRequestApiForPort(
        fakePort(() => ({ ...V3_INVITE_RESULT, expiresAt: badExpiry })),
      )
        .invite('group-mobe-dev')
        .then(
          () => null,
          (caught: unknown) => caught,
        );
      expect(err, badExpiry).toBeInstanceOf(OrgResultShapeError);
      expect(err, badExpiry).toMatchObject({ code: ORG_RESULT_INVALID, dispatch: 'unknown' });
    }
  });

  it('maps ORG_CELL_UNBOUND, ORG_ALREADY_DELETED, and ORG_ACTOR_TIMEOUT invite errors to Chinese copy', async () => {
    const cases = [
      ['ORG_CELL_UNBOUND', 'legacy org without an org cell', /旧组织未绑定组织单元/],
      ['ORG_ALREADY_DELETED', 'the org is already deleted on this home', /组织已在本机删除/],
      ['ORG_ACTOR_TIMEOUT', 'The organization actor did not finish within the wait budget.', /超时/],
    ] as const;
    for (const [code, rawMessage, expectedPattern] of cases) {
      const port = fakePort(() => {
        throw new DomainError(code, rawMessage, null, diagnostics('dispatched', 'org.invite'));
      });
      const source = createOrgLiveSourceForPort(port);
      let snap = source.initial;
      const gateway = source.createGateway({
        get: () => snap,
        update: (next) => {
          snap = next(snap);
        },
      });
      const outcome = await gateway.createInvite('group-mobe-dev');
      expect(outcome).toMatchObject({ kind: 'failed', code });
      if (outcome.kind === 'failed') {
        expect(outcome.message).toMatch(expectedPattern);
        expect(outcome.message).not.toBe(rawMessage);
      }
    }
  });
});
