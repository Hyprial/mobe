const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto'),assert=require('node:assert/strict'),{spawnSync}=require('node:child_process');
process.chdir(__dirname);
const argv=process.argv.slice(2),branch=argv[argv.indexOf('--branch')+1],cfg=require('./branches.json')[branch];assert(cfg,'Choose --branch B08, B02 or B07.');
const hash=f=>crypto.createHash('sha256').update(fs.readFileSync(f)).digest('hex');
const t=JSON.parse(fs.readFileSync(cfg.timeline)),plan=require('./plan.json');
assert.equal(t.branch,branch);assert.equal(t.asset,cfg.asset);assert.equal(t.source.prototypeSha256,plan.approvedPrototypeSha256);
assert.deepEqual(t.scenes.map(s=>s.id),cfg.scenes);assert.deepEqual(t.pageErrors,[]);
for(let i=0;i<t.cues.length;i++){const c=t.cues[i];assert(Number.isInteger(c.startFrame)&&Number.isInteger(c.endFrame));assert(c.startFrame>=0&&c.endFrame>c.startFrame&&c.endFrame<=t.durationInFrames);if(i)assert(c.startFrame>=t.cues[i-1].endFrame);}
assert(t.cues[0].text.includes('本机模拟'));
if(branch==='B08'){for(const k of ['agentId','groupId','requestId','replyId'])assert(t.observedIds[k]);assert.equal(t.observedIds.historyIds.length,2);}
if(branch==='B07')assert(t.observedIds.agentId&&t.observedIds.groupId);
if(branch==='B02'){assert.equal(t.observedIds.engine,'Codex');assert.equal(t.observedIds.sampleFile,'auth.json');}
assert.equal(hash('public/'+cfg.asset),t.source.assetSha256);
const reports=[];
for(const file of ['public/'+cfg.asset,'out/'+cfg.output]){const r=spawnSync('ffprobe',['-v','error','-count_frames','-show_streams','-show_format','-of','json',file],{encoding:'utf8'});assert.equal(r.status,0,r.stderr);const meta=JSON.parse(r.stdout);assert.equal(meta.streams.length,1);const v=meta.streams[0];assert.equal(v.codec_type,'video');assert.equal(v.width,1920);assert.equal(v.height,1080);assert.equal(v.r_frame_rate,'25/1');assert.equal(Number(v.nb_read_frames),t.durationInFrames);reports.push({file,sha256:hash(file),frames:Number(v.nb_read_frames),audioStreams:0});}
const baseline=JSON.parse(fs.readFileSync('branches-baseline.json','utf8'));for(const [f,sha]of Object.entries(baseline)){if(fs.existsSync(f))assert.equal(hash(f),sha,'Main film changed: '+f);else assert(f.startsWith('out/'),'Missing tracked main artifact: '+f);}
fs.writeFileSync('out/'+branch.toLowerCase()+'-verification.json',JSON.stringify({verdict:'author checks passed',branch,seconds:t.durationInFrames/25,prototypeSha256:t.source.prototypeSha256,timelineSha256:hash(cfg.timeline),reports},null,2)+'\n');
console.log('PASS '+branch+' / exact frames / full viewport / no audio / cues / main unchanged');
