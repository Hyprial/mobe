/**
 * DEV-UI-05 behavior tests (2026-12-12): avatar editor with connected ports and declined avatar.* methods.
 * Covers authenticated availability, live shape/colour preview without fake save, useNotifyUnavailable on
 * missing upload or save, zero declined requests, and preserved permission/absent-port guards.
 */
import { useReducer } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { AppShell } from '../../../src/app/AppShell';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { createRouteRegistry } from '../../../src/app/routes';
import { agentsModule } from '../../../src/app/routes/agents';
import { HttpTransport, type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import type { MobeLook } from '../../../src/components/avatar';
import { connectContractMock } from '../../../src/dev/contract-mock/index';
import {
  AvatarPageView,
  avatarKey,
  createAvatarPorts,
  useAvatarPageController,
  type AvatarDraftAccess,
  type AvatarPageControllerInput,
} from '../../../src/features/avatar';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import type { AvatarPageSubject } from '../../../src/state/routes';
import type { AppAction, AppState } from '../../../src/state/types';

const registry = createRouteRegistry([agentsModule]);
const WORKER = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const AVATAR_METHODS = new Set([
  'avatar.list',
  'avatar.set',
  'avatar.image.read',
  'avatar.image.upload.begin',
  'avatar.image.upload.append',
  'avatar.image.upload.commit',
]);

let latest: AppState | undefined;

function Harness({ capabilities, path }: { readonly capabilities: GuiCapabilities; readonly path: readonly AppAction[] }) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => path.reduce(appReducer, createEmptyState()));
  latest = state;
  return (
    <GuiCapabilitiesProvider value={capabilities}>
      <AppShell state={state} dispatch={dispatch} registry={registry} />
    </GuiCapabilitiesProvider>
  );
}

function memoryDrafts(): AvatarDraftAccess & { readonly map: Map<string, { look: MobeLook | null; imageId: string | null }> } {
  const map = new Map<string, { look: MobeLook | null; imageId: string | null }>();
  return {
    map,
    get: (key) => map.get(key),
    set: (key, draft) => { map.set(key, draft); },
    clear: (key) => { map.delete(key); },
  };
}

function Page(props: AvatarPageControllerInput) {
  const controller = useAvatarPageController(props);
  return <AvatarPageView {...controller} />;
}

async function mountWithDeclinedAvatar(path: readonly AppAction[]) {
  const bootstrap = await connectContractMock({ scenario: 'success' });
  const baseAccess = bootstrap.connection.methodAccess;
  const methodAccess: MethodAccess = (method, params) => (
    AVATAR_METHODS.has(method)
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : baseAccess(method, params)
  );
  const connection = { ...bootstrap.connection, methodAccess };
  render(<Harness capabilities={createConnectedGuiCapabilities(connection)} path={path} />);
}

afterEach(() => vi.restoreAllMocks());

describe('DEV-UI-05 avatar route availability with unavailable methods', () => {
  const base = { capabilities: {} as never, composition: {} as never };
  const ports = { agents: {} as never, avatar: {} };
  const avatar = agentsModule.available?.avatar;

  it('allows an authenticated principal with connected ports even when avatar methods are declined', () => {
    expect(avatar?.({ ...base, authenticated: true, ports, canCall: () => false })).toBe(true);
    expect(avatar?.({ ...base, authenticated: true, ports, canCall: (m) => m === 'avatar.list' || m === 'avatar.set' })).toBe(true);
  });

  it('keeps unauthenticated principals and absent ports hidden', () => {
    expect(avatar?.({ ...base, authenticated: false, ports, canCall: () => true })).toBe(false);
    expect(avatar?.({ ...base, authenticated: true, ports: undefined, canCall: () => true })).toBe(false);
  });
});

describe('DEV-UI-05 avatar editor when avatar.* methods are declined', () => {
  it('opens for authenticated user, previews shape and colour, warns on upload and save without fake save or requests', async () => {
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    await mountWithDeclinedAvatar([{ type: 'navigate', page: 'avatar', subject: { kind: 'user' } }]);

    await screen.findByRole('heading', { name: '头像' }, { timeout: 5000 });
    expect(screen.getByText(/^当前：mobé · /)).toBeTruthy();

    fireEvent.click(await screen.findByRole('button', { name: '偏斜水滴' }, { timeout: 5000 }));
    fireEvent.click(screen.getByRole('button', { name: '琥珀' }));
    expect(screen.getByText('当前：mobé · 偏斜水滴 · 琥珀')).toBeTruthy();
    expect(screen.getByRole('button', { name: '偏斜水滴' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: '琥珀' }).getAttribute('aria-pressed')).toBe('true');

    expect(document.querySelector('input[type="file"]')).toBeNull();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '上传图片' })); });
    await waitFor(() => expect(latest?.notices).toContainEqual(expect.objectContaining({
      tone: 'warning',
      text: '上传图片暂不可用。',
      autoDismiss: true,
    })));
    expect(screen.getByText('当前：mobé · 偏斜水滴 · 琥珀')).toBeTruthy();

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    await waitFor(() => expect(latest?.notices).toContainEqual(expect.objectContaining({
      tone: 'warning',
      text: '保存头像暂不可用。',
      autoDismiss: true,
    })));
    expect(latest?.notices.map((n) => n.text)).not.toContain('头像已更新');
    expect(latest?.route).toEqual({ page: 'avatar', subject: { kind: 'user' } });

    const calledMethods = invoke.mock.calls.map(([method]) => String(method));
    expect(calledMethods.filter((method) => method.startsWith('avatar.'))).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: '返回用户设置' }));
    await waitFor(() => expect(latest?.route).toEqual({ page: 'settings' }));
  });

  it('does not write a draft or fake save for a new agent when avatar.set is unavailable', async () => {
    const notify = vi.fn();
    const onBack = vi.fn();
    const drafts = memoryDrafts();
    const subject: AvatarPageSubject = { kind: 'agent', agentId: null };
    render(<Page subject={subject} owner="alice" ports={{}} drafts={drafts} notify={notify} onBack={onBack} />);

    fireEvent.click(screen.getByRole('button', { name: '圆角三角' }));
    fireEvent.click(screen.getByRole('button', { name: '粉' }));
    expect(screen.getByText('当前：mobé · 圆角三角 · 粉')).toBeTruthy();

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ tone: 'warning', text: '保存头像暂不可用。', autoDismiss: true }));
    expect(drafts.map.size).toBe(0);
    expect(onBack).not.toHaveBeenCalled();
  });

  it('records refusals on createAvatarPorts without fabricating callable ports', () => {
    const client = {
      avatar: {
        list: vi.fn(),
        set: vi.fn(),
        image: {
          read: vi.fn(),
          upload: { begin: vi.fn(), append: vi.fn(), commit: vi.fn() },
        },
      },
    } as unknown as GeneratedClient;
    const decline: MethodAccess = () => ({ available: false, code: 'METHOD_NOT_FOUND' });
    const ports = createAvatarPorts({ client, methodAccess: decline });
    expect(ports.list).toBeUndefined();
    expect(ports.set).toBeUndefined();
    expect(ports.readImage).toBeUndefined();
    expect(ports.upload).toBeUndefined();
    expect(ports.refusals).toEqual({
      list: { code: 'METHOD_NOT_FOUND', source: 'avatar.list' },
      readImage: { code: 'METHOD_NOT_FOUND', source: 'avatar.image.read' },
      set: { code: 'METHOD_NOT_FOUND', source: 'avatar.set' },
      upload: { code: 'METHOD_NOT_FOUND', source: 'avatar.image.upload.begin' },
    });

    const absent = createAvatarPorts({ client: {} as GeneratedClient, methodAccess: decline });
    expect(absent).toEqual({});
  });

  it('keeps absent ports and invalid targets preview-only without controls', () => {
    const drafts = memoryDrafts();
    const { rerender } = render(
      <Page subject={{ kind: 'agent', agentId: WORKER }} owner="alice" ports={undefined} drafts={drafts} notify={vi.fn()} onBack={vi.fn()} />,
    );
    expect(screen.queryByRole('group', { name: '形状' })).toBeNull();
    expect(screen.queryByRole('button', { name: '上传图片' })).toBeNull();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();

    rerender(
      <Page subject={{ kind: 'user' }} owner={null} ports={{}} drafts={drafts} notify={vi.fn()} onBack={vi.fn()} />,
    );
    expect(screen.queryByRole('group', { name: '形状' })).toBeNull();
    expect(screen.queryByRole('button', { name: '上传图片' })).toBeNull();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
  });

  it('normalizes an already-prefixed user owner in avatarKey without double-prefixing', () => {
    expect(avatarKey({ kind: 'user', owner: 'user:alice@example.test' })).toBe('user:alice@example.test');
    expect(avatarKey({ kind: 'user', owner: 'alice' })).toBe('user:alice');
  });
});
