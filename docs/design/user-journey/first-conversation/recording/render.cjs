const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),{spawnSync}=require('node:child_process');
process.chdir(__dirname);
assert(fs.existsSync('public/first-conversation.webm')&&fs.existsSync('timeline.json'),'Run npm run record before rendering.');
fs.mkdirSync('out',{recursive:true});
const cli=path.join(path.dirname(require.resolve('@remotion/cli/package.json')),'remotion-cli.js');
const run=spawnSync(process.execPath,[cli,'render','src/index.tsx','FirstConversation','out/first-conversation.mp4','--props=timeline.json','--codec=h264','--muted','--pixel-format=yuv420p','--concurrency=2','--is-production=false'],{stdio:'inherit'});
assert.equal(run.status,0,'Remotion render failed.');
const verify=spawnSync(process.execPath,['verify.cjs'],{stdio:'inherit'});assert.equal(verify.status,0);
