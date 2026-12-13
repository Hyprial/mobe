import {Composition} from 'remotion';
import {recordingComponent} from './Film';
export {registerRoot} from 'remotion';
import {parseTimeline} from './timeline';

export const recordingRoot = (id: string, filename: string) => {
  const ScreenRecording = recordingComponent(filename);
  return () => <Composition
    id={id}
    component={ScreenRecording}
    width={1920}
    height={1080}
    fps={25}
    durationInFrames={1}
    defaultProps={{fps: 25, width: 1920, height: 1080, durationInFrames: 1, cues: []}}
    calculateMetadata={({props}) => {
      const timeline = parseTimeline(props);
      return {durationInFrames: timeline.durationInFrames, props: timeline};
    }}
  />;
};

export const Root = recordingRoot('DeletePost', 'withdraw-post.webm');
