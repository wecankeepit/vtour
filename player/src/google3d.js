// Google Photorealistic 3D Tiles with an explicit browser key, as godseye's
// src/maps/google3d.js does (createGoogleDirectTileset). The key is passed to
// the source rather than set SDK-wide; Cesium attaches Google's credit to the
// tileset, and the viewer's credit display keeps it on screen.

export async function loadGoogleTileset(Cesium, key) {
  // A cloud worker (engine/cloudrender.py, player/vite.worker.config.js): no key on the machine; the page asks its own
  // origin, whose dev server hands /v1/3dtiles/ to a relay that adds the attached service account's token.
  if (typeof __RELAY_3D__ !== 'undefined' && __RELAY_3D__) {
    return Cesium.Cesium3DTileset.fromUrl('/v1/3dtiles/root.json', { showCreditsOnScreen: true, maximumScreenSpaceError: 12 });
  }
  key = String(key || '').trim();
  if (!key) throw new Error('GOOGLE_MAPS_API_KEY is not set in journey-engine/.env');
  return Cesium.createGooglePhotorealistic3DTileset(
    { key, onlyUsingWithGoogleGeocoder: true },
    { maximumScreenSpaceError: 12 },
  );
}
