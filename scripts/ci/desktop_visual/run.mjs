import { cleanupWdioSession, createTauriCapabilities, startWdioSession } from '@wdio/tauri-service';
import { PNG } from 'pngjs';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { checkGeometry, checkPixels, hasEntryViews, viewportImage } from './checks.mjs';

const [app, output, current, previous] = process.argv.slice(2);
const results = { source: process.env.GITHUB_SHA, capture: 'WKWebView', samples: [], failures: [] };
const controls = previous ? ['header', 'phone'] : [];
const save = () => writeFileSync(join(output, 'results.json'), JSON.stringify(results, null, 2));
const fail = (name, reason) => results.failures.push({ name, reason });
const cssSize = () => [innerWidth, innerHeight];
const measure = kind => {
  const element = selector => document.querySelector(selector);
  const box = el => {
    const {x, y, width, height} = el.getBoundingClientRect();
    return [x, y, width, height];
  };
  const visible = el => el instanceof HTMLElement && el.clientHeight > 0 && el.clientWidth > 0 &&
    getComputedStyle(el).visibility === 'visible' && Number(getComputedStyle(el).opacity) > 0;
  const frame = element('.app-frame');
  const unavailable = element('[data-page="bootstrap-unavailable"], .bootstrap-transition');
  const scan = {
    viewport: [innerWidth, innerHeight], theme: document.documentElement.dataset.theme,
    overflow: document.documentElement.scrollWidth - innerWidth,
    visible: visible(frame) && !unavailable && Boolean(frame?.innerText.trim()),
  };
  if (kind === 'entry') {
    const page = element('.app-main [data-page="chat"]');
    const title = page?.querySelector('.ui-page-header__title');
    const sidebar = element('.app-sidebar');
    const prompt = page?.querySelector('.first-use-welcome__cue, .ui-state');
    const login = [...(page?.querySelectorAll('button') ?? [])].find(el => el.textContent.trim() === '去登录');
    const token = key => Number.parseFloat(getComputedStyle(frame).getPropertyValue(key));
    scan.insetToken = token('--ui-space-4');
    scan.gapToken = token('--ui-space-2');
    scan.visible = scan.visible && [title, sidebar, prompt, login].every(visible);
    if (scan.visible) {
      scan.titleInset = title.getBoundingClientRect().left - sidebar.getBoundingClientRect().right;
      scan.titleTop = title.getBoundingClientRect().top;
      scan.loginGap = login.getBoundingClientRect().top - prompt.getBoundingClientRect().bottom;
    }
  }
  if (kind === 'header') {
    const button = element('button.chat-view__subject');
    const selected = element('.recents .ui-list-row.is-selected');
    const avatar = button.querySelector('.ui-avatar').getBoundingClientRect();
    const title = button.querySelector('.chat-view__subject-name').getBoundingClientRect();
    const style = el => getComputedStyle(el).appearance || getComputedStyle(el).webkitAppearance;
    Object.assign(scan, {
      avatar: avatar.width, gap: title.left - avatar.right,
      offset: Math.abs(title.top + title.height / 2 - avatar.top - avatar.height / 2),
      appearance: style(button), selectedAppearance: style(selected),
      height: button.getBoundingClientRect().height, button: box(button),
      strip: box(element('.chat-view__head')), selected: box(selected),
      visible: scan.visible && visible(button) && visible(selected) && Boolean(title.width),
    });
  }
  if (kind === 'phone') {
    const bar = element('.mobile-shell__bar');
    const actions = [element('.app-sidebar__account'), element('.app-sidebar__footer [aria-label^="设备"]')];
    Object.assign(scan, {
      barBottom: bar.getBoundingClientRect().bottom,
      frameTop: frame.getBoundingClientRect().top, frameBottom: frame.getBoundingClientRect().bottom,
      controls: actions.map(box), reachable: actions.every(el => {
        const [x, y, w, h] = box(el);
        return visible(el) && !el.disabled && el.contains(document.elementFromPoint(x + w / 2, y + h / 2));
      }),
      visible: scan.visible && visible(bar),
    });
  }
  return scan;
};

async function resize(browser, width, height) {
  for (let attempt = 0; attempt < 4; attempt++) {
    const [w, h] = await browser.execute(cssSize);
    if (w === width && h === height) return;
    const outer = await browser.getWindowRect();
    await browser.setWindowSize(outer.width + width - w, outer.height + height - h);
    await wait(400);
  }
  const actual = await browser.execute(cssSize);
  if (actual[0] !== width || actual[1] !== height) {
    console.log('Requested CSS viewport', width, height, 'actual', actual);
    throw new Error('viewport-mismatch');
  }
}

async function capture(browser, name, scan) {
  const raw = Buffer.from(await browser.takeScreenshot(), 'base64');
  const source = PNG.sync.read(raw);
  const png = scan ? viewportImage(source, scan) : source;
  const removedRows = source.height - png.height;
  const bytes = removedRows ? PNG.sync.write(png) : raw;
  writeFileSync(join(output, name + '.png'), bytes);
  return {png, removedRows, hash: createHash('sha256').update(bytes).digest('hex')};
}

async function record(browser, kind, name, baseline, expectedTheme) {
  await browser.waitUntil(async () => browser.execute(() => document.fonts.status === 'loaded'), {timeout: 15000});
  await wait(500);
  const scan = await browser.execute(measure, kind);
  const rect = await browser.getWindowRect();
  scan.chromeHeight = Math.max(0, rect.height - scan.viewport[1]);
  if (kind === 'entry' && Number.isFinite(scan.titleTop)) scan.titleTopInWindow = scan.titleTop + scan.chromeHeight;
  const {png, hash, removedRows} = await capture(browser, name, scan);
  const issues = [...checkGeometry(kind, scan), ...checkPixels(png, scan)];
  if (expectedTheme && scan.theme !== expectedTheme) issues.push('wrong-theme');
  const sample = {name, baseline, scan, png: name + '.png', sha256: hash, removedRows, issues};
  results.samples.push(sample);
  if (baseline) {
    const expected = kind === 'header' ? 'avatar-gap' : 'footer-off-screen';
    if (!issues.includes(expected)) fail(name, 'missing-negative-control');
  } else {
    for (const issue of issues) fail(name, issue);
  }
  save();
  console.log(name, scan.viewport.join('x'), issues.join(',') || 'PASS');
}

async function waitFor(browser, selector) {
  await browser.waitUntil(async () => {
    try {
      return await browser.execute(s => Boolean(document.querySelector(s)), selector);
    } catch {
      return false;
    }
  }, {timeout: 180000, interval: 400, timeoutMsg: 'page-not-ready'});
}

async function exercise(browser, kind, tag, baseline) {
  await waitFor(browser, '.app-frame');
  if (kind === 'entry') {
    if (!existsSync(join(process.env.XDG_CONFIG_HOME, 'mobe/install.json'))) throw new Error('missing-receipt');
    await waitFor(browser, '.first-use-welcome__cue, .page[data-page="chat"] .ui-state');
    await record(browser, kind, tag, false);
    await resize(browser, 1024, 653);
    await record(browser, kind, 'entry-1024x653', false);
  } else if (kind === 'header') {
    const conversation = '.recents [data-conversation-id="c.defaultconversationaaaaaaa"] button';
    await waitFor(browser, conversation);
    await browser.execute(selector => document.querySelector(selector).click(), conversation);
    await waitFor(browser, 'button.chat-view__subject .chat-view__subject-name');
    await waitFor(browser, '.recents .ui-list-row.is-selected');
    for (const width of [1200, 1440]) {
      await resize(browser, width, 800);
      for (const theme of ['light', 'dark']) {
        await browser.execute(wanted => {
          if (document.documentElement.dataset.theme !== wanted) {
            document.querySelector('.app-sidebar__toolbar button').click();
          }
        }, theme);
        await browser.waitUntil(async () =>
          (await browser.execute(() => document.documentElement.dataset.theme)) === theme, {timeout: 5000});
        await record(browser, kind, [tag, theme, width].join('-'), baseline, theme);
      }
    }
  } else {
    await waitFor(browser, '[data-mobile-shell="connected"] .app-sidebar__account');
    for (const [width, height] of [[390, 844], [375, 667], [820, 1024], [821, 1024]]) {
      for (const available of [height, height - 260]) {
        await resize(browser, width, available);
        await record(browser, kind, tag + '-' + width + 'x' + available, baseline);
      }
    }
  }
}

async function runCase(kind, source, baseline) {
  const tag = (baseline ? 'before-' : '') + kind;
  const scratch = mkdtempSync('/private/tmp/mv-');
  for (const [variable, dir] of Object.entries({
    XDG_CONFIG_HOME: 'cfg', XDG_DATA_HOME: 'data', XDG_CACHE_HOME: 'cache', TMPDIR: 'tmp',
    UV_TOOL_DIR: 'tools', UV_PYTHON_INSTALL_DIR: 'py', UV_INSTALL_DIR: 'bin', UV_TOOL_BIN_DIR: 'bin',
    UV_CACHE_DIR: 'uv',
  })) {
    process.env[variable] = join(scratch, dir);
    mkdirSync(process.env[variable], {recursive: true, mode: 0o700});
  }
  if (kind !== 'entry') {
    process.env.MOBE_SHELL_LAUNCHER = resolve('source-gui.sh');
    process.env.VISUAL_SOURCE = source;
    process.env.MOBE_HOME = join(scratch, 'home');
    process.env.HARNESS_STATE_DIR = join(scratch, 'state');
    for (const path of [process.env.MOBE_HOME, process.env.HARNESS_STATE_DIR]) mkdirSync(path, {mode: 0o700});
  }
  if (kind === 'phone') process.env.MOBE_VISUAL_PHONE = '1';
  else delete process.env.MOBE_VISUAL_PHONE;
  let browser;
  let stage = 'webdriver-start';
  try {
    const options = {driverProvider: 'embedded', logLevel: 'error', startTimeout: 90000};
    const capabilities = createTauriCapabilities(app, options);
    browser = await startWdioSession(capabilities, options);
    stage = 'page-or-layout';
    console.log(tag, 'screen', await browser.execute(() => [screen.width, screen.height, innerWidth, innerHeight]));
    await exercise(browser, kind, tag, baseline);
  } catch (error) {
    const reason = ['viewport-mismatch', 'missing-receipt'].includes(error.message) ? error.message : stage;
    fail(tag, reason);
    if (browser) {
      try {
        const {hash} = await capture(browser, tag + '-failure');
        const viewport = await browser.execute(cssSize);
        results.samples.push({name: tag, baseline, viewport, png: tag + '-failure.png', sha256: hash});
      } catch {
        fail(tag, 'capture-failed');
      }
    }
  } finally {
    if (browser) await cleanupWdioSession(browser).catch(() => fail(tag, 'webdriver-cleanup'));
    save();
  }
}

if (process.env.PROBE_ENVIRONMENT !== 'github-hosted' || process.platform !== 'darwin' || process.arch !== 'arm64') {
  throw new Error('Hosted macOS arm64 required');
}
for (const kind of ['entry', 'header', 'phone']) await runCase(kind, current, false);
for (const kind of controls) await runCase(kind, previous, true);
if (results.samples.length !== (previous ? 26 : 14) || !hasEntryViews(results.samples)) {
  fail('coverage', 'missing-samples');
}
save();
if (results.failures.length) {
  console.error(JSON.stringify(results.failures));
  process.exitCode = 1;
}
