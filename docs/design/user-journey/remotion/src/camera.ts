export type CameraKeyframe = {frame: number; zoom: number; centerX: number; centerY: number; easing?: 'linear' | 'smooth' | 'hold'};
export type Camera = Pick<CameraKeyframe, 'zoom' | 'centerX' | 'centerY'>;
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));
const insideSource = (pose: Camera): Camera => {
  const zoom = Math.max(1, pose.zoom), margin = .5 / zoom;
  return {zoom, centerX: clamp(pose.centerX, margin, 1-margin), centerY: clamp(pose.centerY, margin, 1-margin)};
};

export const sampleCamera = (frame: number, points: CameraKeyframe[]): Camera => {
  if (!points.length) return {zoom: 1, centerX: .5, centerY: .5};
  const first = points[0], last = points[points.length-1];
  if (frame <= first.frame) return insideSource(first);
  if (frame >= last.frame) return insideSource(last);
  const index = points.findIndex((point, i) => i < points.length-1 && frame >= point.frame && frame < points[i+1].frame);
  const from = points[index], to = points[index+1];
  const progress = (frame-from.frame)/(to.frame-from.frame);
  const t = from.easing === 'hold' ? 0 : from.easing === 'smooth' ? progress*progress*(3-2*progress) : progress;
  const mix = (a: number, b: number) => a+(b-a)*t;
  return insideSource({zoom: mix(from.zoom,to.zoom), centerX: mix(from.centerX,to.centerX), centerY: mix(from.centerY,to.centerY)});
};
export const cameraTransform = (camera: Camera, width: number, height: number) => ({
  translateX: (.5-camera.centerX)*width*camera.zoom,
  translateY: (.5-camera.centerY)*height*camera.zoom,
});
