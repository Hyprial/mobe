/*
 * Decision record (GUI rework F, 2026-12-09): the application frame is the shell's (`app/shell/shell.css`); `app.css`
 * keeps the page styles.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const appCss = readFileSync(
  resolve(process.cwd(), 'src/styles/app.css'),
  'utf8',
);
const tokensCss = readFileSync(
  resolve(process.cwd(), 'src/styles/tokens.css'),
  'utf8',
);
const devIndexCss = readFileSync(
  resolve(process.cwd(), 'src/dev/dev-module-index.css'),
  'utf8',
);
const indexHtml = readFileSync(resolve(process.cwd(), 'index.html'), 'utf8');
const shellCss = readFileSync(
  resolve(process.cwd(), 'src/app/shell/shell.css'),
  'utf8',
);

function rule(source: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = source.match(new RegExp(`^\\s*${escaped}\\s*\\{([^}]*)\\}`, 'ms'));
  expect(match, `missing CSS rule for ${selector}`).not.toBeNull();
  return match?.[1] ?? '';
}

describe('safe R1 fixed-frame layout contract', () => {
  it('declares a bundled relative favicon for web and native packaging', () => {
    expect(indexHtml).toContain('<link rel="icon" href="./favicon.svg" />');
    expect(readFileSync(resolve(process.cwd(), 'public/favicon.svg'), 'utf8')).toContain("viewBox='0 0 32 32'");
  });

  it('caps the floating module index inside the tools panel at 1440', () => {
    const moduleDock = rule(devIndexCss, '.dev-module-dock');
    const moduleIndex = rule(devIndexCss, '.dev-module-index');
    const moduleEntry = rule(devIndexCss, '.dev-module-entry');

    expect(moduleDock).toMatch(/min-width\s*:\s*0\s*;/i);
    expect(moduleIndex).toMatch(/max-width\s*:\s*100%\s*;/i);
    expect(moduleIndex).toMatch(/overflow-x\s*:\s*auto/i);
    expect(moduleIndex).not.toMatch(/min\(760px/i);
    expect(moduleIndex).not.toMatch(/scroll-snap-type/i);
    expect(devIndexCss).toMatch(/\.dev-module-index:focus-visible/i);
    expect(moduleEntry).toMatch(/flex\s*:\s*0\s+0\s+auto\s*;/i);
  });

  it('keeps the floating layer out of the product layout rules', () => {
    const layer = rule(devIndexCss, '.dev-tools-layer');

    expect(layer).toMatch(/position\s*:\s*fixed\s*;/i);
    expect(layer).toMatch(/pointer-events\s*:\s*none\s*;/i);
    expect(devIndexCss).toMatch(/env\(safe-area-inset-bottom/i);
    expect(devIndexCss).not.toMatch(/\.(?:app|window|shell|main|content)\s*[,{\s]/);
    expect(devIndexCss).not.toMatch(/\.dev-preview-frame/);
  });

  it('keeps the scenario selectors inside the floating panel bounds', () => {
    const selector = rule(devIndexCss, '.dev-scenario select');

    expect(selector).toMatch(/min-width\s*:\s*0\s*;/i);
    expect(selector).toMatch(/max-width\s*:\s*220px\s*;/i);
    expect(devIndexCss).toMatch(/\.dev-scenario select:focus-visible/i);
  });

  it('uses a white page background without the blue-purple prototype wash', () => {
    const body = rule(tokensCss, 'body');

    expect(body).toMatch(/background(?:-color)?\s*:\s*(?:#fff(?:fff)?|white|var\(--ui-ground\))\s*;/i);
    expect(body).not.toMatch(/radial-gradient|linear-gradient/i);
  });

  it('keeps the app frame fixed and scrolls content inside at every width', () => {
    const frame = rule(shellCss, '.app-frame');
    const main = rule(shellCss, '.app-main');

    expect(frame).toMatch(/height\s*:\s*100dvh\s*;/i);
    expect(frame).toMatch(/min-height\s*:\s*0\s*;/i);
    expect(main).toMatch(/min-height\s*:\s*0\s*;/i);
    expect(main).toMatch(/overflow\s*:\s*auto\s*;/i);
  });

  it('does not replace the fixed frame with page growth on a phone', () => {
    const phoneRules = shellCss.slice(shellCss.search(/@media\s*\(max-width:\s*820px\)/i));

    expect(phoneRules).not.toMatch(/\.app-frame[^{}]*\{[^}]*(?:height\s*:\s*auto|height\s*:\s*100%|min-height\s*:\s*100dvh)/is);
    expect(phoneRules).not.toMatch(/\.app-main[^{}]*\{[^}]*overflow\s*:\s*(?:visible|hidden)\s*;/is);
  });

  it('lets chat fill the main workspace without a card frame', () => {
    const chatPage = rule(appCss, '.page-chat');
    const chatLayout = rule(appCss, '.chat-layout');

    expect(chatPage).toMatch(/height\s*:\s*100%\s*;/i);
    expect(chatPage).toMatch(/overflow\s*:\s*hidden\s*;/i);
    expect(chatLayout).toMatch(/width\s*:\s*100%\s*;/i);
    expect(chatLayout).toMatch(/height\s*:\s*100%\s*;/i);
    expect(chatLayout).toMatch(/margin\s*:\s*0\s*;/i);
    expect(chatLayout).toMatch(/border\s*:\s*0\s*;/i);
    expect(chatLayout).toMatch(/border-radius\s*:\s*0\s*;/i);
  });
});
