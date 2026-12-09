/**
 * Decision record (GUI rework P4 layer A, 2026-12-09): a key is read from an uncontrolled password field, the
 * field is cleared, and only then is the key sent. The key never reaches React-rendered text, a toast, the
 * browser store or a refill after a failure.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ProviderKeysView,
  ProviderRequestError,
  useProviderKeysController,
  type ProviderAccountsApi,
} from '../../../src/features/model';
import { renderWithNotifications } from '../../support/notify-harness';

const SECRET = 'sk-hygiene-7f3a9c';

function Page({ api }: { readonly api: ProviderAccountsApi }) {
  const { model, actions } = useProviderKeysController(api);
  return <ProviderKeysView model={model} actions={actions} />;
}

afterEach(() => { localStorage.clear(); sessionStorage.clear(); });

function storageText(): string {
  const all: string[] = [];
  for (const store of [localStorage, sessionStorage]) {
    for (let i = 0; i < store.length; i += 1) all.push(store.getItem(store.key(i)!) ?? '');
  }
  return all.join('\n');
}

async function submitKey(api: ProviderAccountsApi) {
  renderWithNotifications(<Page api={api} />);
  fireEvent.click(await screen.findByRole('button', { name: '添加' }));
  const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
  const input = within(dialog).getByLabelText('Key') as HTMLInputElement;
  expect(input.type).toBe('password');
  expect(input.getAttribute('autocomplete')).toBe('new-password');
  expect(input.getAttribute('spellcheck')).toBe('false');
  fireEvent.change(within(dialog).getByLabelText('Provider 名'), { target: { value: 'openai' } });
  fireEvent.change(input, { target: { value: SECRET } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
  return { dialog, input };
}

describe('key secrecy', () => {
  it('clears the field before the request settles and never renders the key', async () => {
    let seenValue: string | undefined;
    let release: () => void = () => undefined;
    const api: ProviderAccountsApi = {
      list: vi.fn(async () => []),
      importKey: vi.fn(() => {
        seenValue = (screen.getByLabelText('Key') as HTMLInputElement).value;
        return new Promise<undefined>((resolve) => { release = () => resolve(undefined); });
      }),
    };
    await submitKey(api);
    await waitFor(() => expect(api.importKey).toHaveBeenCalledTimes(1));
    expect(seenValue).toBe('');
    expect(document.body.innerHTML).not.toContain(SECRET);
    release();
    expect(await screen.findByText('Key 已交给本机网关保存')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(storageText()).not.toContain(SECRET);
  });

  it('does not refill the field after a failure', async () => {
    const api: ProviderAccountsApi = {
      list: vi.fn(async () => []),
      importKey: vi.fn(async () => { throw new ProviderRequestError('INVALID_ARGUMENT', 'import-key', 'dispatched'); }),
    };
    const { dialog, input } = await submitKey(api);
    expect(await within(dialog).findByText('请粘贴一把完整的 Key（不含空格或换行）。')).toBeInTheDocument();
    expect(input.value).toBe('');
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(storageText()).not.toContain(SECRET);
  });

  it('does not send an empty key', async () => {
    const api: ProviderAccountsApi = { list: vi.fn(async () => []), importKey: vi.fn(async () => undefined) };
    renderWithNotifications(<Page api={api} />);
    fireEvent.click(await screen.findByRole('button', { name: '添加' }));
    const dialog = await screen.findByRole('dialog', { name: '添加 provider' });
    fireEvent.change(within(dialog).getByLabelText('Provider 名'), { target: { value: 'openai' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存 Key' }));
    expect(await within(dialog).findByText('请粘贴一把完整的 Key（不含空格或换行）。')).toBeInTheDocument();
    expect(api.importKey).not.toHaveBeenCalled();
  });
});
