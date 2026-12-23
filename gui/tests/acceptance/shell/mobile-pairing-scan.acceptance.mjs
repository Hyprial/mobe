/**
 * Run against the production build from `npm --prefix gui run build`.
 * The mobile bridge records calls, while the production scanner decodes real video and image pixels.
 * An optional MOBE_SCAN_SCREENSHOTS directory receives the visual evidence.
 */
import assert from 'node:assert/strict';
import { mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { devices } from 'playwright-core';
import { encode } from 'uqr';
import { preview } from 'vite';
import { launchBrowser } from '../support/browser.mjs';

const guiRoot = fileURLToPath(new URL('../../../', import.meta.url));
const repository = new URL('../../../../', import.meta.url);
const nativeConfig = (platform) => readJson(new URL(`clients/native/src-tauri/tauri.${platform}.conf.json`, repository));
const shots = process.env.MOBE_SCAN_SCREENSHOTS;
const portrait = { width: 375, height: 812 };
const landscape = { width: 812, height: 375 };
const corner = { x: 220, y: 16, moduleSize: 2 };
const scanTitle = '扫描配对二维码';
const scanHint = '对准电脑上的配对二维码。';
const noQr = '图片里没找到二维码。请换一张清晰的图片。';
const expired = '这个配对二维码已过期。请在电脑上重新生成后再扫。';

async function readJson(file) {
  return JSON.parse(await readFile(file, 'utf8'));
}

function mobileFixture({ example, matrix, scene, denied, corner }) {
  let state = { status: 'unpaired', hosts: [] };
  const calls = [];
  const streams = [];
  const violations = [];
  const evidence = { calls, streams, violations, now: example.expiresAtMs };
  window.scanEvidence = evidence;
  Date.now = () => evidence.now;
  document.addEventListener('securitypolicyviolation', (event) => violations.push(event.violatedDirective));
  window.__MOBE_MOBILE_BRIDGE__ = {
    shellState: async () => state,
    invoke: async () => { throw new Error('Unexpected daemon request'); },
    importIntro: async (...args) => { calls.push(['intro', ...args]); return state; },
    startPairing: async (...args) => {
      calls.push(['start', ...args]);
      state = { status: 'pairing_pending', targetHost: example.targetHost, installationName: args[2],
        expiresAtMs: example.expiresAtMs, daemonVersion: '0.5.6', hosts: [] };
      return state;
    },
    pollPairing: async () => state,
  };

  navigator.mediaDevices.getUserMedia = async () => {
    if (denied) throw new DOMException('Camera denied in the fixture', 'NotAllowedError');
    const source = document.createElement('canvas');
    source.width = 640;
    source.height = 480;
    const context = source.getContext('2d');
    const stream = source.captureStream(15);
    const fill = (color, ...rect) => {
      context.fillStyle = color;
      context.fillRect(...rect);
    };
    function drawCode(left, top, moduleSize) {
      context.fillStyle = '#111518';
      for (const [y, row] of matrix.entries()) {
        for (const [x, dark] of row.entries()) {
          if (dark) context.fillRect(left + x * moduleSize, top + y * moduleSize, moduleSize, moduleSize);
        }
      }
    }

    if (scene === 'white' || scene === 'corner') {
      fill('#fff', 0, 0, 640, 480);
      if (scene === 'corner') drawCode(corner.x, corner.y, corner.moduleSize);
    } else {
      const center = scene === 'wide' ? 216 : 231;
      const wall = context.createLinearGradient(0, 0, 0, 480);
      wall.addColorStop(0, '#929da1');
      wall.addColorStop(1, '#465764');
      fill(wall, 0, 0, 640, 480);
      fill('#181d23', 178, center - 109, 284, 221);
      fill('#48545f', 185, center - 102, 270, 194);
      fill('#a9bfd0', 231, center - 65, 178, 130);
      fill('#f0f4f8', 248, center - 57, 144, 114);
      context.filter = 'blur(3px)';
      drawCode(320 - matrix.length / 2, center - matrix.length / 2, 1);
      context.filter = 'none';
      fill('#293340', 292, center + 112, 56, 36);
      fill('#273039', 263, center + 148, 114, 8);
    }
    const [track] = stream.getVideoTracks();
    const heartbeat = setInterval(() => {
      if (track.readyState === 'ended') clearInterval(heartbeat);
      else fill(scene === 'white' || scene === 'corner' ? '#fff' : '#465764', 639, 479, 1, 1);
    }, 100);
    streams.push(stream);
    return stream;
  };
}

async function selectPhoto(page, matrix, percentage = 15) {
  const png = await page.evaluate(async ({ matrix, percentage }) => {
    const canvas = document.createElement('canvas');
    canvas.width = 4032;
    canvas.height = 3024;
    const context = canvas.getContext('2d');
    context.fillStyle = 'white';
    context.fillRect(0, 0, canvas.width, canvas.height);
    if (matrix) {
      const size = Math.round(canvas.width * percentage / 100);
      const edge = (module) => Math.round(size * module / matrix.length);
      context.fillStyle = 'black';
      for (const [y, row] of matrix.entries()) {
        for (const [x, dark] of row.entries()) {
          if (dark) context.fillRect(2540 + edge(x), 1700 + edge(y), edge(x + 1) - edge(x), edge(y + 1) - edge(y));
        }
      }
    }
    return canvas.toDataURL('image/png').split(',')[1];
  }, { matrix, percentage });
  const [picker] = await Promise.all([
    page.waitForEvent('filechooser'), page.getByRole('button', { name: '从相册选择' }).click(),
  ]);
  const input = picker.element();
  assert.equal(await input.getAttribute('accept'), 'image/*');
  assert.equal(await input.getAttribute('capture'), null);
  assert.equal(await input.getAttribute('tabindex'), '-1');
  const anchor = await input.boundingBox();
  const button = await page.getByRole('button', { name: '从相册选择' }).boundingBox();
  assert.ok(anchor && anchor.width > 0 && anchor.height > 0 && anchor.x >= button.x && anchor.y >= button.y
    && anchor.x + anchor.width <= button.x + button.width && anchor.y + anchor.height <= button.y + button.height);
  await picker.setFiles({ name: 'pairing.png', mimeType: 'image/png', buffer: Buffer.from(png, 'base64') });
}

async function openScanner(page) {
  await page.getByRole('button', { name: '扫码配对' }).click();
  return page.getByRole('dialog', { name: scanTitle });
}

async function waitForVideo(page, streams = 1) {
  await page.waitForFunction((n) => {
    const video = document.querySelector('video');
    return window.scanEvidence.streams.length === n && video?.videoWidth === 640
      && video.readyState >= 2 && video.getVideoPlaybackQuality().totalVideoFrames > 0;
  }, streams);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

async function returned(page, historyLength) {
  await page.getByRole('dialog', { name: scanTitle }).waitFor({ state: 'detached' });
  await page.waitForFunction(() => history.state?.origin === 'pairing' && !history.state.mobePairingScan);
  assert.equal(new URL(page.url()).hash, '#pairing');
  assert.equal(await page.evaluate(() => history.length), historyLength + 1);
  assert.equal(await page.evaluate(() => window.scanEvidence.streams.every((stream) =>
    stream.getVideoTracks().every((track) => track.readyState === 'ended'))), true);
}

async function assertLayout(page, viewport, insets) {
  const dialog = page.getByRole('dialog', { name: scanTitle });
  assert.deepEqual(await dialog.boundingBox(), { x: 0, y: 0, ...viewport });
  assert.deepEqual(await dialog.locator('video').boundingBox(), { x: 0, y: 0, ...viewport });
  const close = await dialog.getByRole('button', { name: '关闭相机' }).boundingBox();
  const picker = await dialog.getByRole('button', { name: '从相册选择' }).boundingBox();
  for (const box of [close, picker]) {
    assert.ok(box.width >= 44 && box.height >= 44, JSON.stringify(box));
    assert.ok(box.x >= insets.left && box.y >= insets.top && box.x + box.width <= viewport.width - insets.right
      && box.y + box.height <= viewport.height - insets.bottom, JSON.stringify(box));
  }
  const content = dialog.locator('.qr-scanner__content');
  assert.equal(await content.evaluate((el) => el.scrollHeight - el.clientHeight), 0);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), viewport.width);
  const frame = await dialog.locator('.qr-scanner__frame').boundingBox();
  const controls = await dialog.locator('.qr-scanner__controls').boundingBox();
  assert.ok(frame.y > close.y + close.height && frame.y + frame.height < controls.y, JSON.stringify({ frame, controls, close }));
  return frame;
}

function luminance(rgb) {
  const weights = [0.2126, 0.7152, 0.0722];
  return rgb.reduce((total, value, index) => {
    const channel = value / 255;
    return total + weights[index] * (channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4);
  }, 0);
}

async function sampleContrast(page, locator, frame, button = false) {
  const box = await locator.boundingBox();
  const foreground = await locator.evaluate((element, button) => {
    const color = getComputedStyle(element).color;
    element.style.setProperty(button ? 'color' : 'visibility', button ? 'transparent' : 'hidden');
    return color.match(/\d+/g).slice(0, 3).map(Number);
  }, button);
  try {
    const screenshot = await page.screenshot();
    const pixels = await page.evaluate(async ({ screenshot, box, frame, button }) => {
      const image = new Image();
      image.src = `data:image/png;base64,${screenshot}`;
      await image.decode();
      const canvas = document.createElement('canvas');
      canvas.width = image.width;
      canvas.height = image.height;
      const context = canvas.getContext('2d');
      context.drawImage(image, 0, 0);
      const sample = (x, y) => Array.from(context.getImageData(x, y, 1, 1).data.slice(0, 3));
      const area = button ? { x: box.x + box.width / 4, y: box.y + box.height / 4, width: box.width / 2, height: box.height / 2 } : box;
      return { backdrop: Array.from(context.getImageData(Math.floor(area.x), Math.floor(area.y),
        Math.ceil(area.width), Math.ceil(area.height)).data), top: sample(0, 0),
      frame: sample(Math.floor(frame.x + frame.width / 2), Math.floor(frame.y + frame.height - 8)), bottom: sample(0, image.height - 1) };
    }, { screenshot: screenshot.toString('base64'), box, frame, button });
    let lowest = Infinity;
    const ink = luminance(foreground);
    for (let i = 0; i < pixels.backdrop.length; i += 4) {
      const background = luminance(pixels.backdrop.slice(i, i + 3));
      lowest = Math.min(lowest, (Math.max(ink, background) + 0.05) / (Math.min(ink, background) + 0.05));
    }
    return { contrast: lowest, top: pixels.top, frame: pixels.frame, bottom: pixels.bottom };
  } finally {
    await locator.evaluate((element, button) => element.style.removeProperty(button ? 'color' : 'visibility'), button);
  }
}

test('mobile scan and gallery use the full pixel source under the packaged CSP', async (t) => {
  const ios = await nativeConfig('ios');
  const android = await nativeConfig('android');
  const csp = ios.app.security.csp;
  assert.equal(csp, android.app.security.csp);
  const contract = await readJson(new URL('contract/daemon-request/openapi.json', repository));
  const example = contract.paths['/daemon/request/mobile.pair.create'].post.responses['200']
    .content['application/json'].schema.examples[0];
  const matrix = encode(example.pairingLink, { ecc: 'M', border: 0 }).data;
  const server = await preview({ configFile: false, root: guiRoot,
    preview: { host: '127.0.0.1', port: 0, headers: { 'Content-Security-Policy': csp } } });
  t.after(() => server.close());
  const url = server.resolvedUrls.local[0];
  const browser = await launchBrowser();
  t.after(() => browser.close());
  t.diagnostic(`Chromium ${browser.version()}`);
  if (shots) await mkdir(shots, { recursive: true });

  async function shot(page, file) {
    if (shots) await page.screenshot({ path: join(shots, `${file}.png`), animations: 'disabled' });
  }

  async function openPage(subtest, { viewport = portrait, colorScheme = 'light', scene = 'normal', denied = false } = {}) {
    const page = await browser.newPage({ ...devices['iPhone 13'], viewport, colorScheme, deviceScaleFactor: 1, reducedMotion: 'reduce' });
    page.setDefaultTimeout(8000);
    const insets = viewport === portrait ? { top: 44, bottom: 34, left: 0, right: 0 }
      : { top: 0, bottom: 21, left: 44, right: 44 };
    const errors = { console: [], page: [], failed: [], external: [] };
    subtest.after(() => page.close());
    page.on('console', (m) => { if (m.type() === 'error') errors.console.push(m.text()); });
    page.on('pageerror', (error) => errors.page.push(error.message));
    page.on('requestfailed', (request) => errors.failed.push(request.resourceType()));
    page.on('request', (request) => {
      if (/^https?:/.test(request.url()) && new URL(request.url()).origin !== new URL(url).origin) errors.external.push(request.resourceType());
    });
    await page.addInitScript(mobileFixture, { example, matrix, scene, denied, corner });
    const session = await page.context().newCDPSession(page);
    await session.send('Emulation.setSafeAreaInsetsOverride', { insets });
    const response = await page.goto(url);
    assert.equal(response.headers()['content-security-policy'], csp);
    await page.getByRole('heading', { name: '配对并连接目标电脑' }).waitFor();
    await page.waitForFunction((theme) => document.documentElement.dataset.theme === theme, colorScheme);
    await page.evaluate(() => {
      history.replaceState({ origin: 'previous' }, '', '#previous');
      history.pushState({ origin: 'pairing' }, '', '#pairing');
    });
    const historyLength = await page.evaluate(() => history.length);
    const assertClean = async () => {
      assert.deepEqual(errors, { console: [], page: [], failed: [], external: [] });
      assert.deepEqual(await page.evaluate(() => window.scanEvidence.violations), []);
    };
    return { page, insets, historyLength, assertClean };
  }

  for (const colorScheme of ['light', 'dark']) {
    await t.test(`${colorScheme} layout, gallery retry and system Back`, async (subtest) => {
      const { page, insets, historyLength, assertClean } = await openPage(subtest, { colorScheme });
      assert.equal(await page.locator('.bootstrap-card__body code').textContent(), 'mobe mobile pair');
      await shot(page, `01-unpaired-${colorScheme}`);
      await openScanner(page);
      await waitForVideo(page);
      await page.getByText(scanHint).waitFor();
      await assertLayout(page, portrait, insets);
      await shot(page, `02-scanning-${colorScheme}`);
      await selectPhoto(page, null);
      await page.getByRole('alert').getByText(noQr).waitFor();
      await shot(page, `04-image-no-qr-${colorScheme}`);
      await page.goBack();
      await returned(page, historyLength);
      await assertClean();

      const denied = await openPage(subtest, { colorScheme, denied: true });
      await openScanner(denied.page);
      await denied.page.getByRole('heading', { name: '没有相机权限' }).waitFor();
      await shot(denied.page, `03-camera-denied-${colorScheme}`);
      await denied.assertClean();
    });
  }

  await t.test('landscape keeps the frame, hint and controls apart', async (subtest) => {
    const { page, insets, historyLength, assertClean } = await openPage(subtest, { viewport: landscape, scene: 'wide' });
    await openScanner(page);
    await waitForVideo(page);
    await assertLayout(page, landscape, insets);
    await shot(page, '05-landscape-light');
    await page.keyboard.press('Escape');
    await returned(page, historyLength);
    await assertClean();
  });

  for (const viewport of [portrait, landscape]) {
    await t.test(`white camera contrast at ${viewport.width}×${viewport.height}`, async (subtest) => {
      const { page, insets, assertClean } = await openPage(subtest, { viewport, scene: 'white' });
      await openScanner(page);
      await waitForVideo(page);
      const frame = await assertLayout(page, viewport, insets);
      const hint = await sampleContrast(page, page.getByText(scanHint), frame);
      assert.ok(hint.top.every((value) => value >= 149 && value <= 157), JSON.stringify(hint));
      assert.ok(hint.frame.every((value) => value >= 250), JSON.stringify(hint));
      assert.ok(hint.bottom.every((value) => value < hint.top[0]), JSON.stringify(hint));
      await selectPhoto(page, null);
      await page.getByText(noQr).waitFor();
      await page.mouse.move(0, 0);
      const error = await sampleContrast(page, page.getByText(noQr), frame);
      const close = await sampleContrast(page, page.getByRole('button', { name: '关闭相机' }), frame, true);
      const gallery = await sampleContrast(page, page.getByRole('button', { name: '从相册选择' }), frame, true);
      subtest.diagnostic(JSON.stringify({ hint, error, close: close.contrast, gallery: gallery.contrast }));
      for (const sample of [hint, error, gallery]) assert.ok(sample.contrast >= 4.5, JSON.stringify(sample));
      assert.ok(close.contrast >= 3, JSON.stringify(close));
      if (viewport === portrait) await shot(page, '06-camera-bright-light');
      await assertClean();
    });
  }

  await t.test('camera decodes a QR code wholly above the frame', async (subtest) => {
    const { page, insets, historyLength, assertClean } = await openPage(subtest, { scene: 'corner' });
    await openScanner(page);
    await waitForVideo(page);
    const frame = await assertLayout(page, portrait, insets);
    const scale = portrait.height / 480;
    const offsetX = (640 * scale - portrait.width) / 2;
    const codeSize = matrix.length * corner.moduleSize;
    const qrBox = { left: corner.x * scale - offsetX, right: (corner.x + codeSize) * scale - offsetX,
      top: corner.y * scale, bottom: (corner.y + codeSize) * scale };
    assert.ok(qrBox.left >= 0 && qrBox.right <= portrait.width && qrBox.bottom < frame.y, JSON.stringify({ qrBox, frame }));
    await page.getByText(expired).waitFor();
    await shot(page, '07-camera-qr-outside-light');
    await page.getByRole('button', { name: '关闭相机' }).click();
    await returned(page, historyLength);
    await page.evaluate((now) => { window.scanEvidence.now = now; }, example.expiresAtMs - 60_000);
    await openScanner(page);
    await page.getByRole('heading', { name: '等待目标电脑确认' }).waitFor();
    await returned(page, historyLength);
    assert.deepEqual(await page.evaluate(() => window.scanEvidence.calls), [
      ['intro', example.introCode, null], ['start', example.targetHost, example.pairingCode, 'iPhone'],
    ]);
    subtest.diagnostic(JSON.stringify({ qrBox, frame }));
    await assertClean();
  });

  await t.test('4032×3024 photos decode a small QR and pair without camera permission', async (subtest) => {
    const { page, historyLength, assertClean } = await openPage(subtest, { denied: true });
    await openScanner(page);
    await page.getByRole('heading', { name: '没有相机权限' }).waitFor();
    const expiredResult = page.getByText(expired);
    const noQrResult = page.getByText(noQr);
    await expiredResult.or(noQrResult).waitFor({ state: 'hidden' });
    await selectPhoto(page, matrix, 15);
    await expiredResult.waitFor();
    await selectPhoto(page, matrix, 3);
    await expiredResult.waitFor({ state: 'hidden' });
    await noQrResult.waitFor();
    subtest.diagnostic('4032×3024 PNG: 15% (605 px) decoded, 3% (121 px) rejected');
    assert.deepEqual(await page.evaluate(() => window.scanEvidence.calls), []);
    await page.evaluate((now) => { window.scanEvidence.now = now; }, example.expiresAtMs - 60_000);
    await selectPhoto(page, matrix);
    await noQrResult.waitFor({ state: 'hidden' });
    await page.getByRole('heading', { name: '等待目标电脑确认' }).waitFor();
    await returned(page, historyLength);
    assert.deepEqual(await page.evaluate(() => window.scanEvidence.calls), [
      ['intro', example.introCode, null], ['start', example.targetHost, example.pairingCode, 'iPhone'],
    ]);
    await assertClean();
  });
});
