// Bundled Noto Sans SC Regular, SIL Open Font License 1.1. No runtime CDN requests.
import '@fontsource/noto-sans-sc/400.css';
import {useEffect, useState} from 'react';
import {cancelRender, continueRender, delayRender} from 'remotion';

export const captionFont = 'Noto Sans SC';
export const useCaptionFont = (text: string) => {
  const [handle] = useState(() => delayRender('加载随包中文字幕字体'));
  useEffect(() => {
    let finished = false;
    const finish = () => { if (!finished) { finished = true; continueRender(handle); } };
    document.fonts.load(`400 32px "${captionFont}"`, text || '中文字幕').then(faces => {
      if (!faces.length) throw new Error('无法加载随包中文字幕字体。');
      finish();
    }).catch(error => { cancelRender(error); finish(); });
    return finish;
  }, [handle, text]);
};
