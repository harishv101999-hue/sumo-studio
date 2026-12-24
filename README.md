# SUMO Studio

One browser app for count-based SUMO studies of corridors and junction groups, made for Indian
mixed traffic. Everything runs in the app (SUMO is installed from pip), so nothing is installed
on the office PC.

Steps in the app: **1 Project → 2 Network → 3 Demand → 4 Scenarios → 5 Run → 6 Results**.

| Step | What you do | What the app does |
|---|---|---|
| 1 Project | Name, simulation window, analysis hour, seeds, vehicle and driver table | Saves settings; Indian mixed-traffic defaults for 9 classes (sizes, PCU per IRC:106, headway, lane discipline, red-light and give-way behaviour) |
| 2 Network | Draw the area on the map, or upload a QGIS layer (.gpkg, .geojson, zipped .shp), an .osm file or a .net.xml | Builds the SUMO network (netconvert, left-hand traffic); **network editor** in the style of SUMO Net Studio / netedit (toolbar of tools, inspector panel, live drawing while you drag a junction or bend a link, rebuilt with netconvert a moment later; break links near a junction, break a junction into link ends, merge a picked group of junctions or all split junctions at once; satellite photos underneath; Undo after a rebuild); edit lanes, speeds, closures, new links, junction control; the earlier netedit-style map with every lane at its real width (lane lines, arrows, junction shapes, turning paths) over the satellite picture; click a road or junction, then drag junctions, bend points and junction outlines on the same map, click to add a bend, Undo; lane width and custom junction shapes; clean up a messy junction (merge its small nodes and stub roads, with a before/after preview); arm table per junction (lanes in/out, allowed turns, lane-by-lane connections); split a road; signal timings or police (manual) control; download/upload .net.xml for netedit |
| 3 Demand | Upload the 15-min classified count Excels, place each junction, map each movement to its arms | Reads TMC and tube counts; SUMO routeSampler picks routes between the network boundaries so all junction counts are matched together (count-based OD); shows GEH and R²; fixed routes (shuttles, buses with stops) |
| 4 Scenarios | Add scenarios | Demand growth %, new development trips, road widening, new link or closure (also one-way), signal timing, special events (extra trips + closures + shuttles); parts combine |
| 5 Run | Pick scenarios | Runs each scenario with several seeds in the background (2 at a time) |
| 6 Results | Pick a scenario | Network totals (VKT, VHT, speed, delay, unfinished trips, teleports), junction and approach delay, queue, LOS, V/C, link volumes, speed, V/C, GEH after simulation, fixed-route travel times, police stage greens; differences against base; maps; one Excel workbook; frame-by-frame recording (zip of PNG frames + MP4) |

## Put it on Streamlit Community Cloud (free)

1. **GitHub**: sign in at github.com (or create a free account). Create a new repository, for example
   `sumo-studio`, and choose **Private**.
2. **Upload the code**: in the new repository click **Add file → Upload files**, drag in everything from this
   folder (keep the `sumoapp` and `.streamlit` folders as folders), and click **Commit changes**.
   The files needed are `streamlit_app.py`, `requirements.txt`, `packages.txt`, `.streamlit/config.toml` and the
   `sumoapp` folder.
   (`.streamlit` starts with a dot, so some file browsers hide it; it only sets the upload limit to 200 MB and is optional.)
3. **Streamlit**: open https://share.streamlit.io, sign in with GitHub and allow it to see your repositories.
4. Click **Create app → Deploy a public app from GitHub** (the wording may differ), choose the repository,
   branch `main`, main file `streamlit_app.py`.
5. Open **Advanced settings** and choose **Python 3.12**. Click **Deploy**. The first start takes about
   5-10 minutes because SUMO and the GIS libraries are installed.
6. An app from a private repository is visible only to you and the people you invite (Share button, top right).

To update the app later, upload changed files to the repository; Streamlit restarts the app by itself.

## Run it on your own PC instead (optional)

With Python 3.10-3.13 installed:

```
pip install -r requirements.txt
streamlit run streamlit_app.py
```

The browser opens at http://localhost:8501. Runs are then limited only by your PC.

## Things to know

* **Save your work**: the free cloud disk is wiped when the app sleeps (after 12 hours without visitors)
  or restarts. Use **Download project zip** in the side bar, and open it again in step 1.
  Results tables are in the zip; tick "Include run outputs" only if you also want the raw SUMO files.
* **Size**: the free tier has about 2 cores and 2.7 GB of memory. Corridors and sub-areas (a few km, up to
  roughly 10-20 junctions, 5,000-15,000 veh/h) work. A whole-city network does not. A congested two-hour run of a
  corridor takes roughly 10-30 minutes; two seeds run at the same time.
* **Leaving the page**: runs carry on in the background while the app is awake; the Run page shows progress.
* **Client data**: counts and networks you upload are processed on Streamlit's servers while the app runs.

## Method notes

* Count-based OD: candidate routes are the shortest and randomised routes between all boundary edges, plus routes
  forced through every counted movement (so U-turns and rare turns can be matched). routeSampler (`--optimize full`,
  linear programming) chooses routes per vehicle class and 15-min interval so that all turning and link counts are
  matched together. A warm-up interval before the start is filled with the first 15-min counts.
* The demand fit (step 3) is by departure time; the real check is the GEH after simulation (step 6).
* LOS by delay: HCM thresholds (signalised 10/20/35/55/80 s, unsignalised 10/15/25/35/50 s).
* Approach V/C: PCU/h ÷ (525 × approach width × g/C), IRC:SP:41 saturation flow, g/C from the signal program.
* Link V/C: PCU/h ÷ (lanes × capacity per lane by road type, editable).
* Queue: stopped vehicles from the stop line, continued upstream while the downstream edge is at least 90 % full,
  sampled every 10 s.
* Driver defaults are starting values for calibration, not measurements.
* Routes in scenarios come from the calibrated base. Vehicles whose route uses a closed road are re-routed; trips
  that start or end on a closed road are dropped (the Run log gives the count). For new links or widening, set a
  re-routing share in the scenario so drivers can find the new road.

## Police control (traffic officer)

In step 2 → Signals (or a scenario's signal section) choose *Police control* for a signal and start from a sample:
arms one by one (rotation), main road together then side arms, longest queue next, or main road priority. The officer
serves stages in turn, holds green until the served arm's queue has cleared (or the maximum green), never shorter
than the minimum green, with amber and all-red between stages, free left turns, and no arm waiting longer than the
longest wait. Edit the stages (arms by edge id) and times to what you see at the junction. The run uses TraCI for
these junctions; Results → Police control shows the green each stage got.

## Recordings

Every run saves the simulation state every 15 minutes (seed 1). Results → Recording re-simulates a window you pick
(start, length, frame step, area, background, colour by class or speed) and gives a zip of PNG frames and an MP4.
Signal lights are drawn at the stop lines. sumo-gui cannot run on the cloud, so frames are drawn by the app.

## Folder layout

```
streamlit_app.py     the app (screens)
sumoapp/
  env.py             finds SUMO (pip package eclipse-sumo)
  vtypes.py          vehicle classes and driver behaviour, PCU
  data/              Indian urban speed defaults for OSM roads
  tmc.py             reads count Excels (survey layout, template, or any table with column mapping)
  network.py         OSM / QGIS / net.xml import, edits (incl. move/reshape/join/split), signal programs
  mapedit.py         click-to-select and drag-to-edit on the map (turns dragged shapes into edits)
  laneview.py        netedit-style lane, junction and turning-path drawing from the .net.xml
  netstudio.py       the network editor component (netstudio_web/index.html, a canvas editor that sends its edits back
                     as netconvert patch files plus break / merge actions)
  police.py          police (manual) signal control through TraCI, samples, stage log
  recording.py       frame-by-frame drawing of a re-simulated window, zip and MP4
  mapping.py         junction arms and movement mapping
  demand.py          candidate routes, routeSampler, fit (GEH, R²)
  scenarios.py       scenario parts and scenario inputs
  run.py             SUMO configuration and runs
  jobs.py            background runner (build, run seeds, analyse)
  results.py         result tables, comparison with base, Excel
requirements.txt     Python packages (Streamlit Cloud installs them)
packages.txt         Linux libraries the SUMO programs need
```
