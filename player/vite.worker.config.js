// The dev server of a cloud render worker (engine/cloudrender.py): serves mesh.html to the worker's own headless Chrome and hands
// /v1/3dtiles/ to the relay (engine/cloudworker/relay.py), which adds the VM's attached service account token and bills the
// quota project named in the job. No key, no .env, no secret on the machine; the page loads its tiles from its own origin
// (src/google3d.js, __RELAY_3D__).
import { defineConfig } from 'vite';
import cesium from 'vite-plugin-cesium';

export default defineConfig({
  define: { __GOOGLE_3D_KEY__: 'null', __MAPILLARY_TOKEN__: '""', __RELAY_3D__: 'true' },
  plugins: [cesium()],
  server: {
    host: '127.0.0.1',
    port: 4175,
    strictPort: true,
    proxy: { '/v1/3dtiles/': 'http://127.0.0.1:4190' },
  },
});
