import {Video} from '@remotion/media';
import '@fontsource/noto-sans-sc/400.css';
import {useEffect, useState} from 'react';
import {AbsoluteFill, cancelRender, continueRender, delayRender, staticFile, useCurrentFrame} from 'remotion';
import {cueAtFrame, type Timeline} from './timeline';

const useCaptionFont = (timeline: Timeline) => {
  const [handle] = useState(() => delayRender('加载随包中文字幕字体'));
  useEffect(() => {
    let completed = false;
    const finish = () => {if (!completed) {completed = true; continueRender(handle);}};
    const text = timeline.cues.map(cue => cue.text).join('');
    document.fonts.load('400 30px "Noto Sans SC"', text || '中文字幕').then(faces => {
      if (!faces.length) throw new Error('无法加载随包中文字幕字体。');
      const context = document.createElement('canvas').getContext('2d');
      if (!context) throw new Error('无法检查字幕宽度。');
      context.font = '400 30px "Noto Sans SC"';
      for (const cue of timeline.cues) {
        const lines = cue.text.split('\n');
        if (lines.some(line => context.measureText(line).width > 336)) {
          throw new Error(`字幕 ${cue.id} 超出底板宽度，请录制作者调整换行。`);
        }
        if ((cue.position === 'top' ? 140 : 820) + 30 + lines.length * 45 > 1080) {
          throw new Error(`字幕 ${cue.id} 超出画面高度。`);
        }
      }
      finish();
    }).catch(error => {cancelRender(error); finish();});
    return finish;
  }, [handle, timeline]);
};

const CaptionLayer = ({timeline}: {timeline: Timeline}) => {
  const frame = useCurrentFrame();
  const cue = cueAtFrame(timeline.cues, frame);
  if (!cue) return null;
  const lines = cue.text.split('\n');
  return <AbsoluteFill style={{pointerEvents: 'none'}}>
    <svg width={1920} height={1080} aria-label={cue.text} data-cue-id={cue.id}>
      <g transform={`translate(1520 ${cue.position === 'top' ? 140 : 820})`}>
        <rect width={381} height={31 + lines.length * 45} rx={16} fill="rgba(30,36,32,.9215686274509803)"/>
        <text fontFamily="Noto Sans SC" fontSize={30} fontWeight={400} fill="#ffffff" xmlSpace="preserve">
          {lines.map((line, index) => <tspan key={index} x={22} y={42 + index * 45}>{line}</tspan>)}
        </text>
      </g>
    </svg>
  </AbsoluteFill>;
};

export const recordingComponent = (filename: string) => function ScreenRecording(timeline: Timeline) {
  useCaptionFont(timeline);
  return <AbsoluteFill>
    <Video name="真实界面" src={staticFile(filename)} muted objectFit="contain"
      style={{position: 'absolute', left: 0, top: 0, width: 1920, height: 1080}}/>
    <CaptionLayer timeline={timeline}/>
  </AbsoluteFill>;
};
