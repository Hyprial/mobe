/**
 * Decision record (GUI rework F, 2026-12-08):
 * - Paper mobé (D12): flat body, bud and offset shadow one step deeper, white eyes, no gradient, highlight, stroke
 *   or circle background. Geometry is copied from the prototype `Av` component (current.html, 2026-12-07).
 * - Colours come only from --ui-mobe-* tokens through inline `fill` styles; the SVG carries no colour literal.
 * - Motion classes (.mobe-f body, .mobe-e eyes, .mobe-u bud) are animated in avatar.css, only without reduced motion.
 */
import type { AvatarActivity, MobeHue, MobeLook, MobeShape } from './looks';

const BODY: Readonly<Record<MobeShape, string>> = {
  oval: 'M23 91 C23 70 44 59 72 59 C100 59 121 70 121 91 C121 111 101 121 72 121 C43 121 23 111 23 91 Z',
  triangle: 'M58 62 C65 51 78 51 86 62 C99 76 108 92 113 105 C118 117 109 124 96 124 H48 C35 124 26 117 31 105 C36 92 46 76 58 62 Z',
  bean: 'M28 89 C32 70 46 60 58 65 C70 70 68 88 79 90 C90 92 94 76 106 78 C121 80 124 96 115 109 C103 127 77 127 58 122 C36 116 24 106 28 89 Z',
  droplet: 'M48 65 C58 59 72 63 86 72 C103 83 113 91 112 103 C111 118 96 125 79 125 C57 125 41 114 36 97 C32 84 38 71 48 65 Z',
};

const EYES: Readonly<Record<MobeShape, readonly [number, number, number, number]>> = {
  oval: [65, 88, 79, 88],
  triangle: [65, 96, 79, 96],
  bean: [65, 103, 79, 103],
  droplet: [60, 91, 74, 94],
};

const PAPER: Readonly<Record<MobeHue | 'stopped', readonly [string, string]>> = {
  amber: ['var(--ui-mobe-amber)', 'var(--ui-mobe-amber-deep)'],
  blue: ['var(--ui-mobe-blue)', 'var(--ui-mobe-blue-deep)'],
  purple: ['var(--ui-mobe-purple)', 'var(--ui-mobe-purple-deep)'],
  pink: ['var(--ui-mobe-pink)', 'var(--ui-mobe-pink-deep)'],
  stopped: ['var(--ui-mobe-stopped)', 'var(--ui-mobe-stopped-deep)'],
};

const BUD = 'M 592,183 C 581,151 607,114 646,80 C 687,43 753,21 803,23 C 855,22 878,42 872,73 C 865,105 840,126 798,151 C 750,178 697,202 653,215 C 628,208 607,196 592,183 Z';
const EYE_L = 'M 460,332 C 457,319 466,312 477,311 C 489,311 495,320 498,334 L 507,386 C 510,398 503,408 492,409 C 480,410 472,402 470,390 Z';
const EYE_R = 'M 596,312 C 593,301 603,293 614,293 C 627,292 632,301 635,315 L 645,365 C 649,378 641,388 630,389 C 618,391 610,383 607,371 Z';

export const FIGURE_VIEWBOX = '18 22 108 108';

export function MobeFigure({ look, activity }: { readonly look: MobeLook; readonly activity: AvatarActivity }) {
  const stopped = activity === 'stopped';
  const [main, shade] = PAPER[stopped ? 'stopped' : look.hue];
  const fill = { fill: main };
  const deep = { fill: shade };
  const eye = { fill: 'var(--ui-mobe-eye)' };
  const body = BODY[look.shape];
  const [lx, ly, rx, ry] = EYES[look.shape];
  return (
    <g className="mobe-f">
      <path d={body} style={deep} opacity={0.28} transform="translate(2.5 3.5)" />
      <path d={body} style={fill} />
      <g className="mobe-u">
        <path d={BUD} style={deep} transform="translate(76 38) scale(.091) translate(-731 -119)" />
      </g>
      <g className="mobe-e">
        {stopped ? (
          <>
            <rect data-mobe-eye="line" x={lx - 4.5} y={ly - 1.2} width={9} height={2.6} rx={1.3} style={eye} />
            <rect data-mobe-eye="line" x={rx - 4.5} y={ry - 1.2} width={9} height={2.6} rx={1.3} style={eye} />
          </>
        ) : (
          <>
            <path data-mobe-eye="open" d={EYE_L} style={eye} transform={`translate(${lx} ${ly}) scale(.155) translate(-483 -360)`} />
            <path data-mobe-eye="open" d={EYE_R} style={eye} transform={`translate(${rx} ${ry}) scale(.155) translate(-621 -341)`} />
          </>
        )}
      </g>
    </g>
  );
}

const SLOTS: Readonly<Record<2 | 3, readonly (readonly [number, number, number])[]>> = {
  2: [[-6, 18, 0.62], [40, -6, 0.62]],
  3: [[17, -10, 0.55], [-8, 34, 0.55], [42, 34, 0.55]],
};

export function MobeGroup({ members, activity }: { readonly members: readonly MobeLook[]; readonly activity: AvatarActivity }) {
  const shown = members.slice(0, 3);
  const slots = SLOTS[shown.length >= 3 ? 3 : 2];
  return (
    <svg viewBox="0 0 108 108" focusable="false" aria-hidden="true">
      {shown.map((look, index) => {
        const [x, y, scale] = slots[index]!;
        return (
          <g key={index} data-mobe-member="" transform={`translate(${x} ${y}) scale(${scale}) translate(-18 -22)`}>
            <MobeFigure look={look} activity={activity} />
          </g>
        );
      })}
    </svg>
  );
}
