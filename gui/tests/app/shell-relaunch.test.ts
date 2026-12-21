/**
 * The desktop shell's static scripts for a relaunch (#1683): the injected page ability and the status page.
 * They run here as text because neither is a module of the GUI.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { nativeRelaunch } from '../../src/platform/auth';

const shell = (path: string) => readFileSync(resolve(process.cwd(), '../clients/native/src-tauri', path), 'utf8');

function statusPage(hash: string) {
  const html = new DOMParser().parseFromString(shell('ui/index.html'), 'text/html');
  const script = html.querySelector('script')?.textContent ?? '';
  new Function('document', 'location', 'window', script)(html, { hash }, { addEventListener: () => undefined });
  const retry = html.getElementById('retry') as HTMLAnchorElement;
  return {
    status: html.getElementById('status')?.textContent,
    error: html.getElementById('error')?.textContent,
    button: retry.hidden ? null : retry.textContent,
    action: retry.getAttribute('href'),
  };
}

describe('shell status page', () => {
  it('shows the code and one reopen button after a session ended', () => {
    const page = statusPage('#error=GUI_SESSION_ENDED&reopen=session');
    expect(page).toMatchObject({ status: 'The mobe session ended.', button: 'Reopen mobe', action: '?retry' });
    expect(page.error).toContain('GUI_SESSION_ENDED: ');
  });

  it('shows a launcher code it has no text for', () => {
    const page = statusPage('#error=DAEMON_UNAVAILABLE&reopen=startup');
    expect(page).toMatchObject({ status: 'mobe could not start.', button: 'Retry startup' });
    expect(page.error).toContain('DAEMON_UNAVAILABLE: ');
  });

  it('draws no button unless the shell offered one', () => {
    expect(statusPage('#error=GUI_SESSION_ENDED').button).toBeNull();
    expect(statusPage('#starting').button).toBeNull();
  });
});

it.each([{}, { mobeNativeShell: null }, { mobeNativeShell: { openAuthorization: () => undefined } }])(
  'there is no relaunch without the shell ability', scope => {
    expect(nativeRelaunch(scope)).toBeUndefined();
  },
);

it('the injected relaunch goes to the reserved channel, without data', () => {
  const location = { href: 'http://127.0.0.1:4173/', origin: 'http://127.0.0.1:4173' };
  const scope: Record<string, unknown> = { addEventListener: () => undefined };
  new Function('window', 'location', shell('src/external-links.js'))(scope, location);
  nativeRelaunch(scope)?.();
  expect(location.href).toBe('http://mobe-shell.invalid/relaunch');
});
