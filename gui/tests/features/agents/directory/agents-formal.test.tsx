/*
 * Decision record (PR 1f/F1 verification fixes, 2026-11-14):
 * - Observed on the formal composition: a catalog that lacks one method
 *   must neither show a failure card whose retry cannot succeed, nor open a
 *   form or editor before the refusal is known, nor print the catalog
 *   sentence. Each case removes exactly one method from the served catalog.
 * - A read that was dispatched and failed keeps its failure state and retry.
 * - Retired surfaces (GUI rework F-d1, 2026-12-08): the cases that entered
 *   the Agent surfaces from the deleted start page, and the credential (Key /
 *   Auth) cases whose shared credentials capability was deleted (ruling
 *   Q2 = A), were removed with them. The create refusal entered from the
 *   Agent page is covered by unified-backend/agents-page.
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { renderFormalAgents, toastTexts } from '../../../support/formal-agents-app';
import { offeredInPlus, openFromPlus } from '../../../support/shell-navigation';

beforeAll(() => {
  window.Element.prototype.hasPointerCapture ??= () => false;
  window.Element.prototype.releasePointerCapture ??= () => {};
  window.Element.prototype.setPointerCapture ??= () => {};
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
});

type Harness = ReturnType<typeof renderFormalAgents>;

async function openAgents(harness: Harness): Promise<void> {
  await openFromPlus(harness.user, 'contacts');
}

async function openDetail(harness: Harness, id = 'contact-researcher'): Promise<HTMLElement> {
  await openAgents(harness);
  await harness.user.click(await screen.findByTestId(id));
  return await screen.findByTestId('agent-detail-panel');
}

describe('agent.list', () => {
  it('present: the entry and the list render', async () => {
    const harness = renderFormalAgents();
    await openAgents(harness);
    expect(await screen.findByTestId('contact-researcher')).toBeInTheDocument();
  });

  it('absent from the catalog: no Agent entry and no failure card', async () => {
    renderFormalAgents({ omit: ['agent.list'] });
    await waitFor(() => expect(screen.getByRole('heading', { level: 1, name: '聊天' })).toBeInTheDocument());
    expect(await offeredInPlus(userEvent.setup(), 'contacts')).toBe(false);
    expect(screen.queryByText(/Agent 列表读取失败/)).toBeNull();
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
  });

  it('dispatched and failed: the failure card keeps its retry', async () => {
    const harness = renderFormalAgents({
      handlers: { 'agent.list': () => { throw new Error('boom'); } },
    });
    await openAgents(harness);
    expect(await screen.findByText(/Agent 列表读取失败/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重试' })).toBeEnabled();
  });
});

describe('link.list removal', () => {
  it('never calls link.list or renders link connection records', async () => {
    const harness = renderFormalAgents({
      extraReads: ['link.list'],
      handlers: { 'link.list': () => { throw new Error('link.list must not be called'); } },
    });
    const detail = await openDetail(harness);
    await within(detail).findByTestId('overview-notices');
    expect(harness.calls.some((call) => call.method === 'link.list')).toBe(false);
    expect(within(detail).queryByTestId('agent-more-info-link-rows')).toBeNull();
    expect(within(detail).queryByText('连接记录')).toBeNull();
    expect(within(detail).queryByText(/link 读取失败/)).toBeNull();
  });
});

describe('agent.secret.list', () => {
  it('absent: the notices block makes no no-anomaly claim', async () => {
    const harness = renderFormalAgents({ omit: ['agent.secret.list'] });
    const detail = await openDetail(harness);
    await within(detail).findByTestId('overview-activity');
    expect(harness.calls.some((call) => call.method === 'agent.secret.list')).toBe(false);
    expect(within(detail).queryByTestId('overview-notices')).toBeNull();
    expect(detail.textContent).not.toMatch(/暂无异常/);
  });

  it('read and empty: the sentence stays', async () => {
    const harness = renderFormalAgents();
    const detail = await openDetail(harness);
    const notices = await within(detail).findByTestId('overview-notices');
    await waitFor(() => expect(notices.textContent).toMatch(/暂无异常/));
  });
});

describe('agent.rename', () => {
  it('refused: one toast and the editor does not open', async () => {
    const harness = renderFormalAgents({ omit: ['agent.rename'] });
    const detail = await openDetail(harness);
    await harness.user.click(within(detail).getByRole('button', { name: '重命名' }));
    await waitFor(() => expect(toastTexts()).toEqual(['重命名 Agent暂不可用。']));
    expect(within(detail).queryByLabelText('Agent 名称')).toBeNull();
    expect(harness.calls.some((call) => call.method === 'agent.rename')).toBe(false);
  });

  it('allowed: the editor opens', async () => {
    const harness = renderFormalAgents();
    const detail = await openDetail(harness);
    await harness.user.click(within(detail).getByRole('button', { name: '重命名' }));
    expect(await within(detail).findByLabelText('Agent 名称')).toBeInTheDocument();
    expect(toastTexts()).toEqual([]);
  });
});
