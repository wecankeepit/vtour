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
adapt it. It leaves out the tours themselves and some experiments. Its web lookups run through your own [onebrowser](https://github.com/wecankeepit/onebrowser). Comments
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
5. Switch on what you want in the terminal, then start the runner there, signed in with `gcloud`: `python -m engine.tourd`. Ask for a tour in the app,
   and it starts. The switches, in PowerShell: `$env:JE_PARALLEL = '1'` for Parallel, and the three for onebrowser below.

## Looking things up through your own onebrowser

Open map data can't say which diner is loved or which odd little place is worth a stop. For that the engine can ask
[onebrowser](https://github.com/wecankeepit/onebrowser), which opens a few pages in a Chrome of its own on your Mac or Linux computer: Google results that name
a place, Atlas Obscura's lists for the towns along the way, and Google's video results for each stop. All of it is off until you switch it on.

**What the sites say.** [Google's terms](https://policies.google.com/terms) don't allow automated access that goes against the instructions its pages give
to machines, and [those](https://www.google.com/robots.txt) close its search pages to programs. [Atlas Obscura's terms](https://www.atlasobscura.com/terms)
allow personal, noncommercial use and no copying; the engine keeps a place's name, position and the list's address, never its text in a tour. Whether you
switch these on is between you and them. Parallel is a paid service made to be asked by programs, and can do part of the same work.

1. In your Firebase project, make a second Firestore database called `onebrowser`, closed to browsers (rules that allow nothing). Optionally add a TTL
   policy on the field `expireAt` of the collection group `requests`, so that old requests are deleted.
2. Make a service account that may read and write that database only (role Cloud Datastore User, with a condition on the database), and save its key on the
   computer that runs onebrowser as `~/.config/onebrowser/vtour-queue.json`, readable by you alone (`chmod 600`).
3. In onebrowser's settings, `~/.config/onebrowser/profiles.yaml`, let its signed-out Chrome be used, and add the queue. Then restart onebrowser.

   ```yaml
   profiles:
     - { id: anon, class: anon, cdp_port: 7710, reachable_by_consumers: true }
   consumers:
     vtour:
       enabled: true
       project_id: your-project-id
       database: onebrowser
       credentials: "file:/full/path/to/.config/onebrowser/vtour-queue.json"
       routes: [health, search, fetch, resolve, videos]
       profiles: [anon]
   ```

4. On the PC, before starting the runner:

   ```powershell
   $env:JE_ONEBROWSER_PROJECT = 'your-project-id'
   $env:JE_ONEBROWSER_DB = 'onebrowser'
   $env:JE_WEBLOOKUP = '1'      # Google results and Atlas Obscura, for choosing stops
   $env:JE_ONEBROWSER = '1'     # Google's video results, for the videos at a stop
   ```

The engine waits between requests, stops for the rest of a tour when a site asks whether it is a person, and refuses to send anything that looks like an email
address or a phone number. With `JE_PARALLEL` on as well, videos fall back to Parallel when onebrowser doesn't answer.

Tests: `python -m unittest tests.test_seedroute` (one file at a time) and, in `webapp/`, `npm test`.

## License

CC0 1.0 Universal: see [LICENSE.md](LICENSE.md). Pictures and map data that you load keep the licences of their makers.
