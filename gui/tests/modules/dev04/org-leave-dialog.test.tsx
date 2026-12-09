import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { RemovalPreviewView } from '../../../src/features/org/impl/dialogs/RemovalPreviewView';
import { LeaveOrgDialog } from '../../../src/features/org/impl/dialogs/SettingsDialogs';
import { ORG_COPY } from '../../../src/features/org/impl/domain/copy';
import type {
  LeavePreview,
  OrgResult,
  OrgSummary,
  RemovalPreview,
} from '../../../src/features/org/impl/domain/types';
import type { WorkspaceApi } from '../../../src/features/org/impl/workspace/api';

const ORG: OrgSummary = {
  id: 'group-x',
  name: 'group-x',
  kind: 'work',
  role: 'owner',
  lifecycle: 'active',
  ownerLabel: null,
  authorityDevice: null,
  deviceCount: 1,
  parentId: null,
  tailnetId: null,
};

const PREVIEW: LeavePreview = {
  operationId: 'op-leave-1',
  devices: ['this-device'],
  tailnet: 'tailnet-x',
  authority: 'this-device',
  impact: ORG_COPY.leaveImpact,
};

const REMOVAL: RemovalPreview = {
  revision: 3,
  devices: ['bob-laptop'],
  tailnet: 'tailnet-x',
  authority: 'this-device',
  impact: 'removal impact',
};

const RAW_REFUSAL = 'the daemon refused the request';

function makeApi(
  preview: OrgResult<LeavePreview>,
  leave: OrgResult = { kind: 'ok', value: undefined },
) {
  const leaveOrg = vi.fn(async () => leave);
  const notify = vi.fn();
  const gateway = { previewLeave: async () => preview, leaveOrg };
  const api = { gateway, labelled: () => gateway, notify } as unknown as WorkspaceApi;
  return { api, leaveOrg, notify };
}

describe('离开组织对话框：本机离开的预览', () => {
  it('预览成功后显示设备与影响、不显示预览版本，确认时提交预览的 operationId', async () => {
    const user = userEvent.setup();
    const { api, leaveOrg } = makeApi({ kind: 'ok', value: PREVIEW });
    render(<LeaveOrgDialog api={api} org={ORG} onClose={() => undefined} />);

    await screen.findByText(PREVIEW.impact);
    expect(screen.getByText('this-device', { selector: 'li' })).toBeTruthy();
    expect(screen.queryByText('预览版本')).toBeNull();
    expect(screen.getByText(ORG_COPY.leaveImpactLabel)).toBeTruthy();
    expect(screen.queryByText(ORG_COPY.removalImpactLabel)).toBeNull();
    await user.type(screen.getByLabelText(/输入组织名/), ORG.name);
    await user.click(screen.getByRole('button', { name: '确认离开' }));

    expect(leaveOrg).toHaveBeenCalledTimes(1);
    expect(leaveOrg).toHaveBeenCalledWith(ORG.id, 'op-leave-1');
  });
});

describe('共用预览视图：影响一行的标签按预览类型选', () => {
  it('移除成员的预览仍标为断连影响，并显示预览版本', () => {
    render(<RemovalPreviewView preview={REMOVAL} />);
    expect(screen.getByText(ORG_COPY.removalImpactLabel)).toBeTruthy();
    expect(screen.queryByText(ORG_COPY.leaveImpactLabel)).toBeNull();
    expect(screen.getByText('预览版本')).toBeTruthy();
  });

  it('离开组织的预览标为离开影响', () => {
    render(<RemovalPreviewView preview={PREVIEW} />);
    expect(screen.getByText(ORG_COPY.leaveImpactLabel)).toBeTruthy();
    expect(screen.queryByText(ORG_COPY.removalImpactLabel)).toBeNull();
  });
});

describe('离开组织对话框：authority 拒绝', () => {
  it('预览返回 LAST_AUTHORITY_REFUSED 时显示 authority 说明，不显示原始 daemon 错误', async () => {
    const { api } = makeApi({
      kind: 'failed',
      code: 'LAST_AUTHORITY_REFUSED',
      message: RAW_REFUSAL,
    });
    render(<LeaveOrgDialog api={api} org={ORG} onClose={() => undefined} />);

    expect(await screen.findByText(ORG_COPY.authorityCannotLeave)).toBeTruthy();
    expect(screen.queryByText(RAW_REFUSAL)).toBeNull();
  });

  it('确认时后端才返回 LAST_AUTHORITY_REFUSED，同样显示 authority 说明', async () => {
    const user = userEvent.setup();
    const { api } = makeApi(
      { kind: 'ok', value: PREVIEW },
      { kind: 'failed', code: 'LAST_AUTHORITY_REFUSED', message: RAW_REFUSAL },
    );
    render(<LeaveOrgDialog api={api} org={ORG} onClose={() => undefined} />);

    await screen.findByText(PREVIEW.impact);
    await user.type(screen.getByLabelText(/输入组织名/), ORG.name);
    await user.click(screen.getByRole('button', { name: '确认离开' }));

    expect(await screen.findByText(ORG_COPY.authorityCannotLeave)).toBeTruthy();
    expect(screen.queryByText(RAW_REFUSAL)).toBeNull();
  });

  it('其它失败仍显示后端给的消息', async () => {
    const { api } = makeApi({
      kind: 'failed',
      code: 'ORG_FETCH_FAILED',
      message: 'preview is unavailable',
    });
    render(<LeaveOrgDialog api={api} org={ORG} onClose={() => undefined} />);

    expect(await screen.findByText('preview is unavailable')).toBeTruthy();
    expect(screen.queryByText(ORG_COPY.authorityCannotLeave)).toBeNull();
  });
});
