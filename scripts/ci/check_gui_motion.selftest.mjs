import assert from 'node:assert/strict';
import test from 'node:test';
import { violations } from './check_gui_motion.mjs';

test('component timing literals, utility variants and direct library calls are rejected', () => {
  const bad = [
    ['a.css', '.a { transition: color var(--ui-motion-fast), opacity 0.4s ease; }'],
    ['a.css', '.a { animation: pulse 1500ms var(--ui-ease-standard); }'],
    ['a.css', '.a { animation-timing-function: ease-in-out; }'],
    ['a.css', '.a { transition-delay: var(--x, 1s); }'],
    ['a.css', '.a { --my-speed: 125ms; transition: opacity var(--my-speed); }'],
    ['a.css', '.a { transition: all var(--ui-motion-fast); }'],
    ['a.tsx', '<b className="tw:hover:duration-500" />'],
    ['a.tsx', '<b className="tw:ease-[cubic-bezier(0,1,1,1)]" />'],
    ['a.tsx', '<b className={`tw:delay-${count}`} />'],
    ['a.tsx', '<b style={{transitionDuration: "80ms"}} />'],
    ['a.tsx', '<Panel transition={{duration: 0.2}} />'],
    ['a.tsx', '<Panel transition={config} />'],
    ['a.tsx', '<b style={{ transition: speed }} />'],
    ['a.ts', 'element.style["transition"] = "opacity 40ms";'],
    ['a.ts', 'const css = { ["animationDelay"]: "150ms" };'],
    ['a.ts', 'const anim = new Animation(new KeyframeEffect(el, frames, {duration: 200}));'],
    ['a.ts', 'const anim = new KeyframeEffect(el, frames, 200);'],
    ['a.ts', 'import {animate as play} from "motion/react-mini";'],
    ['a.ts', 'export * from "framer-motion";'],
    ['a.ts', 'const lib = await import("motion/react");'],
    ['a.ts', 'element.animate([], 150);'],
    ['a.ts', 'element.style.transition = "color 200ms";'],
    ['a.ts', 'element.style.setProperty("animation-delay", ".1s");'],
    ['a.ts', 'const css = { transition: `opacity ${speed}ms` };'],
    ['a.ts', 'const css = { transition: "all 0s" };'],
    ['a.ts', 'const css = { animationTimingFunction: "steps(4)" };'],
    ['a.ts', 'const css = { transition: "opacity var(--ui-motion-fast) linear" };'],
    ['a.css', '.a { --duration: 1s; }'],
    ['a.css', '.a { --curve: cubic-bezier(.16,1,.3,1); }'],
    ['a.css', '.a { transition: opacity var(--ui-motion-fast, 150ms); }'],
    ['a.tsx', '<b className="tw:[transition:opacity_1s]" />'],
    ['a.ts', 'const lib = require("motion");'],
    ['a.ts', 'element["animate"]([], 150);'],
  ];
  for (const [file, source] of bad) assert.ok(violations(file, source).length, source);
});

test('tokens, static states, unrelated timers and the shared module are allowed', () => {
  for (const [file, source] of [
    ['a.css', '.a { transition: opacity var(--ui-motion-fast) var(--ui-ease-standard); animation: none; }'],
    ['a.tsx', '<b className="tw:duration-[var(--ui-motion-fast)] tw:ease-[var(--ui-ease-standard)]" />'],
    ['a.ts', 'setTimeout(done, 150); const durationMs = 200;'],
    ['styles/tokens.css', ':root { --ui-motion-fast: 120ms; }'],
    ['components/motion/impl/item.tsx', 'import {usePresence} from "motion/react"'],
  ]) assert.deepEqual(violations(file, source), [], source);
});
