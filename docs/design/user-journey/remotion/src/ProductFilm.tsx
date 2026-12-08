import {AbsoluteFill, OffthreadVideo, Sequence, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import {CaptionOverlay} from './CaptionOverlay';
import {sampleCamera, cameraTransform} from './camera';
import {useCaptionFont} from './fonts';
import type {Film, MovieProps} from './schema';

export const ProductFilm = ({film, camera, showCaptions}: MovieProps & {film: Film}) => {
  const frame = useCurrentFrame();
  const {width, height, durationInFrames} = useVideoConfig();
  useCaptionFont(film.captions.map(caption => caption.text).join(''));
  const pose = sampleCamera(frame, camera);
  const transform = cameraTransform(pose, width, height);
  return <AbsoluteFill style={{backgroundColor: '#ffffff', overflow: 'hidden'}}>
    <Sequence name={`素材 · ${film.id}`} durationInFrames={durationInFrames}>
      <AbsoluteFill data-camera-zoom={pose.zoom} style={{transform: `translate(${transform.translateX}px, ${transform.translateY}px) scale(${pose.zoom})`, transformOrigin: '50% 50%'}}>
        <OffthreadVideo name={film.title} src={staticFile(film.asset)} muted style={{width: '100%', height: '100%', objectFit: 'cover'}}/>
      </AbsoluteFill>
    </Sequence>
    <Sequence name="场景" durationInFrames={durationInFrames} layout="none">
      {film.scenes.map(scene => <Sequence key={scene.id} name={scene.title} from={scene.from} durationInFrames={scene.to-scene.from} layout="none"><span data-scene-id={scene.id} style={{display: 'none'}}/></Sequence>)}
    </Sequence>
    {showCaptions ? <Sequence name="字幕" durationInFrames={durationInFrames} layout="none">
      {film.captions.map((caption, index) => <Sequence key={index} name={caption.text.replace(/\n/g, ' ')} from={caption.from} durationInFrames={caption.to-caption.from}><CaptionOverlay caption={caption}/></Sequence>)}
    </Sequence> : null}
  </AbsoluteFill>;
};
