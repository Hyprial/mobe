import {Composition} from 'remotion';
import {getFilm} from './catalog';
import {ProductFilm} from './ProductFilm';
import {moviePropsSchema, type MovieProps} from './schema';

const alice = getFilm('Alice'), zhou = getFilm('Zhou');
const AliceFilm = (props: MovieProps) => <ProductFilm film={alice} {...props}/>;
const ZhouFilm = (props: MovieProps) => <ProductFilm film={zhou} {...props}/>;

// Both films' persistent camera controls live here. Inline defaultProps enables Studio Save.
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
</>;
