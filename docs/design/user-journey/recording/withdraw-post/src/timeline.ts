export type Cue = {
  id: string;
  startFrame: number;
  endFrame: number;
  text: string;
  position?: 'top' | 'bottom';
};

export type Timeline = {
  fps: 25;
  width: 1920;
  height: 1080;
  durationInFrames: number;
  cues: Cue[];
};

const isRecord = (data: unknown): data is Record<string, unknown> =>
  typeof data === 'object' && data !== null && !Array.isArray(data);

export const parseTimeline = (data: unknown): Timeline => {
  if (!isRecord(data) || data.fps !== 25 || data.width !== 1920 || data.height !== 1080) {
    throw new Error('Timeline must be 1920×1080 at 25 fps.');
  }
  const duration = data.durationInFrames;
  if (typeof duration !== 'number' || !Number.isInteger(duration) || duration <= 0 || !Array.isArray(data.cues)) {
    throw new Error('Timeline duration or cues are invalid.');
  }
  const ids = new Set<string>();
  let previousEnd = 0;
  const cues = data.cues.map((cue: unknown): Cue => {
    if (!isRecord(cue) || typeof cue.id !== 'string' || !cue.id.trim() || ids.has(cue.id) ||
      typeof cue.text !== 'string' || !cue.text.trim() ||
      typeof cue.startFrame !== 'number' || !Number.isInteger(cue.startFrame) || cue.startFrame < previousEnd ||
      typeof cue.endFrame !== 'number' || !Number.isInteger(cue.endFrame) || cue.endFrame <= cue.startFrame || cue.endFrame > duration ||
      (cue.position !== undefined && cue.position !== 'top' && cue.position !== 'bottom')) {
      throw new Error('Cue text, IDs, position or frame boundaries are invalid.');
    }
    previousEnd = cue.endFrame;
    ids.add(cue.id);
    return {id: cue.id, text: cue.text, startFrame: cue.startFrame, endFrame: cue.endFrame, position: cue.position ?? 'bottom'};
  });
  return {fps: 25, width: 1920, height: 1080, durationInFrames: duration, cues};
};

export const cueAtFrame = (cues: Cue[], frame: number): Cue | undefined =>
  cues.find(cue => cue.startFrame <= frame && frame < cue.endFrame);
