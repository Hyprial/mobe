const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const http = require('node:http');
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const {chromium} = require('playwright');
const plan = require('./plan.json');
const argv = process.argv.slice(2);
const arg = name => argv.includes(name) ? argv[argv.indexOf(name) + 1] : null;
const formal = argv.includes('--record');
assert(formal !== argv.includes('--trial'), 'Choose --record or --trial.');
const hash = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const source = path.resolve(arg('--prototype') || path.join(__dirname, 'recorded-preview.html'));
const sourceHash = hash(source);
if (formal) assert.equal(sourceHash, plan.approvedPrototypeSha256, 'Prototype is not the approved recording version.');
const root = path.join(__dirname, 'raw');
fs.mkdirSync(root, {recursive:true});
const work = fs.mkdtempSync(path.join(root, formal ? 'take-' : 'trial-'));
for (const name of ['record.cjs','SCRIPT.md','plan.json']) fs.copyFileSync(path.join(__dirname,name),path.join(work,name));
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
async function setupGuest(z) {
  await pause(2);await click(z,btn(z,'立即加入'),'zhou.setup.begin');
  await pause(1);await click(z,btn(z,'使用示例账号登录'),'zhou.login');
  await z.getByRole('heading',{name:'为 mobe 配置 AI 引擎'}).waitFor();await pause(1.5);
  await z.getByLabel('AI 引擎',{exact:true}).selectOption('Pi');await mark('zhou.engine.Pi',z,z.getByLabel('AI 引擎',{exact:true}));
  await click(z,btn(z,'使用示例密钥'),'zhou.key.sample');await pause(1);
  await click(z,btn(z,'连接'),'zhou.connect');await z.getByLabel('发消息',{exact:true}).waitFor();
}
async function story(a,base) {
  await a.goto(base);await a.getByRole('heading',{name:'你好，我是 mobe'}).waitFor();await capture(a,'Alice');
  await startScene('F01','从空白入口开始','原型演示 · 本机模拟\n从第一条对话开始。');await pause(3);
  await click(a,btn(a,'立即加入'),'setup.begin');await pause(2);await endCaption();
  await startScene('F02','登录并准备设备','Alice 登录示例账号，\n准备当前设备。');
  await click(a,btn(a,'使用示例账号登录'),'account.login');await visible(a,a.getByRole('heading',{name:'正在准备当前设备'}),'device.preparing');
  await a.getByRole('heading',{name:'为 mobe 配置 AI 引擎'}).waitFor();await pause(2.5);await endCaption();
  await startScene('F03','从 Pi 指引返回配置','没有引擎时，\n先看 Pi 的准备步骤。');
  await click(a,btn(a,'我还没有这些引擎'),'pi.guide.open');await visible(a,a.getByRole('dialog',{name:'准备 Pi',exact:true}),'pi.guide.visible');await pause(5);await endCaption();
  await click(a,btn(a,'使用 Pi'),'pi.guide.use');await pause(1.5);
  await startScene('F04','用示例凭据进入聊天','这里使用示例凭据，\n不会连接真实模型。');
  assert.equal(await a.getByLabel('AI 引擎',{exact:true}).inputValue(),'Pi');
  await click(a,btn(a,'使用示例密钥'),'key.sample');await pause(1.5);await click(a,btn(a,'连接'),'engine.connect');
  await visible(a,a.getByRole('heading',{name:'正在连接 Pi'}),'engine.connecting');await a.getByLabel('发消息',{exact:true}).waitFor();await pause(2);await endCaption();
  const input=a.getByLabel('发消息',{exact:true});
  await startScene('F05','发送第一个实际任务','先把周末要做的事\n交给 mobe。');
  await click(a,btn(a,'安排周末待办'),'starter.todo.select');assert.equal(await a.locator('.chat-msg').count(),0);await pause(3);await endCaption();
  await mark('task.send',a,input,{text:await input.inputValue()});await input.press('Enter');await visible(a,a.locator('.chat-msg').filter({hasText:'先去还书'}),'task.result.visible');await pause(5.5);
  await startScene('F06','继续原任务','接着追问，\n仍结合刚才的任务。');
  await type(a,input,'只有半小时，先做哪一件？','task.followup');await mark('task.followup.send',a,input);await input.press('Enter');await a.getByText(/半小时先去还书/).waitFor();await endCaption();await pause(5);
  await startScene('F07','从回复创建个人助手','这类任务要常做，\n可以创建专门的助手。');
  await click(a,btn(a,'创建待办助手'),'agent.draft.open');await pause(2);await endCaption();
  await type(a,a.getByLabel('Agent 名称',{exact:true}),'周末小帮手','agent.name');
  await type(a,a.getByLabel('职责',{exact:true}),'整理待办并安排先后顺序','agent.role');await pause(4);
  await click(a,btn(a,'创建并试聊'),'agent.create');ids.agentId=await a.evaluate(()=>window.firstRun.agents[0].id);await pause(2);
  await startScene('F08','用自己的材料试聊','换成自己的两件事，\n直接得到待办清单。');
  await type(a,input,'今天订会议室，周五整理材料','agent.trial');await mark('agent.trial.send',a,input);await input.press('Enter');
  await visible(a,a.locator('.chat-msg').filter({hasText:'1. 今天订会议室'}),'agent.trial.result');await endCaption();await pause(5);
  await startScene('F09','创建组织','接下来创建组织，\n让成员一起使用助手。');
  await card(a,'加入或创建组织');await type(a,a.getByPlaceholder('例如 Acme'),'Acme','organization.name');await click(a,btn(a,'创建组织'),'organization.create');await pause(3);await endCaption();
  await startScene('F10','邀请小周加入组织','Alice 发出本机邀请，\n让小周加入 Acme。');
  await card(a,'邀请成员');await pause(3);await endCaption();
  const [z]=await Promise.all([a.waitForEvent('popup'),click(a,btn(a,'打开小周邀请'),'organization.invite.open')]);
  z.setDefaultTimeout(10000);z.on('pageerror',e=>errors.push(e.message));await z.waitForLoadState('domcontentloaded');await capture(z,'小周');
  await startScene('F11','小周接受组织邀请','小周打开邀请，\n先完成自己的首次设置。');await setupGuest(z);await endCaption();await pause(2);
  const joining=await visible(z,btn(z,'加入 Acme'),'organization.join.ready');cues.push({id:'F11-join',sceneId:'F11',startFrame:joining.frame,endFrame:null,text:'小周确认加入 Acme，\n组织与群成员分别确认。',position:'bottom'});await pause(2);await click(z,btn(z,'加入 Acme'),'organization.join');await pause(2);
  await capture(a,'Alice');await a.waitForFunction(()=>window.HandoffDemo.snapshot().orgMembers.includes('zhou'));
  await endCaption();const arrival=await mark('alice.return',a,null);cues.push({id:'F11-arrival',sceneId:'F11',startFrame:arrival.frame,endFrame:null,text:'Alice 看见小周\n已加入 Acme。',position:'bottom'});await click(a,btn(a,'返回对话'),'invite.close');await visible(a,a.locator('.side').getByText('已加入 Acme',{exact:true}),'organization.arrival.visible');await pause(4);await endCaption();
  await startScene('F12','选择成员和助手建群','Alice 把小周和助手\n选进同一个群。');
  await card(a,'创建群聊');await type(a,a.getByLabel('群聊名称',{exact:true}),'周末协作','group.name');
  const search=a.getByLabel('搜索联系人或 Agent',{exact:true});await type(a,search,'小周','group.search.zhou');
  await click(a,a.getByRole('checkbox',{name:'小周',exact:true}),'group.select.zhou');await pause(1.5);
  await type(a,search,'周末小帮手','group.search.agent');await click(a,a.getByRole('checkbox',{name:'周末小帮手 · Alice 的 Agent',exact:true}),'group.select.agent');await pause(3);
  await click(a,a.getByRole('region',{name:'选择群成员'}).getByRole('button',{name:'创建群聊',exact:true}),'group.create');
  ids.groupId=await a.evaluate(()=>window.HandoffDemo.snapshot().group.id);await endCaption();await pause(3);
  await capture(z,'小周');await startScene('F13','成员在群里使用自建助手','小周直接点名\nAlice 创建的助手。');
  const zi=z.getByLabel('发消息',{exact:true});await type(z,zi,'@周末小帮手 今天预约会议室，周五复核材料。','group.agent.request');
  await mark('group.agent.send',z,zi);await zi.press('Enter');await visible(z,z.locator('.chat-msg').filter({hasText:'1. 今天预约会议室'}),'group.agent.result');await endCaption();await pause(6);
  const snap=await z.evaluate(()=>window.HandoffDemo.snapshot());const answer=snap.messages.find(m=>m.author===ids.agentId);assert(answer);ids.requestId=answer.requestId;ids.replyId=answer.id;
  await capture(a,'Alice');await a.locator('.chat-msg').filter({hasText:'1. 今天预约会议室'}).waitFor();await pause(3);
  await startScene('F14','刷新后接着使用','刷新后，私聊和群聊\n都能接着使用。');
  await mark('alice.reload',a,null);await a.reload();await a.getByLabel('发消息',{exact:true}).waitFor();await pause(2);
  await click(a,a.locator('.side').getByText('mobe',{exact:true}),'history.mobe.open');await a.getByText(/半小时先去还书/).waitFor();await pause(3);
  await click(a,a.locator('.side').getByText('周末小帮手',{exact:true}),'history.agent.open');await a.locator('.chat-msg').filter({hasText:'1. 今天订会议室'}).waitFor();await pause(3);
  await click(a,a.locator('.side').getByText('周末协作',{exact:true}),'history.group.open');await a.locator(`[data-message-id="${ids.replyId}"]`).waitFor();await endCaption();await pause(5);
  const final=await a.evaluate(()=>window.HandoffDemo.snapshot());assert.equal(final.group.id,ids.groupId);assert(final.messages.some(m=>m.id===ids.replyId));
  assert.equal(await z.evaluate(()=>window.firstRun.agents.length),0);
  fs.writeFileSync(path.join(work,'final-state.json'),JSON.stringify(final,null,2));
}
function encode(timeline) {
  const duration=timeline.durationInFrames/fps;
  const list=['ffconcat version 1.0'];
  frames.forEach((f,i)=>{const next=frames[i+1]?.t??duration;list.push(`file '${f.file}'`,`duration ${Math.max(.001,next-f.t).toFixed(6)}`)});
  list.push(`file '${frames.at(-1).file}'`);fs.writeFileSync(path.join(work,'frames.ffconcat'),list.join('\n')+'\n');
  fs.mkdirSync(path.join(__dirname,'public'),{recursive:true});
  const output=path.join(__dirname,'public','first-conversation.webm');
  const run=spawnSync('ffmpeg',['-y','-v','error','-f','concat','-safe','0','-i',path.join(work,'frames.ffconcat'),'-vf','fps=25,tpad=stop_mode=clone:stop_duration=1','-frames:v',String(timeline.durationInFrames),'-c:v','libvpx-vp9','-b:v','0','-crf','22','-cpu-used','4','-row-mt','1','-threads','4','-pix_fmt','yuv420p','-an',output],{stdio:'inherit'});
  assert.equal(run.status,0);timeline.source.assetSha256=hash(output);fs.writeFileSync(path.join(__dirname,'timeline.json'),JSON.stringify(timeline,null,2)+'\n');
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
    const timeline={id:plan.id,fps,width,height,durationInFrames:end,cues,scenes,events,observedIds:ids,pageErrors:errors,source:{prototype:'recorded-preview.html',prototypeSha256:sourceHash,recordingScriptSha256:hash(__filename),planSha256:hash(path.join(__dirname,'plan.json')),mode:formal?'real CDP capture':'UI rehearsal only'}};
    fs.writeFileSync(path.join(work,'events.json'),JSON.stringify(timeline,null,2)+'\n');fs.writeFileSync(path.join(work,'frames.json'),JSON.stringify(frames));
    if(formal)encode(timeline);
    console.log(JSON.stringify({mode:timeline.source.mode,work,frames:end,seconds:end/fps,ids},null,2));
  }catch(e){if(activePage)await activePage.screenshot({path:path.join(work,'failure.png')}).catch(()=>{});fs.writeFileSync(path.join(work,'error.txt'),String(e.stack));throw e;}
  finally{if(browser)await browser.close();if(server)server.close();}
})().catch(e=>{console.error(e);process.exit(1)});
