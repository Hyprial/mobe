/**
 * Decision record (ppx-v2 practical layout regression guard, 2026-12-12):
 * - Guards high-value layout and theme invariants without pinning incidental CSS formatting:
 *   token-only colors, no native control backgrounds, distinct light/dark surface contrast,
 *   wrapping/overflow protection, 390x844 safe-area padding, and reduced-motion support.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const proxyCss = readFileSync(
  resolve(process.cwd(), 'src/features/settings/impl/daemon-proxy/daemon-proxy.css'),
  'utf8',
);
const themeCss = readFileSync(resolve(process.cwd(), 'src/styles/themes/mobe-v5.css'), 'utf8');

function themePalette(prefix: string): Record<string, string> {
  const clean = themeCss.replace(/\/\*[\s\S]*?\*\//g, '');
  const block = [...clean.matchAll(/([^{}]+)\{([^{}]*)\}/g)].find((entry) =>
    entry[1].trim().startsWith(prefix),
  );
  expect(block, `missing theme block ${prefix}`).toBeTruthy();
  return Object.fromEntries(
    [...(block?.[2] ?? '').matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)].map((entry) => [
      entry[1],
      entry[2].trim().toLowerCase(),
    ]),
  );
}

describe('daemon proxy layout regression guard', () => {
  it('uses UI tokens only and overrides native control backgrounds across interactive states', () => {
    const clean = proxyCss.replace(/\/\*[\s\S]*?\*\//g, '');
    expect(clean).not.toMatch(/#[0-9a-f]{3,8}\b|\b(?:rgb|rgba|hsl|hsla|oklch)\(/i);
    expect(clean).toMatch(/\.daemon-proxy-segmented__option\b[\s\S]*?appearance\s*:\s*none/);
    expect(clean).toMatch(/\.daemon-proxy-segmented__option\b[\s\S]*?background\s*:/);
    expect(clean).toContain('.daemon-proxy-segmented__option:hover');
    expect(clean).toContain('.daemon-proxy-segmented__option:focus-visible');
    expect(clean).toContain(".daemon-proxy-segmented__option[aria-checked='true']");
    expect(clean).toMatch(/\.daemon-proxy-code-field\b[\s\S]*?appearance\s*:\s*none/);
  });

  it('keeps dialog, track, selected pill and input surfaces distinct in both light and dark themes', () => {
    for (const selector of [':root', '.dark']) {
      const palette = themePalette(selector);
      expect(palette['--muted'], `${selector} track vs dialog`).not.toBe(palette['--card']);
      expect(palette['--primary'], `${selector} selected vs track`).not.toBe(palette['--muted']);
      expect(palette['--primary-foreground'], `${selector} selected ink vs fill`).not.toBe(palette['--primary']);
      expect(palette['--input'], `${selector} input vs dialog`).not.toBe(palette['--card']);
    }
  });

  it('protects against overflow and covers mobile safe area and reduced motion', () => {
    expect(proxyCss).not.toMatch(/min-width\s*:\s*(?:[4-9]\d{2}|1\d{3})px/i);
    expect(proxyCss).toContain('min-width: 0;');
    expect(proxyCss).toContain('overflow-wrap: anywhere;');
    expect(proxyCss).toMatch(/@media\s*\(max-width:\s*640px\)/);
    expect(proxyCss).toContain('env(safe-area-inset-bottom)');
    expect(proxyCss).toMatch(/@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  });

  it('keeps Custom dialog body scrollable with 3-column mobile footer and bottom toast/safe-area clearance', () => {
    const mobileStart = proxyCss.search(/@media\s*\(max-width:\s*640px\)/);
    expect(mobileStart).toBeGreaterThanOrEqual(0);
    const mobileCss = proxyCss.slice(mobileStart);

    expect(proxyCss).toMatch(/\.daemon-proxy-dialog\s*\{[^}]*display\s*:\s*flex;[^}]*flex-direction\s*:\s*column;[^}]*overflow\s*:\s*hidden;/s);
    expect(proxyCss).toMatch(/\.daemon-proxy-dialog\s+\.ui-dialog__body\s*\{[^}]*min-height\s*:\s*0;[^}]*overflow-y\s*:\s*auto;/s);
    expect(mobileCss).toMatch(/\.daemon-proxy-dialog\s+\.ui-dialog__actions\s*\{[^}]*grid-template-columns\s*:\s*repeat\(3,\s*minmax\(0,\s*1fr\)\)/s);
    expect(mobileCss).toMatch(/\.daemon-proxy-dialog\s*\{[^}]*max-height\s*:[^;]*env\(safe-area-inset-bottom\)[^}]*margin-bottom\s*:[^;]*env\(safe-area-inset-bottom\)/s);
  });

  it('reserves space for both sides of the focus outline inside the scrollable body', () => {
    const body = proxyCss.match(/\.daemon-proxy-dialog\s+\.ui-dialog__body\s*\{([^}]+)\}/)?.[1];
    expect(body).toContain('padding-inline: var(--ui-space-2)');
    expect(body).toContain('margin-inline: calc(-1 * var(--ui-space-2))');
  });

  it('styles inline feedback reload layout and disabled segmented states with tokens and wrapping', () => {
    expect(proxyCss).toContain('.daemon-proxy-segmented__option:disabled');
    expect(proxyCss).toMatch(/\.daemon-proxy-feedback\b[\s\S]*?min-width\s*:\s*0;/);
    expect(proxyCss).toMatch(/\.daemon-proxy-feedback__row\b[\s\S]*?flex-wrap\s*:\s*wrap;/);
    expect(proxyCss).toMatch(/\.daemon-proxy-feedback__message\b[\s\S]*?overflow-wrap\s*:\s*anywhere;/);
  });

  it('styles link test result legs with wrapping, mono addresses, and distinct light/dark status contrast', () => {
    expect(proxyCss).toMatch(/\.daemon-proxy-test-result\b[\s\S]*?min-width\s*:\s*0;/);
    expect(proxyCss).toMatch(/\.daemon-proxy-legs\b[\s\S]*?min-width\s*:\s*0;/);
    expect(proxyCss).toMatch(/\.daemon-proxy-leg\b[\s\S]*?min-width\s*:\s*0;/);
    expect(proxyCss).toMatch(/\.daemon-proxy-leg__mono\b[\s\S]*?font-family\s*:\s*var\(--ui-font-mono\)[\s\S]*?overflow-wrap\s*:\s*anywhere;/s);
    expect(proxyCss).toContain('.daemon-proxy-leg__status--ok');
    expect(proxyCss).toContain('.daemon-proxy-leg__status--warn');
    expect(proxyCss).toContain('.daemon-proxy-leg__status--fail');
    for (const selector of [':root', '.dark']) {
      const palette = themePalette(selector);
      expect(palette['--success-foreground'], `${selector} ok badge`).not.toBe(palette['--success-wash']);
      expect(palette['--warning-foreground'], `${selector} warn badge`).not.toBe(palette['--warning-wash']);
      expect(palette['--destructive-foreground'], `${selector} fail badge`).not.toBe(palette['--destructive-wash']);
      expect(palette['--info-foreground'], `${selector} info badge`).not.toBe(palette['--info-wash']);
    }
  });
});
