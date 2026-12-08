import {AbsoluteFill} from 'remotion';
import {captionFont} from './fonts';
import type {Caption} from './schema';

export const CaptionOverlay = ({caption}: {caption: Caption}) => {
  const lines = caption.text.split('\n');
  const left = caption.paddingLeft ?? 22, right = caption.paddingRight ?? 22;
  const top = caption.paddingTop ?? 15, bottom = caption.paddingBottom ?? 15;
  const lineHeight = caption.lineHeight ?? caption.fontSize * 1.5;
  const ascent = caption.fontAscent ?? caption.fontSize * .9;
  const height = caption.height ?? top + ascent + (lines.length-1)*lineHeight + bottom;
  const edge = caption.originalRasterInclusiveEdges ? 1 : 0;
  const align = caption.textAlign ?? 'left';
  const x = align === 'center' ? caption.width/2 : align === 'right' ? caption.width-right : left;
  return <AbsoluteFill style={{pointerEvents: 'none'}}>
    <svg width="100%" height="100%" style={{overflow: 'hidden'}}>
      <g transform={`translate(${caption.x} ${caption.y})`}>
        <rect width={caption.width+edge} height={height+edge} rx={caption.borderRadius ?? 16} fill={caption.backgroundColor ?? 'rgba(30,36,32,.92)'}/>
        <text fontFamily={captionFont} fontSize={caption.fontSize} fontStyle={caption.fontStyle ?? 'normal'} fontWeight={caption.fontWeight ?? 400} fill={caption.color ?? '#ffffff'} letterSpacing={caption.letterSpacing ?? 0} textAnchor={align === 'center' ? 'middle' : align === 'right' ? 'end' : 'start'} xmlSpace="preserve">
          {lines.map((line, index) => <tspan key={index} x={x} y={top+ascent+index*lineHeight}>{line}</tspan>)}
        </text>
      </g>
    </svg>
  </AbsoluteFill>;
};
