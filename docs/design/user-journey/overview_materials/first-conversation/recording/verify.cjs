const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {spawnSync}=require('node:child_process');
const root=__dirname;
const hash=f=>crypto.createHash('sha256').update(fs.readFileSync(f)).digest('hex');
const probe=f=>{const r=spawnSync('ffprobe',['-v','error','-count_frames','-show_streams','-show_format','-of','json',f],{encoding:'utf8'});assert.equal(r.status,0,r.stderr);return JSON.parse(r.stdout)};
const t=JSON.parse(fs.readFileSync(path.join(root,'timeline.json'))),plan=require('./plan.json');
assert.deepEqual(t.scenes.map(s=>s.id),plan.scenes);
assert.equal(t.source.prototypeSha256,plan.approvedPrototypeSha256);
assert.equal(t.pageErrors.length,0);
assert(t.observedIds.agentId&&t.observedIds.groupId&&t.observedIds.requestId&&t.observedIds.replyId);
for(let i=0;i<t.cues.length;i++){const c=t.cues[i];assert(Number.isInteger(c.startFrame)&&Number.isInteger(c.endFrame));assert(c.startFrame>=0&&c.endFrame>c.startFrame&&c.endFrame<=t.durationInFrames);assert(i===0||c.startFrame>=t.cues[i-1].endFrame);assert(c.text.split('\n').length<=2);}
assert(t.cues[0].text.includes('本机模拟'));
assert.equal(hash(path.join(root,'public/first-conversation.webm')),t.source.assetSha256);
for(let i=0;i<t.scenes.length;i++){const s=t.scenes[i];assert(s.from>=0&&s.to>s.from&&s.to<=t.durationInFrames);if(i)assert.equal(s.from,t.scenes[i-1].to);}
const reports=[];
for(const file of ['public/first-conversation.webm','out/first-conversation.mp4']){const p=path.join(root,file),meta=probe(p);assert.equal(meta.streams.length,1);const v=meta.streams[0];assert.equal(v.codec_type,'video');assert.equal(v.width,1920);assert.equal(v.height,1080);assert.equal(v.r_frame_rate,'25/1');assert.equal(Number(v.nb_read_frames),t.durationInFrames);reports.push({file,sha256:hash(p),frames:Number(v.nb_read_frames),audioStreams:0});}
fs.writeFileSync(path.join(root,'out/render-verification.json'),JSON.stringify({verdict:'author checks passed',durationSeconds:t.durationInFrames/25,prototypeSha256:t.source.prototypeSha256,timelineSha256:hash(path.join(root,'timeline.json')),reports},null,2)+'\n');
console.log('PASS full viewport / 25fps / exact frames / no audio / F01–F14 / cue boundaries / object IDs');
