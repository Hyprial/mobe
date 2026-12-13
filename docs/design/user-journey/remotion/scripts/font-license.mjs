import {createRequire} from 'node:module';
import {dirname, join} from 'node:path';
import {copyFileSync, existsSync} from 'node:fs';
const require = createRequire(import.meta.url);
const root = dirname(require.resolve('@fontsource/noto-sans-sc/package.json'));
const license = ['LICENSE', 'OFL.txt', 'LICENSE.txt'].map(file => join(root, file)).find(existsSync);
if (!license) throw new Error('Bundled Noto Sans SC license was not found');
copyFileSync(license, new URL('../build/NotoSansSC-OFL.txt', import.meta.url));
