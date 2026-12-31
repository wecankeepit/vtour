# vtour

Name two places and what you'd like the stops to be about, and get a guided virtual tour between them that you can walk or ride through in the browser.

Try it: [vtour-wecankeepit.web.app](https://vtour-wecankeepit.web.app), a small example made from openly licensed pictures.

**To make tours between any two places you need a Google account**, with billing switched on in Google Cloud for Google Maps; a short tour stays within the
free monthly amounts. You also need a computer with a good graphics card. For its AI, vtour takes what you already use: your subscriptions through onebrowser,
OpenRouter, or free AI. A tour from open pictures needs none of this.

1. **Plan.** The route comes from GraphHopper or OSRM. Candidate stops come from Wikipedia, Wikidata and OpenStreetMap. A model reads your
   wish as plain criteria, grades the candidates against it, and offers a few ways to go: the most interesting, the most direct, one in between.
2. **Approve.** Before anything is made you see the stops, why each was picked, and what every step costs. You can take stops out or add your own.
3. **Tour.** Panoramas along the way, a short story told at each stop, a map that follows you, and, if you want one, a film of the same way from
   above that stays in step with where you are. Hold a key to walk, or ride at anything from walking pace up; look around at any time.

## What is in this copy

This is a copy of the working code without its keys, accounts and addresses. It is what one person built for their own use on a Windows PC, where
whole tours are made with it; Linux and macOS are new. Expect to adapt it. It leaves out the tours themselves and some experiments. Its web lookups run through your own [onebrowser](https://github.com/wecankeepit/onebrowser). Comments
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
tools/      check_computer.py tries your computer, run_tours.py runs the engine, open_tour.py makes a tour from open pictures only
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

This makes the full tour: panoramas of the whole way, stories read aloud, and the film from above. It takes accounts of your own and a computer with a
graphics card. No Cesium account and no flight simulator is needed: the film is drawn on your computer straight from Google's 3D map.

### The computer

| | Windows | Linux | macOS |
|---|---|---|---|
| Tried so far | whole tours | each part, with made-up pictures | each part, with made-up pictures (Apple M4) |
| Browser for the captures | Edge | Chrome or Chromium | Chrome, Edge or Chromium |
| Voice | Windows' own | [Piper](https://github.com/OHF-Voice/piper1-gpl), else `espeak-ng` | Piper, else the Mac's own |

All need Python 3.12 or 3.13, Node.js 22, `gcloud`, and ffmpeg with ffprobe. The film needs a graphics card and about 5 GB of free memory, and is slow: on a GeForce GTX 1080 Ti an hour
of film took about four and a half hours to draw. Then try the computer. This uses no key and costs nothing:

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt      # Windows: .venv\Scripts\activate
cd player && npm install && cd ..
python -m tools.check_computer
```

It reads a sentence aloud, captures a made-up panorama, films a made-up town, and says what is missing. For a natural voice on Linux or macOS:
`pip install piper-tts && mkdir -p data/voices && python -m piper_tts.download_voices en_US-lessac-medium --data-dir data/voices`.

### The accounts and what they cost

**A Google account is required.** The street pictures, the 3D map and the place your tours are kept all come from a Google Cloud project of yours
**with billing switched on**: Google Maps Platform and Firebase Storage ask for a card even when nothing is
charged. Beyond the free amounts Google charges that card. The engine counts what it uses and stops below the free amounts for the pictures, but
it can only count its own use, so also set a [budget alert](https://cloud.google.com/billing/docs/how-to/budgets).

| Key in `.env` | Switch on in Google Cloud | Used for | Free each month, then |
|---|---|---|---|
| `GOOGLE_MAPS_API_KEY` | Maps JavaScript API, Map Tiles API | the film's 3D map | 1,000 sessions of up to 3 hours, then $6 per 1,000. A two-hour film took about 8 |
| | | Street View through the browser | 5,000 panoramas, then $14 per 1,000 |
| `GOOGLE_MAPS_SERVER_API_KEY` | Map Tiles API, Street View Static API | Street View without the browser | 100,000 tiles, up to 32 for a panorama, then $2 per 1,000; 10,000 still pictures, 6 for a panorama, then $7 per 1,000 |
| `YOUTUBE_API_KEY` | YouTube Data API | titles, descriptions and lengths, only if you want videos at the stops | free within a daily limit, no billing needed |

Prices are from [Google's list](https://developers.google.com/maps/billing-and-pricing/pricing) of 16 December 2026; look there before you start. The free amounts are for a whole billing account.
A tour takes a panorama about every 10 metres, 20 on a long one: 55 km took about 2,500. Restrict the browser key to `http://localhost:4174/*` and to its two
APIs, and the server key to its own.

### The AI

vtour asks a model to read your wish, grade the places, write a line about each, translate names and choose the videos. These are about 10 to 25 questions a tour.
Take one of these; a Google AI key is not needed.

| In `.env` | Who answers | Cost |
|---|---|---|
| `BLOOMWINNOW_KEY` | the subscriptions you already have (ChatGPT, Gemini, Claude and others), through your own [onebrowser](https://github.com/wecankeepit/onebrowser). Without any, free AI | nothing per question |
| `BLOOMWINNOW_KEY`, and `JE_AI=free` before the runner starts | free AI | nothing; about 40 questions a day |
| `OPENROUTER_API_KEY` | OpenRouter; `JE_OPENROUTER_MODEL` picks the model, `openrouter/free` costs nothing | the engine stops at $0.25 a request and $2 a day |

Make the first key at [bloomwinnow.web.app](https://bloomwinnow.web.app), signed in with your Google account, and raise its daily limit there to about 200. With no key at all vtour still works: a small
program on your computer orders the places, more plainly and without reasons. The stories are read aloud by a voice on your own computer, which is free.
In Europe, set `JE_REGION=eea`: some free models don't serve it.

With `BLOOMWINNOW_KEY`, a free Google model also watches the best few videos of a tour by their YouTube link, and takes away one that is an advertisement, shows another town or was made by AI.
Only public videos are sent; Google may use what is sent this way to improve its products. `JE_VIDEO_WATCH=0` stops it, and in Europe it is off.

`python -m tools.check_ai` asks the AI you chose about eight small real questions, one or two of each kind, and shows the answers and how long each took.

### Setting it up

1. Copy `.env.example` to `.env` and fill in the keys. Work that costs money beyond the limits here is off until you turn it on, and asks before it spends.
2. Routes: put GraphHopper 11's jar and an OpenStreetMap extract from [Geofabrik](https://download.geofabrik.de) in `router/`, then run `router/run.ps1`, or in `router/`
   `java -Xmx6g -jar graphhopper-web-11.1.jar server config.yml`. Without it the engine asks the public OSRM server.
3. Make a Firebase project with Google sign-in, Firestore and Storage. Put its settings in `webapp/src/config.js`, replace `your-project-id` and `your-maps-project-id`, and put
   your address for `you@example.com` in the two rules files and in `config.js`: only that account can open the app.
4. `cd webapp && npm install && npm run build && firebase deploy`, then let the app read the pictures:
   `gcloud storage buckets update gs://your-bucket --cors-file=storage-cors.json`.
5. Sign in with `gcloud auth login`, then start the runner and leave it running: `python -m tools.run_tours`. Ask for a tour in the app, and it starts. The
   runner draws the film from Google's 3D map by itself. `JE_PARALLEL=1` in the terminal before it starts switches Parallel on, and three more switch onebrowser on, below.

Nobody has yet followed these steps from an empty computer to a finished tour. If something is missing, say so in the box on the
[example's page](https://vtour-wecankeepit.web.app).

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

4. In the terminal, before starting the runner (on Linux and macOS: `export JE_WEBLOOKUP=1`, and so on):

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
