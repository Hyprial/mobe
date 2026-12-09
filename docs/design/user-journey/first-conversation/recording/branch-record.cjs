const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const http = require('node:http');
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const {chromium} = require('playwright');
const sharedPlan = require('./plan.json');
const argv = process.argv.slice(2);
const arg = name => argv.includes(name) ? argv[argv.indexOf(name) + 1] : null;
const branch=arg('--branch');
assert(['B08','B02','B07'].includes(branch),'Choose --branch B08, B02 or B07.');
const plan={...sharedPlan,...require('./branches.json')[branch]};
const preparation=[];
const formal = argv.includes('--record');
assert(formal !== argv.includes('--trial'), 'Choose --record or --trial.');
const hash = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const source = path.resolve(arg('--prototype') || path.join(__dirname, 'recorded-preview.html'));
const sourceHash = hash(source);
if (formal) assert.equal(sourceHash, plan.approvedPrototypeSha256, 'Prototype is not the approved recording version.');
const root = path.join(__dirname, 'raw');
fs.mkdirSync(root, {recursive:true});
const work = fs.mkdtempSync(path.join(root, branch+(formal ? '-take-' : '-trial-')));
for (const name of ['branch-record.cjs','BRANCHES.md','plan.json','branches.json']) fs.copyFileSync(path.join(__dirname,name),path.join(work,name));
const {fps,width,height} = plan;
const events=[],scenes=[],cues=[],frames=[],writes=[],errors=[];
let browser,server,session,origin=null,activePage,actor='Alice',sceneId;
const ids={};
const time = p => p.evaluate(() => (performance.timeOrigin + performance.now()) / 1000);
const frame = sec => Math.max(0,Math.ceil(sec*fps));
const pause = seconds => new Promise(r => setTimeout(r,seconds*1000*(formal?1:0.1)));
const btn = (p,name) => p.getByRole('button',{name,exact:true});
async function mark(event,p,loc,extra={}) {
  const t=(await time(p))-origin;
  const e={event,sceneId,actor,t,frame:frame(t),selector:loc?.toString()||null,box:loc?await loc.boundingBox():null,...extra};
  events.push(e);console.log(`${sceneId} ${actor} ${event} ${t.toFixed(2)}`);return e;
}
async function click(p,loc,event) {
  await loc.waitFor();await loc.scrollIntoViewIfNeeded();
  const box=await loc.boundingBox();assert(box);
  await p.mouse.move(box.x+box.width/2,box.y+box.height/2,{steps:formal?15:1});
  const e=await mark(event,p,loc);await loc.click();e.endFrame=frame((await time(p))-origin);return e;
}
async function type(p,loc,text,event) {
  await click(p,loc,event+'.focus');await loc.fill('');
  await mark(event+'.begin',p,loc,{text});
  await loc.pressSequentially(text,{delay:formal?65:1});
  return mark(event+'.complete',p,loc,{text});
}
async function visible(p,loc,event) {
  await loc.waitFor();const box=await loc.boundingBox();
  assert(box&&box.x>=-1&&box.y>=-1&&box.x+box.width<=width+1&&box.y+box.height<=height+1,event+' outside viewport');
  await p.screenshot({path:path.join(work,event+'.png')});return mark(event,p,loc);
}
async function startScene(id,title,text,position='bottom') {
  sceneId=id;const e=await mark(id+'.begin',activePage,null);
  if(scenes.length)scenes.at(-1).to=e.frame;
  scenes.push({id,from:e.frame,to:null,title,actor});
  if(text)cues.push({id,sceneId:id,startFrame:e.frame,endFrame:null,text,position});
}
async function endCaption() {const c=cues.at(-1);if(c&&c.endFrame===null)c.endFrame=frame((await time(activePage))-origin);}
function cursor() {
  let node,x=1800,y=1000;
  addEventListener('mousemove',e=>{x=e.clientX;y=e.clientY},true);
  const paint=()=>{if(!document.body)return requestAnimationFrame(paint);
    if(!node||!node.isConnected){node=document.createElement('div');node.setAttribute('aria-hidden','true');node.style.cssText='position:fixed;width:24px;height:30px;pointer-events:none;z-index:2147483647;filter:drop-shadow(0 1px 1px #0007)';node.innerHTML='<svg width="24" height="30" viewBox="0 0 26 32"><path d="M2 1L2 25L8.6 18.7L13.4 30L18.4 27.7L13.4 16.8L23 16.8Z" fill="white" stroke="#1b1b20" stroke-width="1.8"/></svg>';document.body.append(node)}
    node.style.left=x+'px';node.style.top=y+'px';requestAnimationFrame(paint)};requestAnimationFrame(paint);
}
async function capture(p,nextActor) {
  if(session){await session.send('Page.stopScreencast');await session.detach();session=null;}
  activePage=p;actor=nextActor;await p.bringToFront();
  if(!formal){if(origin===null)origin=await time(p);return;}
  const cdp=await p.context().newCDPSession(p);session=cdp;
  let received=false;
  cdp.on('Page.screencastFrame',f=>{
    received=true;if(origin===null)origin=f.metadata.timestamp;
    const file=String(frames.length).padStart(6,'0')+'.png';
    frames.push({file,t:f.metadata.timestamp-origin,actor:nextActor});
    writes.push(fs.promises.writeFile(path.join(work,file),Buffer.from(f.data,'base64')));
    cdp.send('Page.screencastFrameAck',{sessionId:f.sessionId}).catch(()=>{});
  });
  await cdp.send('Page.startScreencast',{format:'png',maxWidth:width,maxHeight:height,everyNthFrame:1});
  while(!received)await p.waitForTimeout(20);
}
async function card(p,label) {
  const g=p.getByRole('region',{name:'协作引导'});
  const loc=g.getByRole('button',{name:new RegExp('^(查看提示：)?'+label+'$')}).first();
  await loc.waitFor();const dot=(await loc.getAttribute('aria-label'))==='查看提示：'+label;
  if(dot)await click(p,loc,'guide.page.'+label);
  await click(p,g.getByRole('button',{name:label,exact:true}),'guide.action.'+label);
}
async function setup(p,base,engine='Pi') {
  if(base)await p.goto(base);
  await btn(p,'立即加入').click();await btn(p,'使用示例账号登录').click();
  await p.getByRole('heading',{name:'为 mobe 配置 AI 引擎'}).waitFor();
  await p.getByLabel('AI 引擎',{exact:true}).selectOption(engine);
  await btn(p,'使用示例密钥').click();await btn(p,'连接').click();
  await p.getByLabel('发消息',{exact:true}).waitFor();
  preparation.push({step:'setup',actor:p.url().includes('viewer=zhou')?'小周':'Alice',engine,method:'real UI sample credentials'});
}
async function prepareAgent(a,name) {
  await btn(a,'安排周末待办').click();await a.getByLabel('发消息',{exact:true}).press('Enter');
  await btn(a,'创建待办助手').click();await a.getByLabel('Agent 名称',{exact:true}).fill(name);
  await btn(a,'创建并试聊').click();ids.agentId=await a.evaluate(()=>window.firstRun.agents[0].id);
  preparation.push({step:'createAgent',actor:'Alice',name,id:ids.agentId,method:'task reply CTA'});
}
async function prepareCard(p,label) {
  const g=p.getByRole('region',{name:'协作引导'}),loc=g.getByRole('button',{name:new RegExp('^(查看提示：)?'+label+'$')}).first();
  await loc.waitFor();if((await loc.getAttribute('aria-label'))==='查看提示：'+label)await loc.click();
  await g.getByRole('button',{name:label,exact:true}).click();
}
async function prepareB08(a,base) {
  await setup(a,base);await prepareAgent(a,'协作小帮手');
  await prepareCard(a,'加入或创建组织');await a.getByPlaceholder('例如 Acme').fill('Acme');await btn(a,'创建组织').click();
  await prepareCard(a,'邀请成员');const [z]=await Promise.all([a.waitForEvent('popup'),btn(a,'打开小周邀请').click()]);
  z.setDefaultTimeout(10000);z.on('pageerror',e=>errors.push(e.message));await z.waitForLoadState('domcontentloaded');await setup(z);
  await btn(z,'加入 Acme').click();await a.waitForFunction(()=>window.HandoffDemo.snapshot().orgMembers.includes('zhou'));
  await btn(a,'返回对话').click();await prepareCard(a,'创建群聊');
  await a.getByLabel('群聊名称',{exact:true}).fill('协作讨论');await a.getByRole('checkbox',{name:'小周',exact:true}).check();
  await a.getByRole('region',{name:'选择群成员'}).getByRole('button',{name:'创建群聊',exact:true}).click();
  await z.getByLabel('发消息',{exact:true}).waitFor();
  await a.getByLabel('发消息',{exact:true}).fill('周五下午一起复核材料。');await a.getByLabel('发消息',{exact:true}).press('Enter');
  await z.locator('.chat-msg').filter({hasText:'周五下午一起复核材料。'}).waitFor();
  await z.getByLabel('发消息',{exact:true}).fill('我会先整理本周待办。');await z.getByLabel('发消息',{exact:true}).press('Enter');
  await a.locator('.chat-msg').filter({hasText:'我会先整理本周待办。'}).waitFor();
  const before=await a.evaluate(()=>window.HandoffDemo.snapshot());ids.groupId=before.group.id;ids.historyIds=before.messages.map(m=>m.id);
  assert.deepEqual(before.members,['alice','zhou']);assert(!before.members.includes(ids.agentId));
  preparation.push({step:'existingGroup',groupId:ids.groupId,members:before.members,historyIds:ids.historyIds,agentNotInGroup:ids.agentId});
  fs.writeFileSync(path.join(work,'before-state.json'),JSON.stringify(before,null,2));return z;
}
async function story(a,base) {
  if(branch==='B08') {
    const z=await prepareB08(a,base);await capture(a,'Alice');
    await startScene('B08.1','已有群与历史','原型演示 · 本机模拟\n在已有群里加入助手。');
    await visible(a,a.locator('.chat-msg').filter({hasText:'周五下午一起复核材料。'}),'history.alice.visible');
    await visible(a,a.locator('.chat-msg').filter({hasText:'我会先整理本周待办。'}),'history.zhou.visible');await pause(5);await endCaption();
    await startScene('B08.2','添加已有助手','Alice 选择自己的助手，\n确认后才会加入群。');
    await card(a,'添加到群聊');const search=a.getByLabel('搜索联系人或 Agent',{exact:true});
    await type(a,search,'协作小帮手','member.search');
    await click(a,a.getByRole('checkbox',{name:'协作小帮手 · Alice 的 Agent',exact:true}),'member.select');await pause(3);
    assert(!(await a.evaluate(()=>window.HandoffDemo.snapshot().members)).includes(ids.agentId));
    await click(a,btn(a,'确定'),'member.confirm');await a.waitForFunction(id=>window.HandoffDemo.snapshot().members.includes(id),ids.agentId);await endCaption();await pause(2);
    await capture(z,'小周');await startScene('B08.3','小周使用已加入的助手','小周直接点名助手，\n接着原群安排任务。');
    const input=z.getByLabel('发消息',{exact:true});await type(z,input,'@协作小帮手 今天预约会议室，周五复核材料。','group.request');
    await mark('group.request.send',z,input);await input.press('Enter');await visible(z,z.locator('.chat-msg').filter({hasText:'1. 今天预约会议室'}),'group.result.visible');
    await endCaption();await pause(6);const state=await z.evaluate(()=>window.HandoffDemo.snapshot()),reply=state.messages.find(m=>m.author===ids.agentId);assert(reply);
    ids.requestId=reply.requestId;ids.replyId=reply.id;assert(ids.historyIds.every(id=>state.messages.some(m=>m.id===id)));
    await capture(a,'Alice');await startScene('B08.4','原群历史和结果都保留','仍在原来的群，\n历史与新回复都保留。');
    await visible(a,a.locator(`[data-message-id="${ids.replyId}"]`),'alice.same.reply');await pause(5);await endCaption();
    const final=await a.evaluate(()=>window.HandoffDemo.snapshot());assert.equal(final.group.id,ids.groupId);
    assert(ids.historyIds.every(id=>final.messages.some(m=>m.id===id)));fs.writeFileSync(path.join(work,'final-state.json'),JSON.stringify(final,null,2));
  } else if(branch==='B02') {
    await a.goto(base);await btn(a,'立即加入').click();await btn(a,'使用示例账号登录').click();
    await a.getByRole('heading',{name:'为 mobe 配置 AI 引擎'}).waitFor();preparation.push({step:'sampleLoginToEngineForm',method:'real UI'});
    await capture(a,'Alice');await startScene('B02.1','选择 Codex 账号登录','原型演示 · 本机模拟\n选择 Codex 账号登录。');await pause(2);
    await a.getByLabel('AI 引擎',{exact:true}).selectOption('Codex');await mark('engine.Codex.select',a,a.getByLabel('AI 引擎',{exact:true}));await pause(1.5);
    await a.getByLabel('授权方式',{exact:true}).selectOption('login');await mark('authorization.login.select',a,a.getByLabel('授权方式',{exact:true}));await pause(3);await endCaption();
    await startScene('B02.2','使用示例 auth.json','使用示例 auth.json，\n不读取真实登录文件。');
    await click(a,btn(a,'使用示例文件'),'auth.sample.select');await visible(a,a.getByText('已选示例：auth.json',{exact:true}),'auth.sample.visible');await pause(5);await endCaption();
    await startScene('B02.3','进入聊天','连接反馈后进入聊天，\n本次不连接真实模型。');
    await click(a,btn(a,'连接'),'engine.connect');await visible(a,a.getByRole('heading',{name:'正在连接 Codex'}),'engine.connecting');
    await visible(a,a.getByText('已连接 Codex',{exact:true}),'engine.connected');await a.getByLabel('发消息',{exact:true}).waitFor();await pause(5);await endCaption();
    assert.equal(await a.locator('.chat-msg').count(),0);ids.engine='Codex';ids.authorization='login';ids.sampleFile='auth.json';
  } else {
    await setup(a,base);await prepareAgent(a,'待办助手');assert.equal((await a.evaluate(()=>window.HandoffDemo.snapshot())).org,null);
    await capture(a,'Alice');await startScene('B07.1','先填写群名和选择助手','原型演示 · 本机模拟\n先选助手，再建组织。');
    await card(a,'创建群聊');await type(a,a.getByLabel('群聊名称',{exact:true}),'周末协作','group.name');
    await type(a,a.getByLabel('搜索联系人或 Agent',{exact:true}),'待办助手','member.search');
    await click(a,a.getByRole('checkbox',{name:'待办助手 · Alice 的 Agent',exact:true}),'member.select');await pause(3);await endCaption();
    await startScene('B07.2','组织设置后保留群草稿','先创建 Acme，\n再回到刚才的选择。');
    await click(a,btn(a,'先创建组织'),'organization.before.group');await type(a,a.getByPlaceholder('例如 Acme'),'Acme','organization.name');
    await click(a,btn(a,'创建组织'),'organization.create');await a.getByRole('region',{name:'选择群成员'}).waitFor();
    assert.equal(await a.getByLabel('群聊名称',{exact:true}).inputValue(),'周末协作');assert(await a.getByRole('checkbox',{name:'待办助手 · Alice 的 Agent',exact:true}).isChecked());
    await visible(a,a.getByLabel('群聊名称',{exact:true}),'group.name.retained');await visible(a,a.getByRole('checkbox',{name:'待办助手 · Alice 的 Agent',exact:true}),'member.selection.retained');
    await pause(5);await endCaption();await startScene('B07.3','确认创建原草稿群聊','群名和助手都还在，\n确认创建这一个群。');
    await click(a,a.getByRole('region',{name:'选择群成员'}).getByRole('button',{name:'创建群聊',exact:true}),'group.create');
    const final=await a.evaluate(()=>window.HandoffDemo.snapshot());ids.groupId=final.group.id;
    assert.equal(final.group.name,'周末协作');assert.deepEqual(final.members,['alice',ids.agentId]);
    await pause(3);await click(a,btn(a,'打开对象面板'),'group.panel.open');await click(a,btn(a,'成员'),'group.members.open');
    await pause(4);await endCaption();fs.writeFileSync(path.join(work,'final-state.json'),JSON.stringify(final,null,2));
  }
}


function encode(timeline) {
  const duration=timeline.durationInFrames/fps;
  const list=['ffconcat version 1.0'];
  frames.forEach((f,i)=>{const next=frames[i+1]?.t??duration;list.push(`file '${f.file}'`,`duration ${Math.max(.001,next-f.t).toFixed(6)}`)});
  list.push(`file '${frames.at(-1).file}'`);fs.writeFileSync(path.join(work,'frames.ffconcat'),list.join('\n')+'\n');
  fs.mkdirSync(path.join(__dirname,'public'),{recursive:true});
  const output=path.join(__dirname,'public',plan.asset);
  const run=spawnSync('ffmpeg',['-y','-v','error','-f','concat','-safe','0','-i',path.join(work,'frames.ffconcat'),'-vf','fps=25,tpad=stop_mode=clone:stop_duration=1','-frames:v',String(timeline.durationInFrames),'-c:v','libvpx-vp9','-b:v','0','-crf','22','-cpu-used','4','-row-mt','1','-threads','4','-pix_fmt','yuv420p','-an',output],{stdio:'inherit'});
  assert.equal(run.status,0);timeline.source.assetSha256=hash(output);fs.writeFileSync(path.join(__dirname,plan.timeline),JSON.stringify(timeline,null,2)+'\n');
}
(async()=>{
  try {
    server=http.createServer((req,res)=>{if(new URL(req.url,'http://local').pathname!=='/preview.html')return res.writeHead(404).end();res.writeHead(200,{'Content-Type':'text/html;charset=utf-8','Cache-Control':'no-store'});res.end(fs.readFileSync(source));});
    await new Promise(r=>server.listen(0,'127.0.0.1',r));
    browser=await chromium.launch({args:['--disable-background-timer-throttling','--disable-renderer-backgrounding']});
    const context=await browser.newContext({viewport:{width,height},deviceScaleFactor:1,locale:'zh-CN',timezoneId:'Asia/Singapore'});
    await context.route('**/*',r=>new URL(r.request().url()).hostname==='127.0.0.1'?r.continue():r.abort());
    await context.addInitScript(cursor);const a=await context.newPage();a.setDefaultTimeout(10000);a.on('pageerror',e=>errors.push(e.message));
    await story(a,`http://127.0.0.1:${server.address().port}/preview.html`);
    const end=frame((await time(activePage))-origin);scenes.at(-1).to=end;
    for(let i=0;i<cues.length;i++)cues[i].endFrame=Math.min(Math.max(cues[i].endFrame,cues[i].startFrame+100),cues[i+1]?.startFrame??end);
    scenes[0].from=0;
    if(session){await session.send('Page.stopScreencast');await session.detach();session=null;}
    await Promise.all(writes);assert.deepEqual(errors,[]);assert.equal(hash(source),sourceHash);
    assert.deepEqual(scenes.map(s=>s.id),plan.scenes);
    const timeline={id:plan.id,asset:plan.asset,branch,fps,width,height,durationInFrames:end,cues,scenes,events,preparation,observedIds:ids,pageErrors:errors,source:{prototype:'recorded-preview.html',prototypeSha256:sourceHash,branchConfigSha256:hash(path.join(__dirname,'branches.json')),recordingScriptSha256:hash(__filename),planSha256:hash(path.join(__dirname,'plan.json')),mode:formal?'real CDP capture':'UI rehearsal only'}};
    fs.writeFileSync(path.join(work,'events.json'),JSON.stringify(timeline,null,2)+'\n');fs.writeFileSync(path.join(work,'frames.json'),JSON.stringify(frames));
    if(formal)encode(timeline);
    console.log(JSON.stringify({mode:timeline.source.mode,work,frames:end,seconds:end/fps,ids},null,2));
  }catch(e){if(activePage)await activePage.screenshot({path:path.join(work,'failure.png')}).catch(()=>{});fs.writeFileSync(path.join(work,'error.txt'),String(e.stack));throw e;}
  finally{if(browser)await browser.close();if(server)server.close();}
})().catch(e=>{console.error(e);process.exit(1)});
