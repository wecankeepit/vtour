// Firebase web config for project your-project-id, app "v-tour": public client config, safe in the
// browser (access is enforced by Auth and the security rules). From
//   firebase apps:sdkconfig web your-app-id --project your-project-id
export const firebaseConfig = {
  apiKey: 'your-firebase-web-api-key',
  authDomain: 'your-project-id.firebaseapp.com',
  projectId: 'your-project-id',
  storageBucket: 'your-project-id.firebasestorage.app',
  messagingSenderId: '000000000000',
  appId: 'your-app-id',
};

// The only account that may use the app. The real gate is the security rules (firestore.rules,
// storage.rules); this check only decides which screen to show.
export const OWNER_EMAIL = 'you@example.com';

// The public example (`npm run build:demo`): anyone may open it, so there is no sign-in, no Firebase and no making of
// tours. Its tours are made from openly licensed pictures (tools/open_tour.py) and stand beside the page, at /tour-data/.
const env = import.meta.env || {}; // undefined under node --test
export const DEMO = env.VITE_DEMO === '1';
// Where its prompt box asks (functions/index.js); none, no box.
export const WIKIWARE_SERVER = env.VITE_WIKIWARE_SERVER || '';

// The tour the player opens (v1: Mount Vernon only).
export const DEFAULT_TOUR = env.VITE_DEFAULT_TOUR || 'mount-vernon-place-baltimore-to-inner-harbor-baltimore-easy-walk';
