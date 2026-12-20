/**
 * Decision record (#1478 phone pairing QR, 2026-12-20):
 * - Draws the matrix as one SVG path with a four-module quiet zone, in `--ui-qr-dark` on `--ui-qr-light`, which every
 *   theme keeps black on white: a phone camera needs that contrast in dark mode too.
 * - `dimmed` greys the code out (an expired pairing session) while keeping its size, so the layout does not jump.
 */
import { useMemo } from 'react';
import { qrMatrix, qrPath } from './qr-matrix';

const MARGIN = 4;

export interface QrCodeProps {
  readonly value: string;
  readonly label: string;
  readonly size?: number;
  readonly dimmed?: boolean;
  readonly className?: string;
}

export function QrCode({ value, label, size = 232, dimmed = false, className }: QrCodeProps) {
  const { path, extent } = useMemo(() => {
    const matrix = qrMatrix(value);
    return { path: qrPath(matrix, MARGIN), extent: matrix.length + MARGIN * 2 };
  }, [value]);
  return (
    <svg
      className={['qr-code', dimmed ? 'qr-code--dimmed' : '', className ?? ''].filter(Boolean).join(' ')}
      role="img"
      aria-label={label}
      width={size}
      height={size}
      viewBox={`0 0 ${extent} ${extent}`}
      shapeRendering="crispEdges"
    >
      <rect width={extent} height={extent} style={{ fill: 'var(--ui-qr-light)' }} />
      <path d={path} style={{ fill: 'var(--ui-qr-dark)' }} opacity={dimmed ? 0.18 : 1} />
    </svg>
  );
}
