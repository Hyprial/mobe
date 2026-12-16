import { readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import postcss from 'postcss';

const sources = readdirSync('src', { recursive: true, encoding: 'utf8' })
  .filter(file => file.endsWith('.css'))
  .map(file => postcss.parse(readFileSync(resolve('src', file), 'utf8'), { from: file }));
const tokens = postcss.parse(readFileSync(resolve('src/styles/tokens.css'), 'utf8'));
const scope = /\.(?:app-(?:anchored|popover|account-menu)|ui-(?:popover-frame|menu)|notifications-popover)(?:\b|__)/;

it('defines component geometry as aliases of the shared scale', () => {
  const values = new Map<string, string>();
  tokens.walkDecls(decl => {
    if (/^--ui-(popover|menu)-/.test(decl.prop)) {
      expect(decl.value, decl.prop).not.toMatch(/[\d.]px\b|--ui-radius-xl\b/i);
    }
    values.set(decl.prop, decl.value);
  });
  for (const [name, scale] of Object.entries({
    'popover-radius': 'radius-md',
    'popover-padding': 'space-3',
    'popover-title-inset': 'space-5',
    'menu-item-inset': 'space-4',
    'menu-item-radius': 'radius-xs',
    'popover-shadow': 'shadow-popover',
  })) {
    expect(values.get('--ui-' + name), name).toBe('var(--ui-' + scale + ')');
  }
});

it('keeps frame and menu rules on semantic tokens including media overrides', () => {
  const errors: string[] = [];
  const seen = new Set<string>();
  for (const css of sources) {
    css.walkRules(rule => {
      if (!scope.test(rule.selector)) return;
      rule.walkDecls(decl => {
        const value = decl.value;
        const refs = [...value.matchAll(/var\(\s*(--[\w-]+)/g)].map(match => match[1]);
        if (/[\d.]px\b|--ui-radius-xl\b/i.test(value) ||
            refs.some(ref => !/^--ui-(popover|menu)-/.test(ref))) {
          errors.push(rule.selector + ' ' + decl.toString());
        }
        for (const ref of refs) seen.add(ref);
      });
    });
  }
  for (const name of ['popover-radius', 'popover-padding', 'popover-title-inset', 'menu-item-radius', 'menu-item-inset']) {
    if (!seen.has('--ui-' + name)) errors.push('missing ' + name);
  }
  expect(errors).toEqual([]);
});
