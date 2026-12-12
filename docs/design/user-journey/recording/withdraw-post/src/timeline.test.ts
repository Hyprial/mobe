import {test} from 'node:test';
import assert from 'node:assert/strict';
import {cueAtFrame, parseTimeline} from './timeline';

const cue = (id: string, startFrame: number, endFrame: number) => ({id, startFrame, endFrame, text: '字幕'});
const timeline = (cues: unknown[], durationInFrames = 50) => ({fps: 25, width: 1920, height: 1080, durationInFrames, cues});

test('zero-based left-inclusive and right-exclusive cue boundaries', () => {
  const {cues} = parseTimeline(timeline([cue('a', 0, 10), cue('b', 10, 20), cue('last', 49, 50)]));
  assert.equal(cueAtFrame(cues, 0)?.id, 'a');
  assert.equal(cueAtFrame(cues, 9)?.id, 'a');
  assert.equal(cueAtFrame(cues, 10)?.id, 'b');
  assert.equal(cueAtFrame(cues, 20), undefined);
  assert.equal(cueAtFrame(cues, 49)?.id, 'last');
  assert.equal(cueAtFrame(cues, 50), undefined);
});

test('rejects overlap, reverse, negative, fractional and overflowing cues', () => {
  for (const cues of [[cue('a', 0, 11), cue('b', 10, 20)], [cue('a', 10, 10)],
    [cue('a', -1, 4)], [cue('a', .5, 4)], [cue('a', 49, 51)]]) {
    assert.throws(() => parseTimeline(timeline(cues)));
  }
});

test('rejects duplicate IDs, unsupported placement and mismatched format', () => {
  assert.throws(() => parseTimeline(timeline([cue('same', 0, 5), cue('same', 5, 10)])));
  assert.throws(() => parseTimeline(timeline([{...cue('a', 0, 1), position: 'center'}])));
  assert.throws(() => parseTimeline({...timeline([]), fps: 30}));
  assert.throws(() => parseTimeline({...timeline([]), width: 1280}));
});

test('preserves text and top placement without changing the caller data', () => {
  const input = timeline([{...cue('a', 0, 5), text: '原话\n第二行。', position: 'top'}]);
  const before = JSON.stringify(input);
  const result = parseTimeline(input);
  assert.equal(result.cues[0].position, 'top');
  assert.equal(result.cues[0].text, '原话\n第二行。');
  assert.equal(JSON.stringify(input), before);
});
