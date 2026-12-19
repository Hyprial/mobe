const presets = {
  feedback: { speed: 'fast', offset: 0 },
  popover: { speed: 'base', offset: 4 },
  dialog: { speed: 'base', offset: 0 },
  sheet: { speed: 'slow', offset: 8 },
  rowEnter: { speed: 'fast', offset: 0 },
  messageArrival: { speed: 'fast', offset: 0 },
} as const;

export type MotionPreset = keyof typeof presets;

export function resolveMotion(element: HTMLElement, preset: MotionPreset, present: boolean) {
  const { speed, offset } = presets[preset];
  const style = getComputedStyle(element);
  const time = style.getPropertyValue(`--ui-motion-${present ? speed : 'fast'}`).trim().match(/^((?:\d*\.)?\d+)(ms|s)$/);
  if (!time) return;
  const duration = Number(time[1]) / (time[2] === 'ms' ? 1000 : 1);
  const curve = style.getPropertyValue(present && offset ? '--ui-ease-enter' : '--ui-ease-standard').trim();
  const points = curve.match(/^cubic-bezier\(([^()]+)\)$/)?.[1].split(',').map(value => value.trim());
  if (duration <= 0 || duration > 1 || points?.length !== 4
    || !points.every(value => /^-?(?:\d*\.)?\d+$/.test(value) && Number.isFinite(Number(value)))) return;
  const [x1, y1, x2, y2] = points.map(Number);
  if (x1 < 0 || x1 > 1 || x2 < 0 || x2 > 1) return;
  const ease: [number, number, number, number] = [x1, y1, x2, y2];
  const opacity = present ? [0, 1] : [1, 0];
  const keyframes = present && offset ? { opacity, transform: [`translateY(${offset}px)`, 'none'] } : { opacity };
  return { keyframes, options: { duration, ease } };
}
