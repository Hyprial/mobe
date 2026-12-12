import assert from 'node:assert/strict';
import test from 'node:test';
import {cameraTrackSchema, filmSchema} from './schema';

test('camera editor rejects ambiguous or uncovered keyframes', () => {
  assert.equal(cameraTrackSchema.safeParse([]).success, false);
  assert.equal(cameraTrackSchema.safeParse([{frame: 0, zoom: .5, centerX: .5, centerY: .5}]).success, false);
  const point = {frame: 5, zoom: 1, centerX: .5, centerY: .5};
  assert.equal(cameraTrackSchema.safeParse([point, point]).success, false);
});
test('caption and scene bounds use exclusive end frames and reject remote assets', () => {
  const film = {id: 'Alice', title: 'test', asset: 'alice.webm', fps: 25, width: 1920, height: 1080, durationInFrames: 100, scenes: [], captions: [{from: 0, to: 100, text: '中文', x: 0, y: 0, width: 300, fontSize: 30}]};
  assert.equal(filmSchema.safeParse(film).success, true);
  assert.equal(filmSchema.safeParse({...film, captions: [{...film.captions[0], to: 101}]}).success, false);
  assert.equal(filmSchema.safeParse({...film, asset: 'https://example.com/alice.webm'}).success, false);
});
