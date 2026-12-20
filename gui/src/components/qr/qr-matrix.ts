/**
 * Decision record (#1478 phone pairing QR, 2026-12-20):
 * - Encoding is local and offline: uqr (MIT, pinned, no dependencies, ships its LICENSE) builds the module matrix;
 *   nothing is sent to a QR service. Error correction M keeps a 200-character pairing link near version 10,
 *   which stays sharp on a laptop screen and survives a little glare.
 * - Decoding uses jsQR (Apache-2.0, pinned, no dependencies) on raw RGBA pixels. It runs the same code on every
 *   WebView (no BarcodeDetector branch) so the Safari 16 / Android WebView floor sees one path. Inverted codes
 *   are tried too, because a terminal with a dark theme may draw the CLI code light on dark.
 */
import { encode } from 'uqr';
import jsQR from 'jsqr';

export type QrMatrix = readonly (readonly boolean[])[];

export function qrMatrix(value: string): QrMatrix {
  return encode(value, { ecc: 'M', border: 0 }).data;
}

export function qrPath(matrix: QrMatrix, margin: number): string {
  const parts: string[] = [];
  matrix.forEach((row, y) => {
    row.forEach((dark, x) => {
      if (dark) parts.push(`M${x + margin} ${y + margin}h1v1h-1z`);
    });
  });
  return parts.join('');
}

export function decodeQrPixels(data: Uint8ClampedArray, width: number, height: number): string | null {
  return jsQR(data, width, height, { inversionAttempts: 'attemptBoth' })?.data ?? null;
}
