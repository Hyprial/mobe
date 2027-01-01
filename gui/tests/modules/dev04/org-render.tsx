/*
 * Shared render harness of the organization behaviour tests.
 * Decision record (GUI rework F-d1, 2026-12-08, ruling Q6 = A): the organization
 * fixtures it composes moved verbatim from the retired `src/dev/org/` into
 * `tests/support/org-*` (test-owned; nothing under `src/` imports them). The
 * development composition that used to render the same tree is deleted, so
 * this harness is now the only fixture pairing of `FixtureApp` with an
 * organization source.
 * `renderOrgScenario` renders `FixtureApp` with a test-owned organisation source and zero action latency; with
 * `strict` it wraps the tree in StrictMode as the entry does (development mode mounts effects twice). It
 * returns a placeholder port record: the organisation actions must not send any request through it.
 */
import { StrictMode } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect } from 'vitest';
import { FixtureApp } from '../../../src/dev/FixtureApp';
import { OrgDomainProvider } from '../../../src/features/org/impl/domain/context';
import { buildOrgDevPreview, type OrgDevScenario } from '../../support/org-scenarios';

/** Radix Select 在 jsdom 中打开弹出层需要的 API（真实浏览器原生提供）。 */
export function stubRadixPointerApis(): void {
  window.Element.prototype.hasPointerCapture ??= () => false;
  window.Element.prototype.releasePointerCapture ??= () => {};
  window.Element.prototype.setPointerCapture ??= () => {};
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
}

export function renderOrgScenario(
  scenario: Exclude<OrgDevScenario, 'off'>,
  { strict = false, delay }: { readonly strict?: boolean; readonly delay?: number | null } = {},
) {
  const preview = buildOrgDevPreview(scenario, { latencyMs: 0 });
  if (!preview) throw new Error(`no preview for ${scenario}`);
  const user = userEvent.setup(delay === undefined ? undefined : { delay });
  const tree = (
    <OrgDomainProvider source={preview.source}>
      <FixtureApp
        dataMode="fixture"
        agentSeed={preview.agentSeed}
        chatSeed={preview.chatSeed}
      />
    </OrgDomainProvider>
  );
  render(strict ? <StrictMode>{tree}</StrictMode> : tree);
  return { user };
}

export async function openRail(user: ReturnType<typeof userEvent.setup>, name: string): Promise<void> {
  if (name !== '组织') throw new Error('Expected the organisation page');
  await user.click(await screen.findByRole('button', { name: '当前组织，点击切换' }));
  const switcher = screen.getByRole('group', { name: '切换组织' });
  const current = within(switcher).getAllByRole('listitem').find(row => row.querySelector('[aria-current="true"]'));
  if (!current) throw new Error('No selected organization');
  await user.click(within(current).getByRole('button', { name: /^(?:组织名册 · |查看 )/ }));
  await waitFor(() => expect(switcher).not.toBeInTheDocument());
  await user.click(await screen.findByRole('tab', { name: '概览' }));
}

export async function openOrgTab(user: ReturnType<typeof userEvent.setup>, name: string): Promise<void> {
  const tabs = screen.getByRole('tablist', { name: '组织子页签' });
  await user.click(within(tabs).getByRole('tab', { name: new RegExp(`^${name}`) }));
}

/** 组织页持久提示区（role=status）的当前文本。 */
export function orgLive(): HTMLElement {
  const live = document.querySelector('.org-live');
  if (!(live instanceof HTMLElement)) throw new Error('missing org live region');
  return live;
}
