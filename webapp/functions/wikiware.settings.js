/** What the shared prompt box (wikiware/) needs to know about this site: the public example of vtour. */
const ADDRESS = "https://your-example.web.app";   // where you put the example

module.exports = {
    site: { address: ADDRESS, label: "vtour", origins: [ADDRESS], back: "/" },

    // Mixed into hashes and seals. Changing one signs visitors out or starts their day's count again. `work` is the name in src/demo.js.
    marks: { ip: "vtour-ip", work: "vtour", seal: "vtour-seal" },
    secrets: ["OPENROUTER_SEAL"],

    // Free turns a day, for one visitor and for everybody.
    limits: { address: 40, all: 200 },

    // No free models here: a visitor signs in to an AI account of their own (OpenRouter). wikiware/settings.js says what a gateway to free ones would be.
    gateway: null,
    copilot: { clientId: "" },
    web: { agent: "vtour/1.0 (https://github.com/wecankeepit/vtour)" },

    box: {
        // The sealing words stand in functions/.env.
        secrets: [],
        database: "vtour-example",   // a database of its own; leave it out for the project's first one
        source: { repo: "wecankeepit/vtour", files: /^(README\.md|webapp\/(src|functions)\/.*\.(js|css)|webapp\/index\.html|engine\/.*\.py|tools\/.*\.py|router\/[^/]*)$/ },
        about: `vtour makes a guided virtual tour between any two places. You give it a start, an end and what the stops should be about; it plans the \
route, finds and ranks stops that fit, writes a short story for each, puts street-level panoramas along the way and can film the route from above. This site is \
its public example: ready-made tours to walk or ride through, from openly licensed Panoramax pictures. It has no narration and no film from above, \
and a visitor can't make a tour here; for that, one runs a copy of the code, which is public at https://github.com/wecankeepit/vtour.

The page has two places, chosen at the top: Library (#library, a card per tour) and Player (#app), at the address #play. In the player the visitor walks with the up and down arrows or rides \
(M switches, + and - set the speed, space pauses), drags to look around, and sees the stop's name and story (#stoplabel), a small map of the route (#minimap, a canvas), \
whose picture it is (#credit) and a status line (#hud). The whole tour in words, all stops with their stories, stands out of sight in #tour-words for screen readers. ? opens the help and settings (#panel).`,
        look: "The accent color is --accent on :root; the street picture and the map are canvases, so CSS can't change what is drawn in them. The map (#minimap, square to 4:3, in the lower right corner) grows with width and height, both with !important.",
    },
};
