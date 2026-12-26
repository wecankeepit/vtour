# vtour

Name two places and what you'd like the stops to be about, and get a guided virtual tour between them that you can walk or ride through in the browser.

Try it: [vtour-wecankeepit.web.app](https://vtour-wecankeepit.web.app), a small example made from openly licensed pictures.

1. **Plan.** The route comes from GraphHopper or OSRM. Candidate stops come from Wikipedia, Wikidata and OpenStreetMap. A model reads your
   wish as plain criteria, grades the candidates against it, and offers a few ways to go: the most interesting, the most direct, one in between.
2. **Approve.** Before anything is made you see the stops, why each was picked, and what every step costs. You can take stops out or add your own.
3. **Tour.** Panoramas along the way, a short story told at each stop, a map that follows you, and, if you want one, a film of the same way from
   above that stays in step with where you are. Hold a key to walk, or ride at anything from walking pace up; look around at any time.

## What is in this copy

This is a copy of the working code without its keys, accounts and addresses. It is what one person built for their own use on a Windows PC, so expect to
adapt it. It leaves out the tours themselves, some experiments, and a private search service (Parallel, an ordinary paid one, takes its place). Comments
that name a file in `docs/` or `qa/` point to notes that aren't here either.

```
engine/     Python: planning, finding and grading stops, panoramas, narration, the film from above, packing a tour
  tourd.py          the runner: takes requests from the web app and works through them
  seedarea.py       reading the wish, gathering and scoring candidates
  seedroute.py      choosing the stops and their order
  stopreach.py      getting from the road to a place that is off it
  cesium_render.py  the film from above, frame by frame, from 3D map tiles
  webexport.py      writes a finished tour (format vtour-package/1)
router/     GraphHopper's settings, with scenic and easy ways of weighing streets
player/     the 3D bird's-eye player that the film is taken from (CesiumJS)
webapp/     the app: library, new tour, player. src/demo.js is what differs in the public example
tools/      open_tour.py makes a tour from open pictures only
tests/      Python tests; the app's are in webapp/test
```

## Whose pictures

**The code can take panoramas from Google Street View and record films from Google's 3D map tiles. Google's terms don't allow keeping or sharing such
pictures.** None are included here, and what you may do with them is between you and Google.

For a tour that you can share, use pictures whose makers allow it. `tools/open_tour.py` makes one from [Panoramax](https://panoramax.fr), refuses any
picture without an open licence and a named maker, and the app shows both on every picture. The engine can also use Mapillary (CC BY-SA).

## Make a tour from open pictures

This needs no account and no key. You need Python 3.13 and Node.js 22.

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
```

Look for a walk of 360 degree photos on [Panoramax's map](https://api.panoramax.xyz), then write a plan file as the head of `tools/open_tour.py`
describes it: which pictures, and the stops with their words. `tools/open-tours/seine.json` is the public example's. The little map asks an
[Overpass](https://wiki.openstreetmap.org/wiki/Overpass_API) server for the streets:

```bash
OVERPASS_URL=https://overpass-api.de/api/interpreter python -m tools.open_tour make my-tour.json
cd webapp && npm install
VITE_DEFAULT_TOUR=my-tour npm run build:demo                 # dist-demo/, a website of plain files
```

`dist-demo/` works on any web host. The prompt box at the foot of the public example, through which a visitor asks about the page or changes how it looks,
needs one server function: `webapp/functions/`, deployed with `webapp/firebase.demo.json`. Without `VITE_WIKIWARE_SERVER` there is no box.

## The whole engine

It is written for Windows with an NVIDIA graphics card; the planning part and the tests also run on Linux.

1. Copy `.env.example` to `.env` and fill in what you want to use. Everything that costs money is off until you turn it on, and asks before it spends.
2. Put GraphHopper 11's jar and an OpenStreetMap extract from [Geofabrik](https://download.geofabrik.de) in `router/`, then run `router/run.ps1`.
3. Make a Firebase project with Google sign-in, Firestore and Storage. Put its settings in `webapp/src/config.js`, replace `your-project-id`, and put
   your address for `you@example.com` in the two rules files and in `config.js`: only that account can open the app.
4. `cd webapp && npm install && npm run build && firebase deploy`.
5. `python -m engine.tourd` on the PC, signed in with `gcloud`. Ask for a tour in the app, and it starts.

Tests: `python -m unittest tests.test_seedroute` (one file at a time) and, in `webapp/`, `npm test`.

## License

CC0 1.0 Universal: see [LICENSE.md](LICENSE.md). Pictures and map data that you load keep the licences of their makers.
