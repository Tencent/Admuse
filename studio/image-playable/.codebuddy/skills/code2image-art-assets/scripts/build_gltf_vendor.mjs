// Build step: bundle the browser 3D runtime into self-contained ES modules.
//
// Downstream `assets.js` imports `vendor/gltf-loader.js`, and `qa` needs
// `vendor/three.module.js` to actually draw a GLB in a browser. Shipping both
// means a 3D bundle can be loaded and verified without any CDN or build tool on
// the consuming side.
import { copyFileSync, readFileSync, mkdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');
const vendorDir = resolve(root, 'vendor');
mkdirSync(vendorDir, { recursive: true });

await build({
  entryPoints: [resolve(root, 'scripts/vendor/gltf-loader-entry.js')],
  outfile: resolve(vendorDir, 'gltf-loader.js'),
  bundle: true,
  format: 'esm',
  minify: true,
  legalComments: 'none',
  target: ['es2020'],
  mainFields: ['module', 'main'],
  absWorkingDir: root,
});

// three itself is referenced by the QA page to build a scene and renderer, so it
// must be a real module in the bundle, not an import the page resolves itself.
copyFileSync(resolve(root, 'node_modules/three/build/three.module.min.js'),
             resolve(vendorDir, 'three.module.js'));

const result = {
  ok: true,
  gltfLoader: { path: 'vendor/gltf-loader.js', bytes: readFileSync(resolve(vendorDir, 'gltf-loader.js')).length },
  three: { path: 'vendor/three.module.js', bytes: readFileSync(resolve(vendorDir, 'three.module.js')).length },
};
console.log(JSON.stringify(result));
