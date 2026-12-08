import {Composition} from 'remotion';
import {getFilm} from './catalog';
import {ProductFilm} from './ProductFilm';
import {moviePropsSchema, type MovieProps} from './schema';

const alice = getFilm('Alice'), zhou = getFilm('Zhou');
const share = getFilm('ShareAndFind');
const update = getFilm('UpdateConclusion');
const AliceFilm = (props: MovieProps) => <ProductFilm film={alice} {...props}/>;
const ZhouFilm = (props: MovieProps) => <ProductFilm film={zhou} {...props}/>;

const ShareAndFindFilm = (props: MovieProps) => <ProductFilm film={share} {...props}/>;

const UpdateConclusionFilm = (props: MovieProps) => <ProductFilm film={update} {...props}/>;

// Inline defaultProps enables Studio Save for each film.
// centerX/centerY are normalized source coordinates; easing controls the following segment.
export const RemotionRoot = () => <>
  <Composition
    id="Alice" component={AliceFilm} schema={moviePropsSchema}
    width={alice.width} height={alice.height} fps={alice.fps} durationInFrames={alice.durationInFrames}
    defaultProps={{
      camera: [{frame: 0, zoom: 1, centerX: 0.5, centerY: 0.5, easing: 'linear'}],
      showCaptions: true,
    }}
  />
  <Composition
    id="Zhou" component={ZhouFilm} schema={moviePropsSchema}
    width={zhou.width} height={zhou.height} fps={zhou.fps} durationInFrames={zhou.durationInFrames}
    defaultProps={{
      camera: [{frame: 0, zoom: 1, centerX: 0.5, centerY: 0.5, easing: 'linear'}],
      showCaptions: true,
    }}
  />
  <Composition
    id="ShareAndFind" component={ShareAndFindFilm} schema={moviePropsSchema}
    width={share.width} height={share.height} fps={share.fps} durationInFrames={share.durationInFrames}
    defaultProps={{
      camera: [{frame: 0, zoom: 1, centerX: 0.5, centerY: 0.5, easing: 'linear'}],
      showCaptions: true,
    }}
  />
  <Composition
    id="UpdateConclusion" component={UpdateConclusionFilm} schema={moviePropsSchema}
    width={update.width} height={update.height} fps={update.fps} durationInFrames={update.durationInFrames}
    defaultProps={{
      camera: [{frame: 0, zoom: 1, centerX: 0.5, centerY: 0.5, easing: 'linear'}],
      showCaptions: true,
    }}
  />
</>;
