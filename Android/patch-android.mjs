// After `npx cap add android`: what the generated project does not have.
//  - camera (phone-camera face check) and location (GPS speed) permissions
//  - plain http to the Pi on the local network (it serves http://<pi>:8080)
import { readFileSync, writeFileSync } from 'node:fs';

const path = 'android/app/src/main/AndroidManifest.xml';
let xml = readFileSync(path, 'utf8');
const perms = ['CAMERA', 'ACCESS_FINE_LOCATION', 'ACCESS_COARSE_LOCATION'];
for (const p of perms) {
  const line = `<uses-permission android:name="android.permission.${p}" />`;
  if (!xml.includes(line)) xml = xml.replace('</manifest>', `    ${line}\n</manifest>`);
}
if (!xml.includes('<uses-feature android:name="android.hardware.camera"'))
  xml = xml.replace('</manifest>', '    <uses-feature android:name="android.hardware.camera" android:required="false" />\n</manifest>');
if (!xml.includes('usesCleartextTraffic'))
  xml = xml.replace('<application', '<application\n        android:usesCleartextTraffic="true"');
writeFileSync(path, xml);
console.log('AndroidManifest.xml patched:', perms.join(', '), '+ cleartext to the Pi');
