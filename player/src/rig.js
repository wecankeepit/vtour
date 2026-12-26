// Chase rig: camera behind the rail point along the smoothed heading, at a
// preset height above ground, looking at a point ahead on the rail. Gaze
// offsets rotate the look direction around the camera.
import * as Cesium from 'cesium';
import { angleDiffDeg, offsetLatLon, sampleAt } from './rail.js';

export const PRESETS = {
  1: { name: 'eye level', distance: 4, height: 1.8, lookAhead: 25, lookHeight: 1.6, clearance: 1.5 },
  2: { name: 'low chase', distance: 45, height: 24, lookAhead: 35, lookHeight: 4, clearance: 12 },
  3: { name: 'high overview', distance: 170, height: 150, lookAhead: 80, lookHeight: 0, clearance: 25 },
};

const HEADING_TAU_S = 0.9;
const DEG = Math.PI / 180;

export function createRig(camera) {
  const st = { yaw: Number.NaN, zoom: 1, preset: 2, last: null };
  const scratch = {
    enu: new Cesium.Matrix4(),
    inv: new Cesium.Matrix4(),
    dir: new Cesium.Cartesian3(),
    local: new Cesium.Cartesian3(),
    up: new Cesium.Cartesian3(),
    right: new Cesium.Cartesian3(),
  };

  function preset() {
    return PRESETS[st.preset];
  }

  /** Where the rig wants the camera this frame, before the floor is applied. */
  function plan(idx, ctrl, dt, groundBias = 0) {
    const p = preset();
    const here = sampleAt(idx, ctrl.s);
    if (!Number.isFinite(st.yaw)) st.yaw = here.heading;
    const k = 1 - Math.exp(-dt / HEADING_TAU_S);
    st.yaw = (st.yaw + angleDiffDeg(st.yaw, here.heading) * k + 360) % 360;
    const d = p.distance * st.zoom;
    const cam = offsetLatLon(here.lat, here.lon, st.yaw + 180, d);
    const ahead = sampleAt(idx, ctrl.s + p.lookAhead * Math.max(0.6, st.zoom));
    return {
      here,
      cam: { ...cam, wantH: here.groundEllM + groundBias + p.height * st.zoom },
      look: { lat: ahead.lat, lon: ahead.lon, h: ahead.groundEllM + groundBias + p.lookHeight },
      clearance: p.clearance,
      // Probe points: under the camera, under where it will be in ~1.5 s, and
      // halfway along the sight line.
      probes: [
        cam,
        offsetLatLon(cam.lat, cam.lon, st.yaw, Math.max(8, ctrl.velocity * 1.5)),
        { lat: (cam.lat + here.lat) / 2, lon: (cam.lon + here.lon) / 2 },
      ],
    };
  }

  /** Apply a planned pose with the final camera height and the gaze offsets. */
  function apply(plan_, camH, ctrl) {
    const pos = Cesium.Cartesian3.fromDegrees(plan_.cam.lon, plan_.cam.lat, camH);
    const tgt = Cesium.Cartesian3.fromDegrees(plan_.look.lon, plan_.look.lat, plan_.look.h);
    Cesium.Transforms.eastNorthUpToFixedFrame(pos, Cesium.Ellipsoid.WGS84, scratch.enu);
    Cesium.Matrix4.inverseTransformation(scratch.enu, scratch.inv);
    Cesium.Cartesian3.subtract(tgt, pos, scratch.dir);
    Cesium.Matrix4.multiplyByPointAsVector(scratch.inv, scratch.dir, scratch.local);
    const l = scratch.local;
    let yaw = Math.atan2(l.x, l.y);
    let pitch = Math.atan2(l.z, Math.hypot(l.x, l.y));
    yaw += ctrl.headingOffset * DEG;
    pitch = Math.max(-89 * DEG, Math.min(60 * DEG, pitch + ctrl.pitchOffset * DEG));
    const cp = Math.cos(pitch);
    Cesium.Cartesian3.fromElements(Math.sin(yaw) * cp, Math.cos(yaw) * cp, Math.sin(pitch), scratch.local);
    const dir = Cesium.Matrix4.multiplyByPointAsVector(scratch.enu, scratch.local, new Cesium.Cartesian3());
    Cesium.Cartesian3.normalize(dir, dir);
    const upLocal = Cesium.Matrix4.multiplyByPointAsVector(
      scratch.enu,
      Cesium.Cartesian3.UNIT_Z,
      scratch.up,
    );
    const right = Cesium.Cartesian3.normalize(Cesium.Cartesian3.cross(dir, upLocal, scratch.right), scratch.right);
    const up = Cesium.Cartesian3.normalize(Cesium.Cartesian3.cross(right, dir, new Cesium.Cartesian3()), new Cesium.Cartesian3());
    camera.setView({ destination: pos, orientation: { direction: dir, up } });
    st.last = { lat: plan_.cam.lat, lon: plan_.cam.lon, h: camH, headingDeg: (yaw / DEG + 360) % 360, pitchDeg: pitch / DEG };
    return st.last;
  }

  return {
    plan,
    apply,
    state: st,
    preset,
    setPreset(n) {
      if (PRESETS[n]) st.preset = Number(n);
    },
    zoomBy(f) {
      st.zoom = Math.max(0.4, Math.min(3, st.zoom * f));
    },
  };
}
