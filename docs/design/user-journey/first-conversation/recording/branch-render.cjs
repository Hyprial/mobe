const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),{spawnSync}=require('node:child_process');
process.chdir(__dirname);const args=process.argv.slice(2),branch=args[args.indexOf('--branch')+1],cfg=require('./branches.json')[branch];assert(cfg,'Choose --branch B08, B02 or B07.');
assert(fs.existsSync(cfg.timeline)&&fs.existsSync('public/'+cfg.asset),'Record this branch first.');fs.mkdirSync('out',{recursive:true});
const cli=path.join(path.dirname(require.resolve('@remotion/cli/package.json')),'remotion-cli.js');
const log=fs.openSync('out/'+branch.toLowerCase()+'-render.log','w');
const r=spawnSync(process.execPath,[cli,'render','src/branches.tsx',cfg.id,'out/'+cfg.output,'--props='+cfg.timeline,'--codec=h264','--muted','--pixel-format=yuv420p','--concurrency=2','--is-production=false'],{stdio:['ignore',log,log]});fs.closeSync(log);assert.equal(r.status,0,'Render failed; inspect out/'+branch.toLowerCase()+'-render.log');
const v=spawnSync(process.execPath,['branch-verify.cjs','--branch',branch],{stdio:'inherit'});assert.equal(v.status,0);
