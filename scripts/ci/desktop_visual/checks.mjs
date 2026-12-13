function inside([x, y, w, h], width, height) {
  return x >= 0 && y >= 0 && w > 0 && h > 0 && x + w <= width + 1 && y + h <= height + 1;
}

export function hasEntryViews(samples) {
  return samples.some(s => s.name === 'entry' && s.scan) &&
    samples.some(s => s.name === 'entry-1024x653' && s.scan?.viewport[0] === 1024 && s.scan.viewport[1] === 653);
}

export function checkGeometry(kind, scan) {
  const failures = [];
  const [width, height] = scan.viewport;
  if (!scan.visible) failures.push('missing-page');
  if (scan.overflow > 1) failures.push('horizontal-overflow');
  if (kind === 'entry') {
    if (!(scan.insetToken > 0 && scan.titleInset >= scan.insetToken)) failures.push('title-inset');
    if (!(scan.titleTopInWindow >= 44)) failures.push('title-bar-overlap');
    if (!(scan.gapToken > 0 && scan.loginGap >= scan.gapToken)) failures.push('login-gap');
  }
  if (kind === 'header') {
    if (!(Math.abs(scan.avatar - 28) <= 1)) failures.push('avatar-size');
    if (!(Math.abs(scan.gap - 8) <= 1)) failures.push('avatar-gap');
    if (!(scan.offset <= 1)) failures.push('avatar-offset');
    if (!(Math.abs(scan.height - 44) <= 1)) failures.push('title-height');
    if ([scan.appearance, scan.selectedAppearance].some(value => value !== 'none')) {
      failures.push('native-appearance');
    }
    if (!inside(scan.button, width, height)) failures.push('clipped-header');
  }
  if (kind === 'phone') {
    if (!(scan.barBottom > 0 && scan.frameTop >= scan.barBottom - 1 && Math.abs(scan.frameBottom - height) <= 1)) {
      failures.push('host-bar-overflow');
    }
    if (scan.controls.length !== 2 || scan.controls.some(box => !inside(box, width, height) || box[1] < scan.barBottom)) {
      failures.push('footer-off-screen');
    }
    if (!scan.reachable) failures.push('footer-occluded');
  }
  return failures;
}

function luminance(png, x, y) {
  const pos = 4 * (y * png.width + x);
  const gray = (png.data[pos] + 2 * png.data[pos + 1] + png.data[pos + 2]) / 4;
  return 255 - (255 - gray) * png.data[pos + 3] / 255;
}

function region(png, viewport, [x, y, width, height]) {
  const sx = png.width / viewport[0];
  const sy = sx;
  const left = Math.max(0, Math.round(x * sx));
  const right = Math.min(png.width, Math.round((x + width) * sx));
  const bottom = Math.min(png.height, Math.round((y + height) * sy));
  let brightRun = 0, longest = 0, light = 0, dark = 0, count = 0;
  const histogram = new Uint32Array(256);
  for (let py = Math.max(0, Math.round(y * sy)); py < bottom; py++) {
    let whites = 0;
    for (let px = left; px < right; px++) {
      const value = luminance(png, px, py);
      histogram[Math.round(value)]++;
      count++;
      if (value >= 245) whites++;
      if (value >= 150) light++;
      if (value <= 128) dark++;
    }
    brightRun = whites >= 0.92 * (right - left) ? brightRun + 1 : 0;
    longest = Math.max(longest, brightRun);
  }
  const mode = histogram.indexOf(Math.max(...histogram));
  let varied = 0;
  for (const [value, samples] of histogram.entries()) {
    if (Math.abs(value - mode) >= 38) varied += samples;
  }
  return { whiteRows: longest / sy, light, dark, varied, count };
}

export function viewportImage(png, {viewport: [width, height], chromeHeight}) {
  if (!(width > 0 && height > 0 && chromeHeight > 0)) return png;
  const scale = png.width / width;
  const rows = Math.round(height * scale);
  if (rows >= png.height || png.height !== Math.round((height + chromeHeight) * scale)) return png;
  return {width: png.width, height: rows, data: png.data.subarray(0, rows * png.width * 4)};
}

export function checkPixels(png, scan) {
  const failures = [];
  const [width, height] = scan.viewport;
  if (!width || !height || png.width < 300 || png.height < 300 ||
      Math.abs(png.height - height * png.width / width) > 3) return ['wrong-image-size'];
  const all = region(png, scan.viewport, [0, 0, width, height]);
  if (all.varied < 0.0006 * all.count) failures.push('blank-window');
  if (scan.button) {
    const pill = region(png, scan.viewport, scan.button);
    const head = region(png, scan.viewport, scan.strip);
    if (scan.theme === 'dark' && (head.whiteRows >= 3 || pill.whiteRows >= 6)) {
      failures.push('white-band');
    }
    if ((scan.theme === 'dark' ? pill.light : pill.dark) < 0.008 * pill.count) failures.push('empty-header');
    if (scan.selected) {
      const row = region(png, scan.viewport, scan.selected);
      if (row.whiteRows >= 8) failures.push('white-band-selected-row');
    }
  }
  return failures;
}
