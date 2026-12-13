import {spawnSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {parseTimeline} from './timeline';

const [rootArg, composition = 'DeletePost', mediaName = 'withdraw-post.webm', outputName = 'delete-post.mp4', entry = 'src/index.ts'] = process.argv.slice(2);
const root = path.resolve(rootArg ?? process.cwd());
const input = path.join(root, 'public', mediaName);
const timelinePath = path.join(root, 'timeline.json');
const output = path.join(root, 'out', outputName);
const hash = (file: string) => createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const probe = (file: string) => {
  const result = spawnSync('ffprobe', ['-v', 'error', '-count_frames', '-show_streams', '-show_format', '-of', 'json', file], {encoding: 'utf8'});
  if (result.error) throw result.error;
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
};

if (!fs.existsSync(input) || !fs.existsSync(timelinePath)) throw new Error('录制素材和 timeline.json 尚未就绪。');
const timeline = parseTimeline(JSON.parse(fs.readFileSync(timelinePath, 'utf8')));
const sourceHash = hash(input), timelineHash = hash(timelinePath);
const source = probe(input);
const video = source.streams.find((stream: {codec_type: string}) => stream.codec_type === 'video');
assert.ok(video, 'Source has no video stream.');
assert.equal(video.width, 1920, 'Source cannot be resized.');
assert.equal(video.height, 1080, 'Source cannot be resized.');
assert.equal(video.r_frame_rate, '25/1');
assert.equal(Number(video.nb_read_frames), timeline.durationInFrames);
fs.mkdirSync(path.dirname(output), {recursive: true});
const require = createRequire(import.meta.url);
const cli = path.join(path.dirname(require.resolve('@remotion/cli/package.json')), 'remotion-cli.js');
const result = spawnSync(process.execPath, [cli, 'render', entry, composition, output,
  `--props=${timelinePath}`, `--public-dir=${path.join(root, 'public')}`, '--codec=h264', '--muted', '--pixel-format=yuv420p', '--concurrency=2', '--is-production=false'], {stdio: 'inherit'});
if (result.error) throw result.error;
assert.equal(result.status, 0, 'Remotion render failed.');
const rendered = probe(output);
assert.equal(rendered.streams.length, 1, 'Output must contain only one video stream.');
assert.equal(rendered.streams[0].codec_type, 'video');
assert.equal(rendered.streams[0].width, 1920);
assert.equal(rendered.streams[0].height, 1080);
assert.equal(rendered.streams[0].r_frame_rate, '25/1');
assert.equal(Number(rendered.streams[0].nb_read_frames), timeline.durationInFrames);
assert.equal(hash(input), sourceHash, 'Source changed while rendering.');
assert.equal(hash(timelinePath), timelineHash, 'Timeline changed while rendering.');
fs.writeFileSync(path.join(root, 'out', 'render-verification.json'), JSON.stringify({
  composition, sourceSha256: sourceHash, timelineSha256: timelineHash,
  outputSha256: hash(output), fps: 25, width: 1920, height: 1080,
  durationInFrames: timeline.durationInFrames, cueCount: timeline.cues.length,
  audioStreams: 0, probe: rendered,
}, null, 2) + '\n');
console.log(`Rendered ${output}; ${timeline.durationInFrames} frames; no audio stream.`);
