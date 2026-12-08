'use strict';
// Encode only original frames whose capture time is inside the recorded interval.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),{spawnSync}=require('node:child_process');
const out=path.resolve(process.argv[2]),e=JSON.parse(fs.readFileSync(path.join(out,'events.json'))),frames=e.frames.filter(f=>f.epoch_s>=e.origin&&f.epoch_s<e.end),concat=['ffconcat version 1.0'];
assert.equal(e.mode,'formal recording');assert.ok(frames.length>1);
for(let i=0;i<frames.length;i++){const dt=(frames[i+1]?.epoch_s||e.end)-frames[i].epoch_s;assert.ok(dt>0);assert.match(frames[i].file,/^\d+\.png$/);concat.push("file '"+frames[i].file+"'",'option framerate 1000','duration '+dt.toFixed(6));}
concat.push("file '"+frames.at(-1).file+"'",'option framerate 1000');fs.writeFileSync(path.join(out,'frames.ffconcat'),concat.join('\n')+'\n');
fs.writeFileSync(path.join(out,'encoding-boundary.json'),JSON.stringify({method:'native timestamp concatenation; no freeze, zoom or time warp',recorded_end:e.end,source_frames:e.frames.length,encoded_source_frames:frames.length,excluded_after_end:e.frames.filter(f=>f.epoch_s>=e.end)},null,2));
const r=spawnSync('ffmpeg',['-y','-v','error','-f','concat','-safe','0','-i',path.join(out,'frames.ffconcat'),'-vf','fps=25,tpad=stop_mode=clone:stop_duration=108','-t','108','-r','25','-fps_mode','cfr','-c:v','libvpx-vp9','-b:v','0','-crf','18','-cpu-used','4','-row-mt','1','-threads','4','-pix_fmt','yuv420p','-an',path.join(out,'update-conclusion.webm')],{stdio:'inherit'});assert.equal(r.status,0);
