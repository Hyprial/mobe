import {useEffect, useState} from 'react';
import {AbsoluteFill, Composition, Sequence, cancelRender, continueRender, delayRender, registerRoot, staticFile} from 'remotion';
import {Video} from '@remotion/media';
import '@fontsource/noto-sans-sc/400.css';

type Cue = {id:string;startFrame:number;endFrame:number;text:string;position?:'top'|'bottom'};
type Timeline = {fps:number;width:number;height:number;durationInFrames:number;cues:Cue[];asset:string};
function Film(t:Timeline) {
  const [handle] = useState(()=>delayRender('加载中文字幕'));
  useEffect(()=>{
    document.fonts.load('400 30px "Noto Sans SC"',t.cues.map(c=>c.text).join('')||'字幕').then(()=>{
      const ctx=document.createElement('canvas').getContext('2d');
      if(!ctx)throw Error('无法测量字幕。');
      ctx.font='400 30px "Noto Sans SC"';
      for(const c of t.cues)for(const line of c.text.split('\n'))if(ctx.measureText(line).width>350)throw Error('字幕过宽：'+c.id);
      continueRender(handle);
    }).catch(e=>cancelRender(e));
  },[handle,t]);
  return <AbsoluteFill>
    <Video src={staticFile(t.asset)} muted style={{position:'absolute',left:0,top:0,width:1920,height:1080}}/>
    {t.cues.map(c=><Sequence key={c.id} from={c.startFrame} durationInFrames={c.endFrame-c.startFrame}>
      <div data-cue-id={c.id} style={{position:'absolute',left:1510,top:c.position==='top'?120:820,width:390,boxSizing:'border-box',padding:'14px 20px',borderRadius:16,background:'rgba(30,36,32,.93)',color:'#fff',fontFamily:'Noto Sans SC',fontSize:30,fontWeight:400,lineHeight:'45px',whiteSpace:'pre',pointerEvents:'none'}}>{c.text}</div>
    </Sequence>)}
  </AbsoluteFill>;
}
const Root=()=> <><Composition id="BranchB08" component={Film} width={1920} height={1080} fps={25} durationInFrames={1} defaultProps={{fps:25,width:1920,height:1080,durationInFrames:1,cues:[],asset:'branch-b08.webm'}} calculateMetadata={({props})=>({durationInFrames:props.durationInFrames,props})}/>
<Composition id="BranchB02" component={Film} width={1920} height={1080} fps={25} durationInFrames={1} defaultProps={{fps:25,width:1920,height:1080,durationInFrames:1,cues:[],asset:'branch-b02.webm'}} calculateMetadata={({props})=>({durationInFrames:props.durationInFrames,props})}/>
<Composition id="BranchB07" component={Film} width={1920} height={1080} fps={25} durationInFrames={1} defaultProps={{fps:25,width:1920,height:1080,durationInFrames:1,cues:[],asset:'branch-b07.webm'}} calculateMetadata={({props})=>({durationInFrames:props.durationInFrames,props})}/></>;
registerRoot(Root);
