import source from './films.json';
import {filmListSchema, type Film} from './schema';

export const films = filmListSchema.parse(source);
export const getFilm = (id: Film['id']): Film => {
  const film = films.find(item => item.id === id);
  if (!film) throw new Error(`影片数据缺少 ${id}。`);
  return film;
};
