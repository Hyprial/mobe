import assert from 'node:assert/strict';
import test from 'node:test';
import {sampleCamera, cameraTransform} from './camera';

test('default camera is full frame and centered', () => {
  assert.deepEqual(sampleCamera(50, [{frame: 0, zoom: 1, centerX: .5, centerY: .5}]), {zoom: 1, centerX: .5, centerY: .5});
});
test('camera really interpolates zoom and center at a requested frame', () => {
  assert.deepEqual(sampleCamera(60, [{frame: 0, zoom: 1, centerX: .5, centerY: .5}, {frame: 120, zoom: 3, centerX: .7, centerY: .6}]), {zoom: 2, centerX: .6, centerY: .55});
});
test('hold cuts only on the next keyframe, smooth eases the segment', () => {
  const points = [{frame: 0, zoom: 1, centerX: .5, centerY: .5, easing: 'hold' as const}, {frame: 120, zoom: 3, centerX: .5, centerY: .5}];
  assert.equal(sampleCamera(119, points).zoom, 1);
  assert.equal(sampleCamera(120, points).zoom, 3);
  assert.equal(sampleCamera(30, [{...points[0], easing: 'smooth'}, points[1]]).zoom, 1.3125);
});
test('outside track duration holds endpoints and clamps the view to the source', () => {
  const points = [{frame: 10, zoom: 2, centerX: 0, centerY: 1}, {frame: 100, zoom: 2, centerX: 1, centerY: 0}];
  assert.deepEqual(sampleCamera(-1, points), {zoom: 2, centerX: .25, centerY: .75});
  assert.deepEqual(sampleCamera(101, points), {zoom: 2, centerX: .75, centerY: .25});
  for (let frame = 0; frame <= 110; frame++) {
    const camera = sampleCamera(frame, points);
    const matrix = cameraTransform(camera, 1920, 1080);
    const left = 960 + matrix.translateX - 960 * camera.zoom;
    const top = 540 + matrix.translateY - 540 * camera.zoom;
    assert(left <= .00001 && top <= .00001);
    assert(left + 1920 * camera.zoom >= 1920 - .00001);
    assert(top + 1080 * camera.zoom >= 1080 - .00001);
  }
});
