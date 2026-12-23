/**
 * Decision record (#2136, 2026-12-23): decode the selected image locally with the same decoder as the camera.
 * The packaged mobile CSP restricts image URLs. Decode directly from the selected File and release the bitmap
 * on every exit path. Try bounded canvas sizes from small to large.
 */
import { decodeQrPixels } from './qr-matrix';

export type QrImageDecoder = (file: File) => Promise<string | null>;

const IMAGE_SIZES = [640, 1024, 1600];

export const decodeQrImage: QrImageDecoder = async (file) => {
  const canvas = document.createElement('canvas');
  const image = await createImageBitmap(file);
  try {
    const context = canvas.getContext('2d', { willReadFrequently: true });
    if (!context) throw new Error('Image canvas unavailable');

    const longestSide = Math.max(image.width, image.height);
    for (const size of IMAGE_SIZES) {
      const scale = Math.min(1, size / longestSide);
      const width = Math.max(1, Math.round(image.width * scale));
      const height = Math.max(1, Math.round(image.height * scale));
      canvas.width = width;
      canvas.height = height;
      context.fillStyle = 'white';
      context.fillRect(0, 0, width, height);
      context.drawImage(image, 0, 0, width, height);
      const text = decodeQrPixels(context.getImageData(0, 0, width, height).data, width, height);
      if (text !== null || scale === 1) return text;
    }
    return null;
  } finally {
    canvas.width = 0;
    canvas.height = 0;
    image.close();
  }
};
