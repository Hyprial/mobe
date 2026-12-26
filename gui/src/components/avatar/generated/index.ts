/**
 * EXPLORATION ONLY (branch exploration/generated-avatars, not for merge): procedural mobé avatars from
 * mobe-design-system exploration/flat-avatars/generator/avatar.js (copied verbatim as mobe-avatar.js).
 * Switch: localStorage `mobe.avatarGen` = "<style>:<palette>", e.g. "plate:mist" or "nucleus:mist"; unset = today's avatars.
 * Seed = the subject's stable id (agent `a.<id>`, person `user:<id>`, group `group:<name>`). The main agent mobe keeps
 * its hand-finished figure.
 */
import './mobe-avatar.js';

interface MobeAvatarApi { avatar(seed: string, opt: { style: string; palette: string; title?: string }): string }
const api = (globalThis as unknown as { MobeAvatar: MobeAvatarApi }).MobeAvatar;

export interface GenMode { readonly style: string; readonly palette: string }
export function genMode(): GenMode | null {
  let raw: string | null = null;
  try { raw = new URLSearchParams(location.search).get('avatarGen') ?? localStorage.getItem('mobe.avatarGen'); } catch { raw = null; }
  if (!raw || raw === 'off') return null;
  const [style = 'plate', palette = 'mist'] = raw.split(':');
  return { style, palette };
}
const cache = new Map<string, string>();
export function generatedAvatarURL(seed: string, mode: GenMode): string {
  const key = `${mode.style}|${mode.palette}|${seed}`;
  let url = cache.get(key);
  if (!url) { url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(api.avatar(seed, { style: mode.style, palette: mode.palette })); cache.set(key, url); }
  return url;
}
const SLOTS: Readonly<Record<number, readonly (readonly [number, number, number])[]>> = {
  1: [[14, 14, 80]], 2: [[4, 26, 58], [46, 6, 58]], 3: [[28, 2, 52], [4, 50, 52], [52, 50, 52]],
};
/** group tile: up to 3 member avatars composed into one SVG (nested <svg>, ids are already unique per seed) */
export function generatedGroupURL(seeds: readonly string[], mode: GenMode): string {
  const shown = seeds.slice(0, 3), slots = SLOTS[shown.length]!;
  const inner = shown.map((seed, i) => { const [x, y, w] = slots[i]!;
    return api.avatar(seed, { style: mode.style, palette: mode.palette }).replace('<svg ', `<svg x="${x}" y="${y}" width="${w}" height="${w}" `); }).join('');
  return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 108 108">${inner}</svg>`);
}
