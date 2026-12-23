import assert from 'node:assert/strict';
import test from 'node:test';
import { PNG } from 'pngjs';
import { checkGeometry, checkPixels, hasEntryViews, viewportImage } from './checks.mjs';

const header = {
  viewport: [1200, 800], theme: 'dark', avatar: 28, gap: 8, offset: 0,
  height: 44, appearance: 'none', selectedAppearance: 'none', overflow: 0,
  button: [700, 8, 112, 44], strip: [300, 0, 900, 60], visible: true,
};

test('measured header states before and after the spacing correction', () => {
  assert.deepEqual(checkGeometry('header', header), []);
  const old = { ...header, appearance: 'auto', selectedAppearance: 'auto',
    avatar: 24, gap: 0.0047, offset: 6.5, height: 48 };
  assert.deepEqual(checkGeometry('header', old), [
    'avatar-size', 'avatar-gap', 'avatar-offset', 'title-height', 'native-appearance',
  ]);
});

test('a connected phone fills the window and keeps its two controls inside it', () => {
  const after = { viewport: [390, 844], frameTop: 0, frameBottom: 844,
    controls: [[12, 792, 40, 40], [64, 791, 40, 40]], reachable: true, overflow: 0, visible: true };
  assert.deepEqual(checkGeometry('phone', after), []);
  for (const [width, height, bar, bottom, account, device] of [
    [375, 667, 95, 762, 711, 710], [390, 844, 95, 939, 888, 887],
    [820, 1024, 65, 1089, 1038, 1037], [821, 1024, 65, 1089, 1038, 1037],
  ]) {
    const before = { ...after, viewport: [width, height], frameTop: bar, frameBottom: bottom,
      controls: [[12, account, 40, 40], [64, device, 40, 40]], reachable: false };
    assert.ok(checkGeometry('phone', before).includes('footer-off-screen'));
  }
  assert.deepEqual(checkGeometry('phone', { ...after, frameTop: 95 }), ['frame-not-filling']);
  assert.deepEqual(checkGeometry('phone', { ...after, frameBottom: 800 }), ['frame-not-filling']);
  assert.ok(checkGeometry('phone', { ...after, reachable: false }).includes('footer-occluded'));
  assert.ok(checkGeometry('phone', { ...after, controls: [] }).length);
});

function pixels(scale, value) {
  const png = new PNG({width: 1200 * scale, height: 800 * scale});
  const fill = (x0, y0, w, h, v) => {
    for (let y = y0 * scale; y < (y0 + h) * scale; y++) {
      for (let x = x0 * scale; x < (x0 + w) * scale; x++) {
        const index = (y * png.width + x) * 4;
        png.data.fill(v, index, index + 3);
        png.data[index + 3] = 255;
      }
    }
  };
  fill(0, 0, 1200, 800, value);
  return { png, fill };
}

for (const scale of [1, 2]) {
  test(`only the measured WebView padding is removed at scale ${scale}`, () => {
    const {png, fill} = pixels(scale, 17);
    const scan = { ...header, chromeHeight: 28 };
    fill(0, 799, 300, 1, 80);
    fill(300, 12, 900, 14, 255);
    const extra = scan.chromeHeight * scale;
    const raw = {
      width: png.width, height: png.height + extra,
      data: Buffer.concat([png.data, Buffer.alloc(png.width * extra * 4, 255)]),
    };
    assert.deepEqual(checkPixels(raw, scan), ['wrong-image-size']);
    const image = viewportImage(raw, scan);
    assert.equal(image.height, png.height);
    assert.deepEqual(PNG.sync.read(PNG.sync.write(image)).data, png.data);
    assert.ok(checkPixels(image, scan).includes('white-band'));
    assert.equal(viewportImage(png, scan), png);
    const mismatch = { ...scan, chromeHeight: 20 };
    assert.equal(viewportImage(raw, mismatch), raw);
    assert.deepEqual(checkPixels(raw, mismatch), ['wrong-image-size']);
  });

  test(`uniform and header-only failures at scale ${scale}`, () => {
    const {png, fill} = pixels(scale, 17);
    assert.ok(checkPixels(png, header).includes('blank-window'));
    fill(0, 100, 180, 450, 210);
    fill(720, 15, 26, 26, 185);
    assert.deepEqual(checkPixels(png, header), []);
    fill(300, 12, 900, 14, 255);
    assert.ok(checkPixels(png, header).includes('white-band'));
    fill(300, 0, 900, 60, 17);
    fill(700, 8, 112, 44, 255);
    assert.ok(checkPixels(png, header).includes('white-band'));
  });
}

test('light theme can have a white background but requires visible title content', () => {
  const {png, fill} = pixels(1, 255);
  const light = { ...header, theme: 'light' };
  assert.ok(checkPixels(png, light).includes('blank-window'));
  fill(12, 90, 120, 340, 50);
  assert.ok(checkPixels(png, light).includes('empty-header'));
  fill(718, 14, 28, 28, 40);
  assert.deepEqual(checkPixels(png, light), []);
});

test('signed-out title clears the sidebar and the native title region, and the login action clears its prompt', () => {
  const red = { viewport: [1024, 653], insetToken: 16, gapToken: 8, visible: true,
    titleInset: 2, titleTopInWindow: 31, loginGap: 0, overflow: 0 };
  assert.deepEqual(checkGeometry('entry', red), ['title-inset', 'title-bar-overlap', 'login-gap']);
  assert.deepEqual(checkGeometry('entry', {...red, titleInset: 16, titleTopInWindow: 44, loginGap: 8}), []);
  assert.ok(checkGeometry('entry', {...red, visible: false}).includes('missing-page'));
});

test('the native window alone misses the 1024px sidebar regression', () => {
  const common = { visible: true, overflow: 0, insetToken: 16, gapToken: 8, loginGap: 12, titleTopInWindow: 28 };
  const first = { name: 'entry', scan: { ...common, viewport: [1180, 792], titleInset: 80 } };
  const small = { name: 'entry-1024x653', scan: { ...common, viewport: [1024, 653], titleInset: 2 } };
  assert.deepEqual(checkGeometry('entry', first.scan), ['title-bar-overlap']);
  assert.deepEqual(checkGeometry('entry', small.scan), ['title-inset', 'title-bar-overlap']);
  assert.equal(hasEntryViews([first]), false);
  assert.equal(hasEntryViews([small]), false);
  assert.equal(hasEntryViews([first, { ...small, scan: first.scan }]), false);
  assert.equal(hasEntryViews([first, small]), true);
});
