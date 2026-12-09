/**
 * GUI rework P2 layer 7 (2026-12-09; P2-plan §1.9, v2.10): the avatar page. The back table follows the route subject;
 * a saved subject calls `avatar.set` with the loader's revision, a draft subject writes the shell's draft store; a
 * revision conflict keeps the choice; files are checked before any request; controls render only with their ports.
 */
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { DomainError, type RequestDiagnostics } from '../../../src/client';
import type { MobeLook } from '../../../src/components/avatar';
import {
  AvatarPageView,
  avatarPageBack,
  useAvatarPageController,
  type AvatarDraftAccess,
  type AvatarPageControllerInput,
  type AvatarPorts,
  type ResolvedAvatar,
} from '../../../src/features/avatar';
import {
  avatarPageTargetOf,
  currentText,
  progressTextOf,
} from '../../../src/features/avatar/impl/page/avatar-page-view-model';
import { AVATAR_IMAGE_RULE } from '../../../src/features/avatar/impl/data/image-bytes';
import type { AvatarPageSubject } from '../../../src/state/routes';

const AGENT = `a.${'b'.repeat(26)}`;
const GROUP = `g.${'c'.repeat(26)}`;

function diagnostics(dispatch: RequestDiagnostics['dispatch']): RequestDiagnostics {
  return { method: 'avatar.set', requestId: null, status: null, dispatch, catalogDigest: 'd', attempts: 0, startedAt: 0, durationMs: 0 };
}

function memoryDrafts(initial: Record<string, { look: MobeLook | null; imageId: string | null }> = {}): AvatarDraftAccess & {
  readonly map: Map<string, { look: MobeLook | null; imageId: string | null }>;
} {
  const map = new Map(Object.entries(initial));
  return {
    map,
    get: (key) => map.get(key),
    set: (key, draft) => { map.set(key, draft); },
    clear: (key) => { map.delete(key); },
  };
}

function fakePorts(record: Partial<ResolvedAvatar> = {}, extra: Partial<AvatarPorts> = {}): AvatarPorts {
  return {
    list: async (keys) => keys.map((key) => ({
      key,
      look: { shape: 'bean', hue: 'purple' },
      image: null,
      imageId: null,
      revision: 4,
      source: 'daemon' as const,
      ...record,
    })),
    ...extra,
  };
}

function Page(props: AvatarPageControllerInput) {
  const controller = useAvatarPageController(props);
  return <AvatarPageView {...controller} />;
}

function mount(overrides: Partial<AvatarPageControllerInput> & { readonly subject: AvatarPageSubject }) {
  const notify = vi.fn();
  const onBack = vi.fn();
  const drafts = memoryDrafts();
  const input: AvatarPageControllerInput = { owner: 'alice', ports: undefined, drafts, notify, onBack, ...overrides };
  render(<Page {...input} />);
  return { notify, onBack, drafts: input.drafts };
}

afterEach(() => vi.restoreAllMocks());

describe('avatarPageBack', () => {
  it('names the page each subject goes back to', () => {
    expect(avatarPageBack({ kind: 'agent', agentId: AGENT })).toEqual({ label: '返回 Agent 设置', route: { page: 'agent-edit', agentId: AGENT } });
    expect(avatarPageBack({ kind: 'agent', agentId: null })).toEqual({ label: '返回创建 Agent', route: { page: 'agent-create' } });
    expect(avatarPageBack({ kind: 'user' })).toEqual({ label: '返回用户设置', route: { page: 'settings' } });
    expect(avatarPageBack({ kind: 'group', conversationId: null })).toEqual({ label: '返回新建群聊', route: { page: 'group-new' } });
    expect(avatarPageBack({ kind: 'group', conversationId: GROUP })).toEqual({ label: '返回对话', route: null });
  });
});

describe('avatar page targets and texts', () => {
  it('maps subjects to saved keys or draft keys', () => {
    expect(avatarPageTargetOf({ kind: 'agent', agentId: AGENT }, null)).toEqual({ kind: 'saved', key: `agent:${AGENT}`, draftKey: `agent:${AGENT}` });
    expect(avatarPageTargetOf({ kind: 'agent', agentId: null }, null)).toEqual({ kind: 'draft', draftKey: 'agent:new' });
    expect(avatarPageTargetOf({ kind: 'user' }, 'alice')).toEqual({ kind: 'saved', key: 'user:alice', draftKey: 'user' });
    expect(avatarPageTargetOf({ kind: 'user' }, null)).toEqual({ kind: 'none' });
    expect(avatarPageTargetOf({ kind: 'group', conversationId: null }, null)).toEqual({ kind: 'draft', draftKey: 'group:new' });
    expect(avatarPageTargetOf({ kind: 'group', conversationId: GROUP }, null)).toEqual({ kind: 'saved', key: `group:${GROUP}`, draftKey: `group:${GROUP}` });
  });

  it('says what is current and how the upload went', () => {
    expect(currentText({ look: { shape: 'bean', hue: 'purple' }, imageId: null })).toBe('当前：mobé · 弯豆 · 紫');
    expect(currentText({ look: { shape: 'bean', hue: 'purple' }, imageId: 'im.x' })).toBe('当前：图片');
    expect(progressTextOf(null)).toBeNull();
    expect(progressTextOf({ sentBytes: 2048, totalBytes: 10240, state: 'running' })).toBe('上传中 2 KB / 10 KB');
    expect(progressTextOf({ sentBytes: 0, totalBytes: 1, state: 'unknown' })).toBe('上传结果未知，请重新上传');
    expect(progressTextOf({ sentBytes: 0, totalBytes: 1, state: 'failed' })).toBe('上传没有完成');
  });
});

describe('avatar page', () => {
  it('shows only the preview and the back control without ports', () => {
    const { onBack } = mount({ subject: { kind: 'agent', agentId: AGENT } });
    expect(screen.getByRole('heading', { name: '头像' })).toBeTruthy();
    expect(screen.getByText(/^当前：mobé · /)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.queryByRole('group', { name: '形状' })).toBeNull();
    expect(screen.queryByRole('button', { name: '上传图片' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '返回 Agent 设置' }));
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it('saves a changed look with the loaded revision and goes back', async () => {
    const set = vi.fn(async () => ({}) as ResolvedAvatar);
    const { notify, onBack, drafts } = mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({}, { set }) });
    await screen.findByText('当前：mobé · 弯豆 · 紫');
    expect(screen.getByRole('button', { name: '弯豆' }).getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(screen.getByRole('button', { name: '琥珀' }));
    expect(screen.getByText('当前：mobé · 弯豆 · 琥珀')).toBeTruthy();
    drafts.set(`agent:${AGENT}`, { look: null, imageId: null });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    expect(set).toHaveBeenCalledWith(`agent:${AGENT}`, { look: { shape: 'bean', hue: 'amber' }, expectedRevision: 4 });
    expect(notify).toHaveBeenCalledWith({ tone: 'success', text: '头像已更新' });
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(drafts.get(`agent:${AGENT}`)).toBeUndefined();
  });

  it('goes back without a request when nothing changed', async () => {
    const set = vi.fn();
    const { onBack } = mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({}, { set }) });
    await screen.findByText('当前：mobé · 弯豆 · 紫');
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(set).not.toHaveBeenCalled();
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it('keeps the choice after a revision conflict', async () => {
    const set = vi.fn(async () => {
      throw new DomainError('AVATAR_REVISION_CONFLICT', 'conflict', null, diagnostics('dispatched'));
    });
    const { notify, onBack } = mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({}, { set }) });
    await screen.findByText('当前：mobé · 弯豆 · 紫');
    fireEvent.click(screen.getByRole('button', { name: '偏斜水滴' }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    expect(notify).toHaveBeenCalledWith({ tone: 'warning', text: '头像刚被改过，已刷新' });
    expect(onBack).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '偏斜水滴' }).getAttribute('aria-pressed')).toBe('true');
    expect((screen.getByRole('button', { name: '完成' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('reports any other failure and stays', async () => {
    const set = vi.fn(async () => {
      throw new DomainError('AVATAR_SUBJECT_FORBIDDEN', 'no', null, diagnostics('dispatched'));
    });
    const { notify, onBack } = mount({ subject: { kind: 'user' }, ports: fakePorts({}, { set }) });
    await screen.findByText('当前：mobé · 弯豆 · 紫');
    fireEvent.click(screen.getByRole('button', { name: '粉' }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    expect(set).toHaveBeenCalledWith('user:alice', { look: { shape: 'bean', hue: 'pink' }, expectedRevision: 4 });
    expect(notify).toHaveBeenCalledWith({ tone: 'error', text: '当前身份不能修改这个主体的头像，操作未执行。' });
    expect(onBack).not.toHaveBeenCalled();
  });

  it('writes a new subject to the draft store and starts from an existing draft', () => {
    const set = vi.fn();
    const drafts = memoryDrafts({ 'agent:new': { look: { shape: 'oval', hue: 'blue' }, imageId: null } });
    const { onBack } = mount({ subject: { kind: 'agent', agentId: null }, ports: fakePorts({}, { set }), drafts });
    expect(screen.getByText('当前：mobé · 矮椭圆 · 蓝')).toBeTruthy();
    expect(screen.getByRole('button', { name: '返回创建 Agent' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '圆角三角' }));
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(drafts.map.get('agent:new')).toEqual({ look: { shape: 'triangle', hue: 'blue' }, imageId: null });
    expect(set).not.toHaveBeenCalled();
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it('refuses a file that is not a JPG / PNG up to 5 MB before any request', async () => {
    const upload = vi.fn();
    const { notify } = mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({}, { set: vi.fn(), upload }) });
    const input = await screen.findByLabelText('上传图片');
    fireEvent.change(input, { target: { files: [new File(['x'], 'a.gif', { type: 'image/gif' })] } });
    const big = new File(['x'], 'b.png', { type: 'image/png' });
    Object.defineProperty(big, 'size', { value: 5 * 1024 * 1024 + 1 });
    fireEvent.change(input, { target: { files: [big] } });
    expect(upload).not.toHaveBeenCalled();
    expect(notify).toHaveBeenCalledTimes(2);
    expect(notify).toHaveBeenCalledWith({ tone: 'warning', text: AVATAR_IMAGE_RULE });
  });

  it('uploads with progress, then saves the new image id', async () => {
    let finish: (value: { imageId: string }) => void = () => undefined;
    const upload = vi.fn((_file: File, _signal?: AbortSignal, onProgress?: (sent: number, total: number) => void) => {
      onProgress?.(1024, 4096);
      return new Promise<{ imageId: string }>((resolve) => { finish = resolve; });
    });
    const set = vi.fn(async () => ({}) as ResolvedAvatar);
    mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({}, { set, upload }) });
    const input = await screen.findByLabelText('上传图片');
    await act(async () => { fireEvent.change(input, { target: { files: [new File(['x'], 'a.png', { type: 'image/png' })] } }); });
    expect(screen.getByText('上传中 1 KB / 4 KB')).toBeTruthy();
    expect((screen.getByRole('button', { name: '完成' }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => { finish({ imageId: 'im.new' }); });
    await waitFor(() => expect(screen.getByText('当前：图片')).toBeTruthy());
    expect(screen.getByRole('heading', { name: 'mobé（移除图片后显示）' })).toBeTruthy();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    expect(set).toHaveBeenCalledWith(`agent:${AGENT}`, { look: { shape: 'bean', hue: 'purple' }, imageId: 'im.new', expectedRevision: 4 });
  });

  it('reloads and releases a draft image when the avatar page is reopened', async () => {
    const readImage = vi.fn(async () => 'blob:stored-draft');
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    const drafts = memoryDrafts({ 'agent:new': { look: null, imageId: 'im.draft' } });
    const { result, unmount } = renderHook(() => useAvatarPageController({
      subject: { kind: 'agent', agentId: null }, owner: null, drafts, onBack: vi.fn(), notify: vi.fn(),
      ports: { readImage, set: vi.fn() },
    }));
    await waitFor(() => expect(result.current.model.preview).toMatchObject({ image: 'blob:stored-draft' }));
    expect(readImage).toHaveBeenCalledWith('im.draft');
    unmount();
    expect(revoke).toHaveBeenCalledWith('blob:stored-draft');
  });

  it('saves once and does not navigate or notify after the avatar page unmounts', async () => {
    let finish: (avatar: ResolvedAvatar) => void = () => {};
    const set = vi.fn(() => new Promise<ResolvedAvatar>((resolve) => { finish = resolve; }));
    const ports = fakePorts({}, { set });
    const drafts = memoryDrafts();
    const onBack = vi.fn();
    const notify = vi.fn();
    const { result, unmount } = renderHook(() => useAvatarPageController({
      subject: { kind: 'agent', agentId: AGENT }, owner: null, drafts, onBack, notify, ports,
    }));
    await waitFor(() => expect(result.current.model.current).toContain('紫'));
    act(() => result.current.actions.onHue?.('amber'));
    act(() => { result.current.actions.onDone?.(); result.current.actions.onDone?.(); });
    expect(set).toHaveBeenCalledTimes(1);
    unmount();
    await act(async () => { finish({} as ResolvedAvatar); });
    expect(onBack).not.toHaveBeenCalled();
    expect(notify).not.toHaveBeenCalled();
  });

  it('cancels a running upload', async () => {
    const upload = vi.fn((_file: File, signal?: AbortSignal) => new Promise<{ imageId: string }>((_resolve, reject) => {
      signal?.addEventListener('abort', () => reject(new Error('aborted')));
    }));
    const { notify } = mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({}, { set: vi.fn(), upload }) });
    const input = await screen.findByLabelText('上传图片');
    await act(async () => { fireEvent.change(input, { target: { files: [new File(['x'], 'a.png', { type: 'image/png' })] } }); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '取消上传' })); });
    expect(notify).toHaveBeenCalledWith({ tone: 'info', text: '已取消上传' });
    expect(screen.queryByRole('button', { name: '取消上传' })).toBeNull();
    expect(screen.getByText(/^当前：mobé/)).toBeTruthy();
  });

  it('keeps an unknown upload outcome on the page', async () => {
    const upload = vi.fn(async () => {
      throw new DomainError('UPLOAD_NOT_FOUND', 'x', null, diagnostics('unknown'));
    });
    const { notify } = mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({}, { set: vi.fn(), upload }) });
    const input = await screen.findByLabelText('上传图片');
    await act(async () => { fireEvent.change(input, { target: { files: [new File(['x'], 'a.png', { type: 'image/png' })] } }); });
    expect(screen.getByText('上传结果未知，请重新上传')).toBeTruthy();
    expect(notify).toHaveBeenCalledWith({ tone: 'warning', text: '请求已发出但结果未知；不会自动重试，请刷新确认当前头像状态。' });
  });

  it('removes a loaded image with imageId null', async () => {
    const set = vi.fn(async () => ({}) as ResolvedAvatar);
    mount({ subject: { kind: 'agent', agentId: AGENT }, ports: fakePorts({ imageId: 'im.old', image: 'blob:old' }, { set, upload: vi.fn() }) });
    await screen.findByText('当前：图片');
    expect(screen.getByRole('button', { name: '换一张图片' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '移除图片，改用 mobé' }));
    expect(screen.getByText('当前：mobé · 弯豆 · 紫')).toBeTruthy();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })); });
    expect(set).toHaveBeenCalledWith(`agent:${AGENT}`, { look: { shape: 'bean', hue: 'purple' }, imageId: null, expectedRevision: 4 });
  });

  it('offers no saving control for a user without an owner or a group without a daemon avatar', async () => {
    mount({ subject: { kind: 'user' }, owner: null, ports: fakePorts({}, { set: vi.fn() }) });
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.getByRole('button', { name: '返回用户设置' })).toBeTruthy();
  });

  it('offers no saving control for a group whose id has no daemon avatar', () => {
    mount({ subject: { kind: 'group', conversationId: 'not-a-group-id' }, ports: fakePorts({}, { set: vi.fn() }) });
    expect(screen.queryByRole('button', { name: '完成' })).toBeNull();
    expect(screen.getByRole('button', { name: '返回对话' })).toBeTruthy();
  });
});
