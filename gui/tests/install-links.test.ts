// @vitest-environment node
/** The built page gets the four install links from the Vite plugin; the entry document itself carries none. */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import type { HtmlTagDescriptor } from 'vite';
import { installLinks } from '../install-links';

const read = (path: string) => readFileSync(new URL(path, import.meta.url), 'utf8');

describe('install links of the built page', () => {
  it('adds one help link with the tool id for each harness program', () => {
    const tags = (installLinks().transformIndexHtml as () => HtmlTagDescriptor[])();
    expect(tags.map((tag) => [tag.tag, tag.attrs?.rel, tag.attrs?.id, new URL(String(tag.attrs?.href)).origin, tag.injectTo]))
      .toEqual([
        ['link', 'help', 'tool-claude', 'https://code.claude.com', 'head'],
        ['link', 'help', 'tool-codex', 'https://github.com', 'head'],
        ['link', 'help', 'tool-pi', 'https://pi.dev', 'head'],
        ['link', 'help', 'tool-agy', 'https://antigravity.google', 'head'],
      ]);
  });

  it('is used by the build on the entry document, which has no such link of its own', () => {
    expect(read('../vite.config.ts')).toContain('installLinks(),');
    const page = read('../index.html');
    expect(page).toContain('</head>');
    for (const tool of ['claude', 'codex', 'pi', 'agy']) expect(page).not.toContain(`id="tool-${tool}"`);
  });
});
