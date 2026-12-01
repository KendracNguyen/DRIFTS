// Copies the phone app (Raspberry/drifts/app, the single source) into www/ for Capacitor,
// and the app icon into assets/ for @capacitor/assets.
import { cpSync, mkdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const app = join(here, '..', 'Raspberry', 'drifts', 'app');
const www = join(here, 'www');

rmSync(www, { recursive: true, force: true });
cpSync(app, www, { recursive: true, filter: (src) => !src.endsWith('README.md') });
mkdirSync(join(here, 'assets'), { recursive: true });
cpSync(join(app, 'icons', 'icon-512.png'), join(here, 'assets', 'icon-only.png'));
console.log('www/ ready from', app);
