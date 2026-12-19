import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { AnimatePresence, usePresence } from 'motion/react';
import { useAnimate } from 'motion/react-mini';
import { resolveHeight, resolveMotion, type MotionPreset } from './presets';

const Enabled = createContext(false);

export function MotionProvider({ children }: { children: ReactNode }) {
  const [enabled, setEnabled] = useState(false);
  useLayoutEffect(() => {
    if (!window.matchMedia || typeof Element.prototype.animate !== 'function') return;
    const preference = window.matchMedia('(prefers-reduced-motion: no-preference)');
    const update = () => setEnabled(preference.matches);
    update();
    preference.addEventListener('change', update);
    return () => preference.removeEventListener('change', update);
  }, []);
  return <Enabled.Provider value={enabled}>{children}</Enabled.Provider>;
}

type ItemProps = {
  children: ReactNode;
  className?: string;
  preset: MotionPreset;
  animate?: boolean;
};

function Surface({ children, className, preset, animate, present, remove }: ItemProps & {
  present: boolean;
  remove?: () => void;
}) {
  const enabled = useContext(Enabled);
  const [scope, play] = useAnimate<HTMLDivElement>();
  const skipped = useRef<boolean | undefined>(undefined);
  const playing = useRef(false);
  const onExit = useRef(remove);
  useLayoutEffect(() => { onExit.current = remove; });
  useLayoutEffect(() => {
    const node = scope.current;
    const motion = enabled && animate && skipped.current !== present && node && resolveMotion(node, preset, present);
    if (!motion) {
      skipped.current = present;
      return;
    }
    skipped.current = undefined;
    let controls: ReturnType<typeof play>;
    try {
      controls = play(node, motion.keyframes, motion.options);
    } catch {
      return;
    }
    playing.current = true;
    let running = true;
    const stop = () => {
      if (!running) return;
      running = false;
      playing.current = false;
      window.clearTimeout(timeout);
      controls.cancel();
      node.style.removeProperty('opacity');
      if ('transform' in motion.keyframes) node.style.removeProperty('transform');
    };
    const finish = () => {
      if (!running) return;
      stop();
      if (!present) onExit.current?.();
    };
    const timeout = window.setTimeout(finish, motion.options.duration * 2000);
    controls.finished.then(finish, finish);
    return stop;
  }, [scope, play, preset, present, enabled, animate]);
  useEffect(() => {
    if (!present && !playing.current) onExit.current?.();
  }, [present, enabled, animate, preset]);
  return <div ref={scope} className={className} inert={!present} aria-hidden={present ? undefined : true}
    style={present ? undefined : { pointerEvents: 'none' }}>{children}</div>;
}

export function MotionItem({ animate = false, ...props }: ItemProps) {
  return <Surface {...props} present animate={animate} />;
}

function Layer(props: ItemProps) {
  const [present, remove] = usePresence();
  return <Surface {...props} present={present} remove={remove ?? undefined} animate />;
}

export function Presence({ present, id, ...props }: Omit<ItemProps, 'animate'> & { present: boolean; id: string }) {
  return <AnimatePresence initial={false}>{present && <Layer key={id} {...props} />}</AnimatePresence>;
}

export function useHeightPresence<T extends HTMLElement>(present: boolean) {
  const enabled = useContext(Enabled);
  const [scope, play] = useAnimate<T>();
  const [shown, setShown] = useState(present);
  const settled = useRef(present);
  useLayoutEffect(() => {
    if (present && !shown) {
      setShown(true);
      return;
    }
    if (settled.current === present) {
      if (!present && shown) setShown(false);
      return;
    }
    settled.current = present;
    const node = scope.current;
    const motion = enabled && node && resolveHeight(node, present);
    if (!motion) {
      if (!present) setShown(false);
      return;
    }
    let controls: ReturnType<typeof play>;
    try {
      controls = play(node, motion.keyframes, motion.options);
    } catch {
      if (!present) setShown(false);
      return;
    }
    node.style.setProperty('overflow', 'hidden');
    let running = true;
    const stop = () => {
      if (!running) return;
      running = false;
      window.clearTimeout(timeout);
      controls.cancel();
      for (const name of ['overflow', 'height', 'opacity']) node.style.removeProperty(name);
    };
    const finish = () => {
      if (!running) return;
      if (!present) node.hidden = true;
      stop();
      if (!present) setShown(false);
    };
    const timeout = window.setTimeout(finish, motion.options.duration * 2000);
    controls.finished.then(finish, finish);
    return stop;
  }, [scope, play, present, shown, enabled]);
  return { ref: scope, hidden: !shown, inert: !present && shown };
}
