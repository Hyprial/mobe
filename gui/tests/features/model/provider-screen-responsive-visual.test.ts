/**
 * Decision record (ppx-v1, 2026-12-12):
 * - Practical automated visual and responsive regression guards for `model-providers.css` and V1 layout rules:
 *   token-only theming (light and dark), no native control backgrounds, hover/focus/selected styling, long-label
 *   wrapping and shrinkable containers, 820px and 640px responsive stacking, safe-area padding, and popover menu
 *   clipping protection.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const GUI_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
const css = readFileSync(resolve(GUI_ROOT, 'src/features/model/impl/views/model-providers.css'), 'utf8');
const tokensCss = readFileSync(resolve(GUI_ROOT, 'src/styles/tokens.css'), 'utf8');
const themeCss = readFileSync(resolve(GUI_ROOT, 'src/styles/themes/mobe-v5.css'), 'utf8');

function ruleBody(source: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = source.match(new RegExp(`(?:^|\\n)[ \\t]*${escaped}\\s*\\{([^}]*)\\}`, 's'));
  expect(match, `missing CSS rule for ${selector}`).not.toBeNull();
  return (match?.[1] ?? '').replace(/\s+/g, ' ').trim();
}

describe('model-providers visual and responsive regression guards', () => {
  it('uses only --ui-* tokens declared for both light and dark themes with no colour, shadow or font literals', () => {
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b|\b(?:rgb|rgba|hsl|hsla|oklch)\(/);
    const usedTokens = [...new Set([...css.matchAll(/var\(\s*(--ui-[a-z0-9-]+)\s*\)/g)].map((m) => m[1]!))];
    expect(usedTokens.length).toBeGreaterThan(10);
    for (const token of usedTokens) {
      expect(tokensCss, `missing token declaration ${token}`).toContain(`${token}:`);
    }
    expect(themeCss).toContain('[data-theme="light"]');
    expect(themeCss).toContain('[data-theme="dark"]');
  });

  it('prevents clipping of credential action menus by not setting overflow:hidden on the provider list', () => {
    const list = ruleBody(css, '.model-providers__list');
    expect(list).not.toMatch(/overflow\s*:\s*hidden/);
    const popover = ruleBody(css, '.model-credential__menu-popover');
    expect(popover).toContain('z-index: var(--ui-z-popover);');
    expect(popover).toContain('background: var(--ui-surface);');
    expect(popover).toContain('box-shadow: var(--ui-shadow-popover);');
  });

  it('protects long strings and flex/grid children against horizontal overflow', () => {
    expect(ruleBody(css, '.model-providers')).toContain('min-width: 0;');
    expect(ruleBody(css, '.model-provider__name')).toContain('overflow-wrap: anywhere;');
    expect(ruleBody(css, '.model-credential__id')).toContain('overflow-wrap: anywhere;');
    expect(ruleBody(css, '.model-provider__identity')).toContain('min-width: 0;');
    expect(ruleBody(css, '.model-credential__main')).toContain('min-width: 0;');
  });

  it('styles hover, focus-visible, selected states and non-native control backgrounds explicitly', () => {
    expect(ruleBody(css, '.model-providers__search-input')).toContain('background: var(--ui-input-fill);');
    expect(ruleBody(css, '.model-choice__search')).toContain('background: var(--ui-input-fill);');
    expect(ruleBody(css, '.model-providers__filter')).toContain('background: var(--ui-neutral-fill);');
    expect(ruleBody(css, '.model-providers__fold-trigger')).toContain('background: transparent;');
    expect(css).toMatch(/\.model-providers__filter:hover\s*\{[^}]*background:\s*var\(--ui-/s);
    expect(css).toMatch(/\.model-providers__filter\[aria-pressed="true"\]\s*\{[^}]*background:\s*var\(--ui-accent\);[^}]*color:\s*var\(--ui-on-accent\);/s);
    expect(css).toMatch(/\.model-provider__head\[aria-expanded="true"\]\s*\{[^}]*background:\s*var\(--ui-surface-selected\);/s);
    expect(css).toMatch(/\.model-providers__filter:focus-visible[\s\S]*outline:\s*var\(--ui-focus-width\)\s+solid\s+var\(--ui-focus\);/);
  });

  it('defines compact 820px and phone 640px responsive stacking, safe-area padding and reduced-motion', () => {
    expect(css).toMatch(/@media\s*\(max-width:\s*820px\)/);
    expect(css).toMatch(/@media\s*\(max-width:\s*640px\)/);
    expect(css).toContain('env(safe-area-inset-bottom)');
    expect(css).toMatch(/\.model-choice-dialog/);
    expect(css).toMatch(/@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  });

  it('resets flex-basis on column-stacked search inputs so phone searchbox stays 40-52px instead of 200px tall', () => {
    const mobileBlockMatch = css.match(/@media\s*\(max-width:\s*640px\)\s*\{([\s\S]*?)\n\}/);
    expect(mobileBlockMatch, 'missing @media (max-width: 640px) block').not.toBeNull();
    const mobileBlock = mobileBlockMatch![1]!;
    const choiceSearchMobile = ruleBody(mobileBlock, '.model-choice__search');
    expect(choiceSearchMobile).toMatch(/flex\s*:\s*0\s+0\s+auto;|flex-basis\s*:\s*auto;/);
    expect(choiceSearchMobile).toMatch(/height\s*:\s*var\(--ui-control-height-(?:sm|md)\);/);
    expect(choiceSearchMobile).not.toMatch(/flex(?:-basis)?\s*:[^;]*200px/);

    const compactBlockMatch = css.match(/@media\s*\(max-width:\s*820px\)\s*\{([\s\S]*?)\n\}/);
    expect(compactBlockMatch, 'missing @media (max-width: 820px) block').not.toBeNull();
    const compactBlock = compactBlockMatch![1]!;
    const dirSearchMobile = ruleBody(compactBlock, '.model-providers__search-wrap');
    expect(dirSearchMobile).toMatch(/flex\s*:\s*0\s+0\s+auto;|flex-basis\s*:\s*auto;/);
  });
});
