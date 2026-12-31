/** Observe actual rendered frames from the initiating click until the highlighted row is clear. */
export function watchHighlight(control, id) {
  const trace = { samples: [], single: true, ended: false, gone: false, animations: [], after: [] };
  let selected, effect, layer, frame, timer, finish;
  const done = new Promise(resolve => { finish = resolve; });

  function stop() {
    control.removeEventListener('click', start, true);
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    finish(trace);
  }

  function visible(node) {
    if (!node.isConnected || document.visibilityState !== 'visible' ||
        !node.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
    const rect = node.getBoundingClientRect();
    const x = (Math.max(rect.left, 0) + Math.min(rect.right, innerWidth)) / 2;
    const y = (Math.max(rect.top, 0) + Math.min(rect.bottom, innerHeight)) / 2;
    return rect.width > 0 && rect.height > 0 && node.contains(document.elementFromPoint(x, y));
  }

  function inspect(animation, row) {
    const { target, pseudoElement } = animation.effect;
    if (target?.closest('[data-message-id]') !== row ||
        !target.matches('.chat-message__bubble, .chat-recap')) return false;
    if (!pseudoElement) return animation.effect.getKeyframes().every(key => key.backgroundColor !== undefined);
    return ['::before', '::after'].includes(pseudoElement) &&
      !['none', 'normal'].includes(getComputedStyle(target, pseudoElement).content);
  }

  function surface(target, pseudo) {
    const style = getComputedStyle(target, pseudo);
    if (pseudo && (['none', 'normal'].includes(style.content) || style.display === 'none')) return null;
    if (style.visibility === 'hidden' || Number(style.opacity) === 0 ||
        (style.backgroundImage === 'none' && style.backgroundColor === 'rgba(0, 0, 0, 0)')) return null;
    return [style.backgroundColor, style.backgroundImage, style.opacity].join('|');
  }

  const ordinary = new Map();
  function sample(at) {
    frame = requestAnimationFrame(sample);
    const rows = document.querySelectorAll('.chat-message--highlight');
    if (!rows.length) {
      if (!selected) return;
      if (!visible(selected) || !visible(layer) || selected.dataset.messageId !== id ||
          !selected.contains(layer) || selected.getAnimations({ subtree: true }).some(a => inspect(a, selected))) {
        stop();
        return;
      }
      trace.after.push(surface(layer, effect.effect.pseudoElement));
      if (trace.after.length < 2) return;
      trace.gone = true;
      stop();
      return;
    }
    const row = rows[0];
    if (trace.after.length || rows.length !== 1 || row.dataset.messageId !== id || (selected && selected !== row)) {
      trace.single = false;
      stop();
      return;
    }
    const animations = row.getAnimations({ subtree: true }).filter(a => inspect(a, row));
    if (animations.length !== 1 || (effect && effect !== animations[0])) {
      trace.single = false;
      stop();
      return;
    }
    if (!effect) {
      selected = row;
      effect = animations[0];
      layer = effect.effect.target;
      trace.baseline = ordinary.get(layer)?.get(effect.effect.pseudoElement);
      const timing = effect.effect.getTiming();
      const keys = effect.effect.getKeyframes();
      trace.animations.push({
        target: true, active: effect.playState === 'running' && effect.playbackRate > 0, finished: false,
        duration: timing.duration, repeats: timing.iterations, offsets: keys.map(key => key.computedOffset),
        frames: keys.map(key => effect.effect.pseudoElement ? key.opacity ?? key.backgroundColor : key.backgroundColor),
      });
      effect.finished.then(() => {
        trace.ended = true;
        trace.animations[0].finished = true;
      }, stop);
    }
    const pseudo = effect.effect.pseudoElement;
    const style = getComputedStyle(layer, pseudo);
    const alpha = style.backgroundColor.match(/^rgba\(.+,\s*([\d.]+)\)$/);
    const color = alpha ? Number(alpha[1]) : 1;
    const level = Number(style.opacity) * color;
    if (trace.samples.at(-1)?.at === at) return;
    trace.samples.push({
      at, level, visible: visible(layer) && !['none', 'contents'].includes(style.display) &&
        style.visibility === 'visible' && (!pseudo || (parseFloat(style.width) > 0 && parseFloat(style.height) > 0)),
    });
  }

  function start() {
    for (const node of document.querySelectorAll('.chat-message__bubble, .chat-recap')) {
      if (node.closest('[data-message-id]')?.dataset.messageId !== id) continue;
      ordinary.set(node, new Map([null, '::before', '::after'].map(key => [key, surface(node, key)])));
    }
    clearTimeout(timer);
    timer = setTimeout(stop, 4000);
    frame = requestAnimationFrame(sample);
  }
  timer = setTimeout(stop, 12500);
  control.addEventListener('click', start, { capture: true, once: true });
  return { done, stop };
}
