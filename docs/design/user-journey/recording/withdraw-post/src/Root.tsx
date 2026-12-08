import {Composition} from 'remotion';
import {DeletePost} from './Film';
import {parseTimeline} from './timeline';

export const Root = () => <Composition
  id="DeletePost"
  component={DeletePost}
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
