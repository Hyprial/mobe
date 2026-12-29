/**
 * Decision record (#1478, 2026-12-24): the devices popover offers 「连接手机」 on a computer.
 * - Driven through the whole App over Contract Mock: the popover unmounts its content at the first press outside
 *   it, so only the real shell shows that the dialog survives a press inside itself.
 * - Keyboard only: the entry is reached by Tab, opened by Enter, and Escape returns focus to the device button.
 * - The phone is told apart by its host-link port with the pairing port present in both cases, so the absence
 *   does not come from a refused method.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { App } from '../../src/App';
import { deviceModule } from '../../src/app/routes/device';
import type { RouteContext } from '../../src/app/routes/types';
import { connectContractMock } from '../../src/dev/contract-mock';
import { createHostLinkStore } from '../../src/features/settings';
import { renderWithNotifications } from '../support/notify-harness';

async function mountApp(refused?: string, opaque?: string) {
  const { connection } = await connectContractMock({ scenario: 'success', cases: {
    'user.device.list': 'three-devices', 'mobile.pair.status': 'no-phones', 'mobile.pair.create': 'created',
  } });
  if (opaque) {
    const { onboarding } = connection.client;
    const status = onboarding.status.bind(onboarding);
    vi.spyOn(onboarding, 'status').mockImplementation(async params => ({
      ...await status(params), owner: opaque, username: null,
    }));
  }
  const { pair } = connection.client.mobile;
  const create = pair.create.bind(pair);
  vi.spyOn(pair, 'create').mockImplementationOnce(async (params) => {
    const created = await create(params);
    const { pairingId, targetHost, generation, expiresAtMs } = created;
    vi.spyOn(pair, 'status').mockResolvedValue({
      targetHost, generation, bindings: [], pending: {
        status: 'PENDING_CONFIRM', targetHost, pairingId, expiresAtMs,
        clientPublic: null, installationName: null, requestId: null,
      },
    });
    return created;
  });
  const methodAccess: typeof connection.methodAccess = (method) => method === refused
    ? { available: false, code: 'METHOD_NOT_FOUND' } : connection.methodAccess(method);
  render(<App backend={{ status: 'connected', connection: { ...connection, methodAccess } }} />);
  return screen.findByRole('button', { name: /^设备(?:：|$)/ });
}

describe('连接手机 in the devices popover', () => {
  it('opens the pairing dialog by keyboard, keeps it through a press inside, and returns focus', async () => {
    const user = userEvent.setup();
    const trigger = await mountApp();
    trigger.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('list', { name: '设备列表' });
    const entry = screen.getByRole('button', { name: '连接手机' });
    for (let step = 0; step < 12 && document.activeElement !== entry; step += 1) await user.tab();
    expect(entry).toHaveFocus();
    await user.keyboard('{Enter}');
    const dialog = await screen.findByRole('dialog', { name: '连接手机' });
    expect(await within(dialog).findByText(/电脑「studio」 · 账号「(?!暂无法核对).+」/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: '配对手机' }));
    expect(await within(dialog).findByRole('img', { name: /二维码/ })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '连接手机' })).toBeNull());
    expect(trigger).toHaveFocus();
  });

  it('does not display the internal account id when no readable name is available', async () => {
    const user = userEvent.setup();
    const id = 'user:u.ou_0123456789abcdef';
    await user.click(await mountApp(undefined, id));
    await user.click(await screen.findByRole('button', { name: '连接手机' }));
    const dialog = await screen.findByRole('dialog', { name: '连接手机' });
    expect(await within(dialog).findByText('电脑「studio」 · 账号「暂无法核对」')).toBeInTheDocument();
    expect(dialog).not.toHaveTextContent(id);
  });

  it('is absent when the catalog refuses the pairing methods', async () => {
    const user = userEvent.setup();
    await user.click(await mountApp('mobile.pair.status'));
    await screen.findByRole('list', { name: '设备列表' });
    expect(screen.queryByRole('button', { name: '连接手机' })).toBeNull();
  });

  it('is offered on a computer and not on a phone with the same pairing port', () => {
    const openPopover = vi.fn();
    const hostLink = createHostLinkStore(() => ({ switchTo: vi.fn(), addComputer: vi.fn(), disconnect: vi.fn() }));
    const popover = (name: 'devices' | 'mobile-pairing', capabilities: object) => {
      const slot = deviceModule.popovers?.[name];
      if (!slot || typeof slot === 'function') throw new Error(`${name} has no gated popover`);
      return slot.render({
        shell: { openPopover, closePopover: vi.fn(), navigate: vi.fn() }, capabilities, authenticated: true,
        ports: { device: {}, mobilePairing: { create: vi.fn(), status: vi.fn(async () => ({ bindings: [], pending: null })) } },
        canCall: () => true, route: { page: 'device' },
      } as unknown as RouteContext<never>);
    };
    const computer = renderWithNotifications(<>{popover('devices', {})}</>);
    screen.getByRole('button', { name: '连接手机' }).click();
    expect(openPopover).toHaveBeenCalledWith('mobile-pairing');
    computer.unmount();
    renderWithNotifications(<>{popover('devices', { hostLink })}{popover('mobile-pairing', { hostLink })}</>);
    expect(screen.queryByRole('button', { name: '连接手机' })).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
