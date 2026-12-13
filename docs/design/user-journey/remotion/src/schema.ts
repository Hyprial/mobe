import {z} from 'zod';

export const cameraKeyframeSchema = z.object({
  frame: z.number().int().min(0).describe('起始帧'),
  zoom: z.number().min(1).max(8).describe('缩放倍数；1 为全屏'),
  centerX: z.number().min(0).max(1).describe('中心横坐标；0 为左，1 为右'),
  centerY: z.number().min(0).max(1).describe('中心纵坐标；0 为上，1 为下'),
  easing: z.enum(['linear', 'smooth', 'hold']).optional().describe('到下一关键帧的变化方式'),
});
export const cameraTrackSchema = z.array(cameraKeyframeSchema).min(1).superRefine((points, context) => {
  points.forEach((point, index) => {
    if (index > 0 && point.frame <= points[index - 1].frame) context.addIssue({code: z.ZodIssueCode.custom, path: [index, 'frame'], message: '关键帧必须按帧号递增，且不能重复。'});
  });
});
export const moviePropsSchema = z.object({
  camera: cameraTrackSchema,
  showCaptions: z.boolean().describe('显示独立字幕层'),
});
export type MovieProps = z.infer<typeof moviePropsSchema>;

export const captionSchema = z.object({
  from: z.number().int().min(0), to: z.number().int().positive(), text: z.string(),
  x: z.number().finite(), y: z.number().finite(), width: z.number().positive(),
  height: z.number().positive().optional(), fontSize: z.number().positive(),
  fontWeight: z.number().optional(), fontStyle: z.enum(['normal', 'italic']).optional(),
  color: z.string().optional(), backgroundColor: z.string().optional(),
  borderRadius: z.number().nonnegative().optional(), lineHeight: z.number().positive().optional(),
  letterSpacing: z.number().optional(), paddingLeft: z.number().nonnegative().optional(),
  paddingRight: z.number().nonnegative().optional(), paddingTop: z.number().nonnegative().optional(),
  paddingBottom: z.number().nonnegative().optional(), fontAscent: z.number().optional(),
  textAlign: z.enum(['left', 'center', 'right']).optional(), originalRasterInclusiveEdges: z.boolean().optional(),
}).passthrough();
export type Caption = z.infer<typeof captionSchema>;
const sceneSchema = z.object({id: z.string().min(1), from: z.number().int().min(0), to: z.number().int().positive(), title: z.string()});
export const filmSchema = z.object({
  id: z.string().regex(/^[A-Za-z0-9][A-Za-z0-9-]*$/), title: z.string(),
  asset: z.string().regex(/^[a-z0-9][a-z0-9._-]*\.(webm|mp4)$/i, '素材必须是 public 内的本地文件名。'),
  fps: z.number().positive(), width: z.number().int().positive(), height: z.number().int().positive(), durationInFrames: z.number().int().positive(),
  captions: z.array(captionSchema), scenes: z.array(sceneSchema),
}).passthrough().superRefine((film, context) => {
  for (const key of ['captions', 'scenes'] as const) film[key].forEach((item, index) => {
    if (item.to <= item.from || item.to > film.durationInFrames) context.addIssue({code: z.ZodIssueCode.custom, path: [key, index, 'to'], message: '片段结束帧必须大于起始帧，且不能超过影片末帧。'});
  });
});
export type Film = z.infer<typeof filmSchema>;
export const filmListSchema = z.array(filmSchema).min(1).superRefine((films, context) => {
  if (new Set(films.map(film => film.id)).size !== films.length) context.addIssue({code: z.ZodIssueCode.custom, message: '每支影片需要独立的标识。'});
});
