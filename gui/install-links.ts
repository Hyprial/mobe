/**
 * The install pages of the harness programs live only in `src/mobe/error/install_pages.json`, which the daemon
 * reads too. The build and the dev server write them into index.html as `tool-<name>` help links.
 */
import { readFileSync } from 'node:fs';
import type { Plugin } from 'vite';

export function installPages(): Record<string, string> {
  return JSON.parse(readFileSync(new URL('../src/mobe/error/install_pages.json', import.meta.url), 'utf8'));
}

export function installLinks(): Plugin {
  return {
    name: 'mobe-install-links',
    transformIndexHtml: () => Object.entries(installPages()).map(([tool, href]) => ({
      tag: 'link', attrs: { rel: 'help', id: `tool-${tool}`, href }, injectTo: 'head' as const,
    })),
  };
}
