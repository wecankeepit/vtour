// The public example (config.js DEMO): what differs from the owner's app. No sign-in and no New tour; the library says
// whose pictures these are; and the prompt box at the foot of the window (src/wikiware/, the same on every wikiware site).

import { WIKIWARE_SERVER } from './config.js';
import { el } from './gen/screens.js';
import { BLOOMWINNOW } from './wikiware/account.js';
import { startSite } from './wikiware/site.js';

const REPO = 'https://github.com/wecankeepit/vtour';
const link = (href, text) => el('a', { href, text, target: '_blank', rel: 'noopener' });

export function startDemo() {
  document.querySelector('#nav [data-go="newtour"]').hidden = true;
  document.getElementById('lib-pc').hidden = true;
  const about = document.getElementById('lib-about');
  about.replaceChildren(
    el('p', {}, 'This is a small example. The street pictures are by contributors to ', link('https://panoramax.fr', 'Panoramax'),
      ', whose names and licences stand on each picture; here they are made smaller. The little map is made from ',
      link('https://www.openstreetmap.org/copyright', 'OpenStreetMap'), ' data.'),
    el('p', {}, 'Run your own copy to make tours between any two places: vtour plans the route, finds stops that fit what you ask for, tells their stories and films the way from above. It needs a Google account, with billing switched on for Google Maps, and a computer with a good graphics card. ',
      'For its AI it takes what you already use: onebrowser, OpenRouter or free AI. ',
      link(REPO, 'The code is here.')));
  about.hidden = false;
  if (!WIKIWARE_SERVER) return;
  startSite({
    name: 'vtour',
    server: WIKIWARE_SERVER,
    gateway: BLOOMWINNOW, // the subscriptions a visitor already has
    tab: BLOOMWINNOW.tab, // free AI answers in the visitor's own browser when the server can't
    story: '/story.json',
    room: 'site', // the tour fills the window: style.css leaves the box its room
    protect: ['#credit', '#lib-about'], // whose pictures these are
    suggestions: ['Where does this tour go?', 'Make the map bigger', 'How does vtour pick its stops?'],
  });
}

/** The open tour in words, out of sight: for screen readers, and for the prompt box, which reads the page's words. */
export function tourWords(man) {
  const { length } = man.stops || [];
  document.getElementById('tour-words')?.remove();
  document.body.append(el('section', { id: 'tour-words' },
    el('h2', {}, `The tour now in the player: ${man.title}`),
    el('p', {}, `${Math.round(man.lengthM)} metres, ${length} stops, in this order:`),
    el('ol', {}, ...man.stops.map((st) => el('li', {}, `${st.title}. ${st.text}${st.source ? ` (after ${st.source})` : ''}`)))));
}
