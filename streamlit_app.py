"""SUMO Studio: one browser app for count-based SUMO corridor studies.

Steps: 1 Project, 2 Network, 3 Demand, 4 Scenarios, 5 Run, 6 Results.
Run locally:  streamlit run streamlit_app.py
"""
import io
import json
import os
import time

import folium
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from folium.plugins import Draw
from streamlit_folium import st_folium



def _reload_changed_modules():
    """When the app's code is updated on the server, Streamlit runs the new streamlit_app.py but keeps the
    sumoapp modules it loaded before, so a new function there looks missing (AttributeError). Reload any
    sumoapp module whose file changed since it was loaded, helpers before the modules that use them."""
    import importlib
    import sys
    import sumoapp
    base = os.path.dirname(os.path.abspath(sumoapp.__file__))
    order = ["env", "vtypes", "tmc", "mapping", "network", "mapedit", "laneview", "police", "recording",
             "project", "demand", "scenarios", "run", "results", "jobs"]
    seen = getattr(sumoapp, "_file_mtimes", None)
    if seen is None:
        seen = sumoapp._file_mtimes = {}
    stale = False
    for name in order:
        f = os.path.join(base, name + ".py")
        mod = sys.modules.get("sumoapp." + name)
        if not os.path.exists(f):
            continue
        mt = os.path.getmtime(f)
        if mod is not None and (stale or seen.get(name) != mt):
            importlib.reload(mod)
            stale = True      # modules after a reloaded one may hold references to it: reload them too
        seen[name] = mt


_reload_changed_modules()
from sumoapp import (demand, env, jobs, mapping, network, project, results, run, scenarios, tmc, vtypes)

st.set_page_config(page_title="SUMO Studio", page_icon="🚦", layout="wide")

STEPS = ["1 Project", "2 Network", "3 Demand", "4 Scenarios", "5 Run", "6 Results"]
DEFAULT_CENTER = (12.97, 77.59)   # Bengaluru


# =============================================================================== helpers
def P():
    return st.session_state.get("project")


def hhmm(m):
    return tmc.fmt_min(m)


def parse_hhmm(s, default):
    v = tmc.parse_time(s)
    return default if v is None else v


def time_input(label, minutes, key):
    s = st.text_input(label, hhmm(minutes), key=key, help="HH:MM, 24-hour clock")
    return parse_hhmm(s, minutes)


def tiles(m):
    folium.TileLayer("OpenStreetMap", name="Map").add_to(m)
    folium.TileLayer(tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                     attr="Esri World Imagery", name="Satellite").add_to(m)


def net_map(net, values=None, color_by=None, height=520, key="map", highlight=None, points=None, zoom=None,
            draw=False, legend=None):
    """Folium map of the network. values: {edge: {prop: value}}; color_by: (prop, function value->colour)."""
    lat0, lon0, lat1, lon1 = network.bounds_latlon(net)
    m = folium.Map(location=[(lat0 + lat1) / 2, (lon0 + lon1) / 2], zoom_start=zoom or 15, tiles=None,
                   control_scale=True)
    tiles(m)
    gj = network.geojson(net, values)
    hl = set(highlight or [])

    def style(f):
        p = f["properties"]
        col = "#3b6fd8"
        w = 1 + p.get("lanes", 1)
        if color_by:
            col = color_by[1](p.get(color_by[0]))
        if p["edge"] in hl:
            col, w = "#ff00aa", w + 3
        return {"color": col, "weight": w, "opacity": 0.85}

    fields = ["edge", "name", "lanes", "speed_kmh"] + ([color_by[0]] if color_by and color_by[0] not in
                                                       ("edge", "name", "lanes", "speed_kmh") else [])
    folium.GeoJson(gj, name="Network", style_function=style,
                   tooltip=folium.GeoJsonTooltip(fields=fields), highlight_function=lambda f: {"weight": 8}).add_to(m)
    for pt in points or []:
        folium.CircleMarker(location=[pt["lat"], pt["lon"]], radius=pt.get("r", 8), color=pt.get("color", "red"),
                            fill=True, fill_opacity=0.6, tooltip=pt.get("label", "")).add_to(m)
    if draw:
        Draw(draw_options={"polyline": False, "circle": False, "circlemarker": False, "marker": False,
                           "polygon": True, "rectangle": True}, edit_options={"edit": False}).add_to(m)
    folium.LayerControl().add_to(m)
    m.fit_bounds([[lat0, lon0], [lat1, lon1]])
    if legend:
        st.caption(legend)
    return st_folium(m, height=height, width=None, use_container_width=True, key=key,
                     returned_objects=["last_clicked", "last_object_clicked_tooltip", "all_drawings"])


def ramp(v, lo, hi, reverse=False):
    """Green -> yellow -> red colour for v in [lo, hi]."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "#999999"
    x = (float(v) - lo) / (hi - lo) if hi > lo else 0
    x = min(1, max(0, x))
    if reverse:
        x = 1 - x
    r = int(255 * min(1, 2 * x))
    g = int(255 * min(1, 2 * (1 - x)))
    return "#%02x%02x00" % (r, g)


def download_df(df, name, label="Download CSV"):
    st.download_button(label, df.to_csv(index=False).encode(), file_name=name, mime="text/csv",
                       key="dl_" + name)


def need(cond, msg):
    if not cond:
        st.info(msg)
        st.stop()


# =============================================================================== sidebar
def sidebar():
    st.sidebar.title("🚦 SUMO Studio")
    p = P()
    if p:
        st.sidebar.markdown("**%s**" % p.cfg["name"])
        dm = p.cfg.get("demand") or {}
        flags = [("Network", p.has_net()), ("Counts", len(p.counts()) > 0), ("Demand", bool(dm.get("vehicles"))),
                 ("Scenarios", len(p.cfg.get("scenarios", [])) > 0),
                 ("Results", os.path.isdir(p.path("results")) and bool(os.listdir(p.path("results"))))]
        st.sidebar.caption(" · ".join(("✅ " if ok else "⬜ ") + n for n, ok in flags))
    step = st.sidebar.radio("Step", STEPS, key="step", label_visibility="collapsed")
    if p:
        st.sidebar.divider()
        inc = st.sidebar.checkbox("Include run outputs in the zip (large)", value=False)
        if st.sidebar.button("Prepare project zip"):
            st.session_state["zip_bytes"] = p.to_zip(include_runs=inc)
        if st.session_state.get("zip_bytes"):
            st.sidebar.download_button("💾 Download project zip", st.session_state["zip_bytes"],
                                       file_name=project.safe(p.cfg["name"]) + ".zip", mime="application/zip")
        st.sidebar.caption("The free cloud disk is wiped when the app sleeps. Download the zip to keep your work; "
                           "open it again in step 1.")
    st.sidebar.divider()
    st.sidebar.caption(env.version())
    return step


# =============================================================================== 1 Project
def page_project():
    st.header("1 · Project")
    p = P()
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("New project")
        nm = st.text_input("Project name", "Corridor study")
        if st.button("Create project", type="primary"):
            st.session_state["project"] = project.Project.create(nm)
            st.session_state.pop("zip_bytes", None)
            st.rerun()
    with c2:
        st.subheader("Open a saved project")
        up = st.file_uploader("Project zip", type=["zip"], key="open_zip")
        if up is not None and st.button("Open"):
            try:
                st.session_state["project"] = project.Project.from_zip(up.getvalue())
                st.session_state.pop("zip_bytes", None)
                st.success("Opened.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    if not p:
        st.info("Create a project or open a saved one to start.")
        with st.expander("How the app works"):
            st.markdown(HOW_TO)
        return
    st.divider()
    st.subheader("Settings: %s" % p.cfg["name"])
    cfg = p.cfg
    per, ro = cfg["period"], cfg["run"]
    a, b, c, d, e = st.columns(5)
    with a:
        per["begin_min"] = time_input("Simulation start", per["begin_min"], "pb")
    with b:
        per["end_min"] = time_input("Simulation end", per["end_min"], "pe")
    with c:
        per["a0_min"] = time_input("Analysis period start", per["a0_min"], "pa0")
    with d:
        per["a1_min"] = time_input("Analysis period end", per["a1_min"], "pa1")
    per["warmup_min"] = e.number_input("Warm-up before start (min)", 0, 60, int(per.get("warmup_min", 15)),
                                       help="Filled with the first 15-min counts so the network is loaded at the start.")
    st.caption("Simulation %s to %s (+%d min warm-up); results for %s to %s."
               % (hhmm(per["begin_min"]), hhmm(per["end_min"]), per["warmup_min"], hhmm(per["a0_min"]), hhmm(per["a1_min"])))
    x1, x2, x3, x4, x5 = st.columns(5)
    ro["seeds"] = x1.number_input("Seeds per scenario", 1, 10, int(ro["seeds"]))
    ro["workers"] = x2.number_input("Runs at the same time", 1, 4, int(ro.get("workers", 2)),
                                    help="Streamlit Community Cloud gives about 2 cores.")
    ro["step_length"] = x3.selectbox("Step length (s)", [0.25, 0.5, 1.0], index=[0.25, 0.5, 1.0].index(float(ro["step_length"])))
    ro["lateral_resolution"] = x4.selectbox("Sideways resolution (m)", [0.4, 0.6, 0.8, 1.0],
                                            index=[0.4, 0.6, 0.8, 1.0].index(float(ro["lateral_resolution"])),
                                            help="Sublane model for two-wheelers and autos. 0.4 is finer and slower.")
    ro["time_to_teleport"] = x5.number_input("Teleport after waiting (s)", 60, 3600, int(ro["time_to_teleport"]))
    y1, y2, y3 = st.columns(3)
    ro["rerouting"] = y1.slider("Share of drivers who re-route during the run", 0.0, 1.0, float(ro.get("rerouting", 0.0)), 0.05,
                                help="0 keeps the count-matched routes. Scenarios can set their own value.")
    ro["approach_m"] = y2.number_input("Approach length for delay (m)", 50, 1000, int(ro.get("approach_m", 250)))
    cfg["lefthand"] = y3.checkbox("Left-hand traffic (India)", value=cfg.get("lefthand", True))
    if st.button("Save settings", type="primary"):
        p.save()
        st.success("Saved.")

    st.subheader("Vehicles and driver behaviour")
    st.caption("Defaults are for Indian mixed traffic and are starting values to calibrate. Two-wheelers, autos and cycles "
               "use free sideways positions in the lane (sublane model). PCU is used for reporting only.")
    ct = p.class_table()
    colcfg = {k: st.column_config.Column(help=v) for k, v in vtypes.HELP.items()}
    colcfg["latAlignment"] = st.column_config.SelectboxColumn(options=["arbitrary", "center", "right", "left", "nice", "compact"],
                                                              help=vtypes.HELP["latAlignment"])
    colcfg["vClass"] = st.column_config.SelectboxColumn(options=["passenger", "motorcycle", "moped", "bus", "coach", "delivery",
                                                                 "truck", "trailer", "bicycle", "taxi", "evehicle"])
    ed = st.data_editor(ct, num_rows="dynamic", width="stretch", column_config=colcfg, key="classes_ed")
    z1, z2 = st.columns(2)
    if z1.button("Save vehicle table"):
        p.set_class_table(ed)
        st.success("Saved. Rebuild the demand if you changed classes or names.")
    if z2.button("Reset to Indian defaults"):
        p.set_class_table(vtypes.default_table())
        st.rerun()
    st.subheader("Link capacity per lane (PCU/h) by road type")
    caps = pd.DataFrame(list(cfg["caps"].items()), columns=["road type", "PCU/h per lane"])
    caps = st.data_editor(caps, num_rows="dynamic", key="caps_ed")
    if st.button("Save capacities"):
        cfg["caps"] = {r["road type"]: float(r["PCU/h per lane"]) for _, r in caps.iterrows()}
        p.save()
        st.success("Saved.")
    with st.expander("How the app works and limits"):
        st.markdown(HOW_TO)


HOW_TO = """
1. **Network**: draw the study area on the map (OpenStreetMap roads are downloaded), or upload a QGIS layer
   (GeoPackage, GeoJSON or zipped Shapefile), or a `.net.xml`. Edit lanes, speeds, closures, new links, junction
   control and signal timings in the app, or download the `.net.xml`, edit it in netedit and upload it again.
2. **Demand**: upload the 15-minute classified count Excels (TMC and tube counts). Place each junction on the map
   and tell the app which arm each movement goes from and to. SUMO's routeSampler then picks routes between the
   network boundaries so that all junction counts are matched together (count-based OD). The fit (GEH, R²) is shown.
   Fixed routes (shuttles, buses with stops) are added here or per scenario.
3. **Scenarios**: demand growth %, new development trips, road widening, new link or closure, signal timing,
   special event (extra trips, closures, shuttles). Parts combine freely.
4. **Run** each scenario with several seeds; **Results** gives network, junction, approach, link and movement tables
   with differences against the base, maps, and one Excel workbook.

**Limits on the free Streamlit Community Cloud**: about 2 cores and 2.7 GB of memory. Corridor or sub-area models
(a few km, up to roughly 10-20 junctions and 5,000-15,000 vehicles per hour) are fine; a whole-city network is not.
A congested two-hour run of a corridor takes roughly 10-30 minutes. The disk is temporary: download the project zip.
"""


# =============================================================================== 2 Network
def page_network():
    st.header("2 · Network")
    p = P()
    need(p, "Create or open a project first (step 1).")
    tabs = st.tabs(["Build", "View and edit", "Signals", "Import / export"])
    with tabs[0]:
        net_build(p)
    if not p.has_net():
        for t in tabs[1:]:
            with t:
                st.info("Build or upload a network first.")
        return
    with tabs[1]:
        net_edit(p)
    with tabs[2]:
        net_signals(p)
    with tabs[3]:
        net_io(p)


def _after_new_net(p, source):
    p.cfg["net_source"] = source
    p.cfg["base_edits"] = []
    p.cfg["base_tls"] = {}
    p.save()
    p.rebuild_base()
    p.invalidate_demand()


def net_build(p):
    src = st.radio("Source", ["Draw an area (OpenStreetMap)", "QGIS layer", "SUMO .net.xml"], horizontal=True)
    os.makedirs(p.path("net"), exist_ok=True)
    if src.startswith("Draw"):
        st.caption("Use the rectangle or polygon tool (left of the map) to draw the study area, then build.")
        area = p.cfg.get("area") or {}
        center = area.get("center") or DEFAULT_CENTER
        m = folium.Map(location=center, zoom_start=14 if area else 12, tiles=None)
        tiles(m)
        if area.get("polygon"):
            folium.Polygon(area["polygon"], color="red", fill=False).add_to(m)
        Draw(draw_options={"polyline": False, "circle": False, "circlemarker": False, "marker": False}).add_to(m)
        folium.LayerControl().add_to(m)
        out = st_folium(m, height=520, width=None, use_container_width=True, key="osm_map", returned_objects=["all_drawings"])
        draws = (out or {}).get("all_drawings") or []
        poly = None
        if draws:
            g = draws[-1]["geometry"]
            if g["type"] == "Polygon":
                poly = [(c[1], c[0]) for c in g["coordinates"][0]]
        elif area.get("polygon"):
            poly = [tuple(x) for x in area["polygon"]]
        lv = st.selectbox("Roads to include", list(network.ROAD_LEVELS), index=1)
        c1, c2 = st.columns(2)
        join = c1.slider("Join junction nodes closer than (m)", 5, 40, 15,
                         help="Joins the several OSM nodes of one junction into one SUMO junction.")
        guess = c2.checkbox("Guess traffic signals from OSM", value=True)
        if poly:
            lats, lons = [a for a, b in poly], [b for a, b in poly]
            bnd = (min(lats), min(lons), max(lats), max(lons))
            import math
            km2 = (bnd[2] - bnd[0]) * 110.5 * (bnd[3] - bnd[1]) * 111.3 * math.cos(math.radians(bnd[0]))
            st.write("Area about **%.1f km²**." % km2)
            if km2 > 25:
                st.warning("This is a large area for the free cloud (about 2.7 GB memory). Consider a smaller area or "
                           "main roads only.")
            if st.button("Download OSM and build network", type="primary"):
                with st.spinner("Downloading OpenStreetMap roads and building the network..."):
                    try:
                        osm = p.path("net", "area.osm.xml")
                        bar = st.progress(0.0, text="Downloading map data")
                        files, url = network.fetch_osm(bnd, osm, network.ROAD_LEVELS[lv], polygon=poly,
                                                       progress=lambda f: bar.progress(f, text="Downloading map data"))
                        w = network.build_from_osm(files, p.source_net, bounds=bnd, polygon=poly, lefthand=p.cfg["lefthand"],
                                                   join_dist=join, guess_signals=guess, log=p.path("net", "netconvert.log"))
                        p.cfg["area"] = {"polygon": poly, "bounds": bnd, "center": [(bnd[0] + bnd[2]) / 2, (bnd[1] + bnd[3]) / 2]}
                        _after_new_net(p, "osm")
                        st.success("Network built from %s. %s" % (url, network.stats(p.net())))
                        if w:
                            with st.expander("netconvert warnings (%d)" % len(w)):
                                st.code("\n".join(w))
                    except Exception as exc:
                        st.error(str(exc))
        with st.expander("Map servers busy? Upload an .osm file instead"):
            st.caption("Export the area from openstreetmap.org (Export button) or overpass-turbo.eu, then upload the "
                       ".osm file here. The roads setting above does not apply; all roads in the file are used.")
            osm_up = st.file_uploader("OpenStreetMap file", type=["osm", "xml"], key="osm_up")
            if osm_up is not None and st.button("Build network from this file"):
                with st.spinner("Building the network..."):
                    try:
                        osm = p.path("net", "upload.osm.xml")
                        with open(osm, "wb") as fh:
                            fh.write(osm_up.getvalue())
                        w = network.build_from_osm(osm, p.source_net, polygon=poly, lefthand=p.cfg["lefthand"],
                                                   join_dist=join, guess_signals=guess, log=p.path("net", "netconvert.log"))
                        b = network.bounds_latlon(network.read(p.source_net, programs=False))
                        p.cfg["area"] = {"polygon": poly, "bounds": b, "center": [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]}
                        _after_new_net(p, "osm")
                        st.success("Network built from the uploaded file. %s" % network.stats(p.net()))
                    except Exception as exc:
                        st.error(str(exc))
    elif src.startswith("QGIS"):
        st.caption("Upload a line layer: GeoPackage (.gpkg), GeoJSON, or a zipped Shapefile (.zip with .shp/.shx/.dbf/.prj). "
                   "Lines should meet at junctions; the app can also split them where they cross.")
        up = st.file_uploader("Network layer", type=["gpkg", "geojson", "json", "zip"], key="gis_up")
        if up is not None:
            try:
                gdf = network.read_gis(up.name, up.getvalue())
            except Exception as exc:
                st.error(str(exc))
                return
            st.write("%d line features. Columns: %s" % (len(gdf), ", ".join(c for c in gdf.columns if c != "geometry")))
            st.dataframe(gdf.drop(columns="geometry").head(10), width="stretch")
            cols = ["(none)"] + [c for c in gdf.columns if c != "geometry"]

            def guess_col(*names):
                for c in cols:
                    if c.lower() in names:
                        return cols.index(c)
                return 0
            f = {}
            g1, g2, g3, g4, g5, g6 = st.columns(6)
            f["name"] = g1.selectbox("Road name", cols, index=guess_col("name", "road_name", "roadname"))
            f["lanes"] = g2.selectbox("Lanes", cols, index=guess_col("lanes", "nlanes", "num_lanes", "lane"))
            f["speed_kmh"] = g3.selectbox("Speed (km/h)", cols, index=guess_col("speed", "maxspeed", "speed_kmh"))
            f["oneway"] = g4.selectbox("One-way", cols, index=guess_col("oneway", "one_way", "dir"))
            f["width"] = g5.selectbox("Carriageway width (m)", cols, index=guess_col("width", "cw_width"))
            f["id"] = g6.selectbox("Road id", cols, index=guess_col("id", "fid", "road_id"))
            f = {k: (None if v == "(none)" else v) for k, v in f.items()}
            d1, d2, d3 = st.columns(3)
            dl = d1.number_input("Default lanes", 1, 6, 2)
            ds = d2.number_input("Default speed (km/h)", 10, 120, 40)
            split = d3.checkbox("Split lines where they cross", value=True)
            st.caption("One-way column: yes/1/true = drawn direction only, -1 = against the drawn direction, anything else = two-way.")
            if st.button("Build network from layer", type="primary"):
                with st.spinner("Building..."):
                    try:
                        r = network.build_from_gis(gdf, f, p.source_net, {"lanes": dl, "speed_kmh": ds},
                                                   lefthand=p.cfg["lefthand"], split_at_crossings=split,
                                                   log=p.path("net", "netconvert.log"))
                        _after_new_net(p, "gis")
                        st.success("Built: %s. Junctions are priority junctions; set signals in View and edit." % network.stats(p.net()))
                    except Exception as exc:
                        st.error(str(exc))
    else:
        up = st.file_uploader("SUMO network (.net.xml)", type=["xml"], key="net_up")
        if up is not None and st.button("Use this network", type="primary"):
            with open(p.source_net, "wb") as fh:
                fh.write(up.getvalue())
            try:
                _after_new_net(p, "upload")
                st.success("Loaded: %s" % network.stats(p.net()))
            except Exception as exc:
                st.error(str(exc))
    if p.has_net():
        st.success("Current network: %s" % network.stats(p.net()))


EDIT_HOWTO = """
**How to edit the network** (it works like SUMO netedit, on one map)
- **Look:** every lane is drawn at its real width over the satellite picture, with white lane lines, white
  arrows for the direction, grey junction areas and yellow turning paths inside junctions. Zoom in with the
  mouse wheel. The layers button (top right) turns each of these on or off.
- **Select:** click a road or a junction. A road turns pink; a junction gets an orange outline.
- **Change numbers:** the boxes under the map (lanes, lane width, speed, closure, signal type). Press its Save.
- **Change shape, on the same map:**
  - **orange square** = a junction. Drag it to move the junction; its roads follow.
  - **white squares** = bends in the pink line. Drag to move, click to remove.
  - **click the pink line** where there is no square to add a bend.
  - **orange outline** around a selected junction = its shape. Drag its corners to reshape the junction, or click
    the outline to add a corner.
  - **Undo** (top left of the map) takes back the last change, as many times as you need.
- Press **Apply shape changes** under the map. The network is rebuilt and you see the result straight away.
- **Messy junction** (several small nodes and stub roads, often where divided roads cross): select it and use
  **Clean up this junction** under the map. The parts are outlined in red; press Preview to see it before and after,
  then Apply. It becomes one compact junction: every arm meets it square-on, a divided road becomes one two-way
  road just before it, short dead-end stubs go, and the turning paths are drawn fresh.
- **Arms, lanes and turns:** the table under a selected junction has one row per arm. Change lanes in or out and
  tick the turns allowed (left, through, right, U-turn), press Preview, then Apply.

Every change is listed at the bottom of the page, where you can undo it too.
"""


def net_edit(p):
    net = p.net()
    view = st.radio("Editor", ["Network editor", "Map editor (satellite map with bend squares)"], horizontal=True,
                    key="ne_view", help="Both edit the same network. The network editor works like SUMO netedit, with "
                    "changes drawn live; the map editor is the earlier one over the satellite map.")
    if view.startswith("Network"):
        studio_edit(p, net)
    else:
        map_edit(p, net)
    net_edit_common(p, net)


STUDIO_HOWTO = """
**How to use the network editor** (it works like SUMO netedit)
- **Make all your edits, then press Apply once.** Every change waits on the map (moved junctions, bent links,
  splits, deletions in red, breaks and merges drawn as a preview) and the button shows how many are waiting, for
  example *Apply 6 changes*. Undo (Ctrl+Z) takes back waiting changes one by one. Waiting changes are kept if the
  page reloads. Tick *Live rebuild* only if you want the network rebuilt after every single change.
- **Tools** are along the top: Select (V), Move junction (M), Reshape edge (S), Connect (C), Split link (B),
  Merge (J), Draw link (L) and Measure (D). Scroll to zoom, drag empty map to pan, F fits the whole network.
- **Move junction:** drag a junction (every junction has a square at its centre), or grab any point of a link and
  drag it to bend the link. The lanes and the junction move with the mouse.
- **Several at once:** Shift+click links and junctions, or hold Shift and drag a box on empty map. The panel then
  offers Delete (both directions), Split each in the middle, Break into link ends, and Merge.
- **Break a link near a junction:** select the junction and use *Break every link … m from here*, or select one
  link and break it a chosen distance from either end.
- **Break a junction into link ends:** select it and press *Break junction into link ends*. After Apply every road
  has its own end clear of the old junction, ringed in green, ready to drag.
- **Merge all…** (top bar) merges every group of nodes joined by short roads, across the whole network; the
  groups are ringed before you apply.
- **Links** (top bar) shows, fades or hides the links and junctions, so you can check the roads against the
  **Background map** (Satellite, Street map or Off).
- **Inspect** (right panel) shows lanes, turns and signals of what you select. Clean-up, and the table of arms,
  lanes and turns, for a selected junction are under the editor. After Apply, Undo takes the whole Apply back in
  one step. Every applied change is listed at the bottom of the page.
"""


def studio_edit(p, net):
    from sumoapp import netstudio
    ss = st.session_state
    with st.expander("How to use the network editor", expanded=not p.cfg.get("base_edits")):
        st.markdown(STUDIO_HOWTO)
    stt = ss.setdefault("ns_state", {"ack": 0, "error": None, "msg": None, "msg_token": 0})
    height = ss.get("ns_height", 760)
    sel = ss.get("edit_sel")
    if sel and not ((sel["kind"] == "road" and net.hasEdge(sel["id"])) or (sel["kind"] == "node" and net.hasNode(sel["id"]))):
        sel = None
    select = {"kind": sel["kind"], "id": sel["id"], "token": "%s:%s" % (sel["kind"], sel["id"])} if sel else None
    # the network goes to the page only when it changed or the page asks for it (it is several MB)
    token = netstudio.token(p.base_net)
    send_net = ss.get("ns_sent") != (p.dir, token) or ss.pop("ns_need_net", False)
    val = netstudio.editor(p.base_net, key="netstudio", height=height, ack_seq=stt["ack"], error=stt["error"],
                           message=stt["msg"], msg_token=stt["msg_token"], select=select,
                           n_edits=len(p.cfg.get("base_edits", [])), send_net=send_net)
    if send_net:
        ss["ns_sent"] = (p.dir, token)
    if isinstance(val, dict) and val.get("seq", 0) > ss.get("ns_done", 0):
        ss["ns_done"] = val["seq"]
        if val.get("need_net"):
            ss["ns_need_net"] = True
            st.rerun()
        s2 = val.get("sel")
        if s2 and s2.get("id"):
            if s2["kind"] == "node" and net.hasNode(s2["id"]):
                ss["edit_sel"] = {"kind": "node", "id": s2["id"], "click": list(mapedit_ll(net, s2["id"]))}
            elif s2["kind"] == "road" and net.hasEdge(s2["id"]):
                e = net.getEdge(s2["id"])
                shp = e.getShape()
                x, y = shp[len(shp) // 2]
                lon, lat = net.convertXY2LonLat(x, y)
                ss["edit_sel"] = {"kind": "road", "id": s2["id"], "click": [lat, lon]}
        elif "sel" in val:
            ss.pop("edit_sel", None)
        if val.get("actions"):
            msg, err = studio_apply(p, net, val["actions"])
            stt.update(ack=val["seq"], error=err, msg=msg or err, msg_token=val["seq"])
            st.rerun()
        sel = ss.get("edit_sel")
    if stt.get("error"):
        st.error(stt["error"])
    c1, c2 = st.columns([1, 3])
    c1.select_slider("Editor height", [560, 660, 760, 900, 1050], value=height, key="ns_height")
    if not sel:
        c2.caption("Select a junction or a link in the editor to see its settings here.")
        return
    net = p.net()
    if sel["kind"] == "road" and net.hasEdge(sel["id"]):
        road_panel(p, net, sel)
    elif sel["kind"] == "node" and net.hasNode(sel["id"]):
        junction_panel(p, net, sel)


def studio_apply(p, net, actions):
    """Store the editor's actions as base edits and rebuild. Returns (message, error)."""
    edits = p.cfg.setdefault("base_edits", [])
    before = [dict(e) for e in edits]
    msgs, merge_all = [], None
    for a in actions:
        k = a.get("kind")
        if k == "undo":
            if edits:
                msgs.append("Undid: " + describe_edit(edits.pop()))
        elif k == "patch":
            files = {f: t for f, t in (a.get("files") or {}).items() if f in ("nod", "edg", "con", "tll") and t}
            if files:
                edits.append({"kind": "patch", "files": files, "summary": str(a.get("summary") or "editor changes")[:200]})
        elif k == "batch":      # everything from one Apply: stored as one change, so one Undo takes it back
            files = {f: t for f, t in (a.get("files") or {}).items() if f in ("nod", "edg", "con", "tll") and t}
            acts = []
            for x in a.get("actions") or []:
                xk = x.get("kind")
                if xk == "break_junction" and net.hasNode(x.get("node", "")):
                    acts.append({"kind": xk, "node": x["node"]})
                elif xk in ("join_nodes", "clean_junction"):
                    ids = [n for n in x.get("nodes", []) if net.hasNode(n)]
                    if len(ids) >= 2:
                        acts.append({"kind": xk, "nodes": ids, "node": ids[0], "straighten": True, "drop_stubs": True}
                                    if xk == "clean_junction" else {"kind": xk, "nodes": ids})
                elif xk == "join_all":
                    acts.append({"kind": xk, "dist": max(3.0, min(60.0, float(x.get("dist", 15)))), "tidy": bool(x.get("tidy"))})
                    merge_all = (acts[-1]["dist"], len(net.getNodes()))
            if files or acts:
                edits.append({"kind": "batch", "files": files, "actions": acts,
                              "summary": str(a.get("summary") or "editor changes")[:300]})
        elif k == "break_junction" and net.hasNode(a.get("node", "")):
            edits.append({"kind": "break_junction", "node": a["node"]})
            msgs.append("Junction %s broken into link ends." % a["node"])
        elif k in ("join_nodes", "clean_junction"):
            ids = [n for n in a.get("nodes", []) if net.hasNode(n)]
            if len(ids) >= 2:
                if k == "join_nodes":
                    edits.append({"kind": "join_nodes", "nodes": ids})
                else:
                    edits.append({"kind": "clean_junction", "nodes": ids, "node": ids[0], "straighten": True,
                                  "drop_stubs": True})
                msgs.append("%d junctions merged into one." % len(ids))
        elif k == "join_all":
            d = max(3.0, min(60.0, float(a.get("dist", 15))))
            edits.append({"kind": "join_all", "dist": d, "tidy": bool(a.get("tidy"))})
            merge_all = (d, len([n for n in net.getNodes()]))
    if edits == before:
        return (" ".join(msgs) or "Nothing changed."), None
    try:
        p.save()
        w = p.rebuild_base()
        p.invalidate_demand()
    except Exception as exc:
        p.cfg["base_edits"] = before
        p.save()
        try:
            p.rebuild_base()
        except Exception:
            pass
        return None, "netconvert could not apply that change, so it was not kept. " + str(exc).splitlines()[0][:300]
    if merge_all:
        after = len(p.net().getNodes())
        merged = merge_all[1] - after
        if merged <= 0 and edits and edits[-1].get("kind") == "join_all":
            p.cfg["base_edits"] = edits[:-1]
            p.save()
            p.rebuild_base()
            msgs.append("No junction nodes closer than %.0f m were found, so nothing was merged." % merge_all[0])
        elif merged > 0:
            msgs.append("Merged split junctions: %d fewer junction nodes (%d before, %d now)." % (merged, merge_all[1], after))
    note = [x for x in (w or []) if x.startswith("Note:")]
    msgs.append("Network rebuilt. Rebuild the demand (step 3) before running.")
    return " ".join(msgs + note), None


def map_edit(p, net):
    from sumoapp import laneview, mapedit
    with st.expander("How to edit (read this first)", expanded=not p.cfg.get("base_edits")):
        st.markdown(EDIT_HOWTO)
    sel = st.session_state.get("edit_sel")
    if sel and not ((sel["kind"] == "road" and net.hasEdge(sel["id"])) or (sel["kind"] == "node" and net.hasNode(sel["id"]))):
        sel = None
    big = laneview.count_lanes(net) > laneview.WHOLE_NET_LIMIT
    c1, c2, c4, c3 = st.columns([2, 2, 2, 3])
    radius = c1.selectbox("Draw lanes in detail within", [150, 300, 600, 1200], index=1,
                          format_func=lambda r: "%d m of the selection" % r, key="ne_radius")
    show_conn = c2.checkbox("Show turning paths inside junctions", True, key="ne_conn")
    c4.select_slider("Bend squares", ["fewer", "normal", "more"], value="normal", key="ne_detail",
                     help="More squares follow every small curve of the road; fewer keeps only the big bends.")
    c3.caption("Click a road or a junction to select it. Lanes are drawn at their real width, with arrows "
               "for the direction. Zoom in with the mouse wheel to look closely.")
    focus = st.session_state.get("edit_focus")
    if sel:
        focus = sel["click"]
    cluster = None
    if sel and sel["kind"] == "node":
        cluster = network.junction_cluster(net, sel["id"], st.session_state.get("jc_radius", 30))
    netedit_map(p, net, sel, focus, radius, show_conn, big, cluster)
    if not sel:
        st.info("Nothing selected yet. Click a road or a junction on the map.")
    elif sel["kind"] == "road":
        road_panel(p, net, sel)
    else:
        junction_panel(p, net, sel)


def net_edit_common(p, net):
    if st.toggle("Show all roads as a table (lanes, speed, closures for many roads at once)", key="ne_table"):
        et = network.edge_table(net)
        et["closed"] = False
        q = st.text_input("Filter by name or edge id", "")
        show = et[et.edge.str.contains(q, case=False, regex=False) | et.name.str.contains(q, case=False, regex=False)] if q else et
        ed = st.data_editor(show, width="stretch", height=300, key="edge_ed",
                            disabled=["edge", "name", "from", "to", "type", "length_m", "lane_width_m", "priority"],
                            column_config={"closed": st.column_config.CheckboxColumn("close road")})
        if st.button("Apply table changes"):
            edits = p.cfg.setdefault("base_edits", [])
            orig = show.set_index("edge")
            n = 0
            for _, r in ed.iterrows():
                o = orig.loc[r["edge"]]
                if int(r["lanes"]) != int(o["lanes"]):
                    edits.append({"kind": "lanes", "edge": r["edge"], "value": int(r["lanes"])})
                    n += 1
                if abs(float(r["speed_kmh"]) - float(o["speed_kmh"])) > 0.05:
                    edits.append({"kind": "speed", "edge": r["edge"], "value": float(r["speed_kmh"])})
                    n += 1
                if bool(r["closed"]):
                    edits.append({"kind": "close", "edge": r["edge"]})
                    n += 1
            _save_base_edits(p, n)
    with st.expander("Add a new road (link) between two points"):
        add_link_form(p, net, "base")
    st.subheader("Your changes")
    be = p.cfg.get("base_edits", [])
    if be:
        st.dataframe(pd.DataFrame([{"#": i, "change": describe_edit(e)} for i, e in enumerate(be)]),
                     width="stretch", hide_index=True)
        c1, c2 = st.columns([3, 1])
        drop = c1.multiselect("Undo changes (pick their numbers)", list(range(len(be))))
        if c2.button("Undo selected") and drop:
            p.cfg["base_edits"] = [e for i, e in enumerate(be) if i not in drop]
            _save_base_edits(p, 0)
    else:
        st.caption("No changes yet.")


def describe_edit(e):
    k = e.get("kind")
    return {
        "lanes": lambda: "Road %s: %s lanes" % (e["edge"], e["value"]),
        "speed": lambda: "Road %s: speed %s km/h" % (e["edge"], e["value"]),
        "width": lambda: "Road %s: lane width %s m" % (e["edge"], e["value"]),
        "node_shape": lambda: ("Junction %s: shape drawn by hand" % e["node"]) if e.get("points") else
                              ("Junction %s: automatic shape" % e["node"]),
        "close": lambda: "Road %s closed%s" % (e["edge"], " (both directions)" if e.get("both") else ""),
        "add_link": lambda: "New road %s (%s lanes, %s km/h)" % (e["id"], e.get("lanes"), e.get("speed")),
        "node_type": lambda: "Junction %s: %s" % (e["node"], e["value"].replace("_", " ")),
        "move_node": lambda: "Junction %s moved" % e["node"],
        "edge_shape": lambda: "Road %s reshaped (%d bend points)" % (e["edge"], len(e.get("points", []))),
        "join_nodes": lambda: "Junctions %s joined into one" % " + ".join(e.get("nodes", [])),
        "clean_junction": lambda: ("Junction %s cleaned up (%d nodes merged)" % (e.get("node"), len(e.get("nodes", [])))
                                   if len(e.get("nodes", [])) > 1 else "Junction %s redrawn" % e.get("node")),
        "junction_turns": lambda: "Junction %s: arms, lanes and turns set" % e.get("node"),
        "split_edge": lambda: "Road %s split at new junction %s" % (e["edge"], e.get("node")),
        "patch": lambda: "Network editor: %s" % e.get("summary", "changes"),
        "batch": lambda: "Network editor: %s" % e.get("summary", "changes"),
        "break_junction": lambda: "Junction %s broken into link ends" % e.get("node"),
        "join_all": lambda: "Split junctions merged across the network (roads under %.0f m%s)" % (
            e.get("dist", 15), ", %d nodes fewer" % e["merged"] if e.get("merged") else ""),
    }.get(k, lambda: str(e))()


from branca.element import MacroElement as _MacroElement
from jinja2 import Template as _Template


class LinkedEdit(_MacroElement):
    """Edit mode for the netedit map, with Leaflet.draw's own toolbar hidden. Orange squares move junctions and
    pull the road ends (and the junction outline) along; white squares only at bends; click a pink line or the
    orange outline to add a point; click a white square to remove it; Undo steps back. Every change is sent to
    the app at once (no Save button)."""
    _template = _Template("""{% macro header(this, kwargs) %}
        <style>
          .leaflet-draw, .leaflet-draw-tooltip { display: none !important; }
          path.leaflet-interactive:focus { outline: none; }
          .leaflet-editing-icon { width: 12px !important; height: 12px !important; margin-left: -6px !important;
                                  margin-top: -6px !important; border: 2px solid #333 !important; border-radius: 2px; }
          .sumo-undo a { width: auto !important; padding: 0 10px; font: bold 13px sans-serif; background: #fff; }
          .sumo-undo a.off { color: #aaa; cursor: default; }
        </style>
    {% endmacro %}
    {% macro script(this, kwargs) %}
        (function() {
            var fg = {{ this.fg.get_name() }}, map = {{ this.map.get_name() }};
            var h = {{ this.draw.get_name() }}._toolbars.edit._modes.edit.handler;
            function isPoly(l) { return l instanceof L.Polygon; }
            function pts(l) { var a = l.getLatLngs(); return isPoly(l) ? a[0] : a; }
            function lines() { var a = []; fg.eachLayer(function(l) { if (l instanceof L.Polyline) { a.push(l); } }); return a; }
            function nodes() { var a = []; fg.eachLayer(function(m) { if (m instanceof L.Marker && m.feature && m.feature.properties.kind === 'node') { a.push(m); } }); return a; }
            function tidy() {
                lines().forEach(function(l) {
                    if (!l.editing || !l.editing._verticesHandlers) { return; }
                    l.editing._verticesHandlers.forEach(function(v) {
                        var mk = v._markers || [];
                        mk.forEach(function(m, i) {
                            if (!isPoly(l) && (i === 0 || i === mk.length - 1) && m._icon) { m._icon.style.display = 'none'; }
                            if (isPoly(l) && m._icon) { m._icon.style.borderColor = '#ff8c00'; }
                            [m._middleLeft, m._middleRight].forEach(function(x) { if (x && x._icon) { x._icon.style.display = 'none'; } });
                        });
                    });
                });
            }
            function refresh() { lines().forEach(function(l) { if (l.editing && l.editing.enabled()) { l.editing.updateMarkers(); } }); tidy(); }
            function state() {
                return { l: lines().map(function(l) { return pts(l).map(function(p) { return [p.lat, p.lng]; }); }),
                         n: nodes().map(function(m) { var p = m.getLatLng(); return [p.lat, p.lng]; }) };
            }
            var hist = [], undoBtn = null;
            function send() { map.fire('draw:edited', { layers: fg }); }
            function changed() { hist.push(state()); if (undoBtn) { undoBtn.className = hist.length > 1 ? '' : 'off'; } send(); }
            function undo() {
                if (hist.length < 2) { return; }
                hist.pop();
                var s = hist[hist.length - 1];
                lines().forEach(function(l, i) {
                    var a = pts(l);
                    a.splice.apply(a, [0, a.length].concat(s.l[i].map(function(p) { return L.latLng(p[0], p[1]); })));
                    l.redraw();
                });
                nodes().forEach(function(m, i) { m.setLatLng(s.n[i]); });
                refresh();
                undoBtn.className = hist.length > 1 ? '' : 'off';
                send();
            }
            // click on a line where there is no square: add a point there
            lines().forEach(function(l) {
                l.on('click', function(e) {
                    L.DomEvent.stop(e);
                    var a = pts(l), p = map.latLngToLayerPoint(e.latlng), best = 1e18, at = 1;
                    var n = isPoly(l) ? a.length : a.length - 1;
                    for (var i = 0; i < n; i++) {
                        var d = L.LineUtil.pointToSegmentDistance(p, map.latLngToLayerPoint(a[i]), map.latLngToLayerPoint(a[(i + 1) % a.length]));
                        if (d < best) { best = d; at = i + 1; }
                    }
                    a.splice(at, 0, L.latLng(e.latlng.lat, e.latlng.lng));
                    l.redraw(); refresh(); changed();
                });
            });
            nodes().forEach(function(m) {
                var nid = m.feature.properties.node, last = null;
                m.on('dragstart', function() { last = m.getLatLng(); });
                m.on('drag', function() {
                    var ll = m.getLatLng();
                    var dl = last ? ll.lat - last.lat : 0, dn = last ? ll.lng - last.lng : 0;
                    last = ll;
                    lines().forEach(function(l) {
                        var p = l.feature.properties, a = pts(l), ch = false;
                        if (p.kind === 'road') {
                            if (p.from === nid) { a[0].lat = ll.lat; a[0].lng = ll.lng; ch = true; }
                            if (p.to === nid) { a[a.length - 1].lat = ll.lat; a[a.length - 1].lng = ll.lng; ch = true; }
                        } else if (p.kind === 'jshape' && p.node === nid) {
                            a.forEach(function(q) { q.lat += dl; q.lng += dn; }); ch = true;
                        }
                        if (ch) { l.redraw(); }
                    });
                });
                m.on('dragend', function() { refresh(); changed(); });
            });
            map.on('draw:editvertex', function() { setTimeout(function() { tidy(); changed(); }, 0); });
            var Undo = L.Control.extend({
                options: { position: 'topleft' },
                onAdd: function() {
                    var d = L.DomUtil.create('div', 'leaflet-bar sumo-undo');
                    undoBtn = L.DomUtil.create('a', 'off', d);
                    undoBtn.href = '#'; undoBtn.innerHTML = '&#8630; Undo'; undoBtn.title = 'Undo the last change on this map';
                    L.DomEvent.on(undoBtn, 'click', function(e) { L.DomEvent.stop(e); undo(); });
                    L.DomEvent.disableClickPropagation(d);
                    return d;
                }
            });
            map.addControl(new Undo());
            setTimeout(function() { if (!h.enabled()) { h.enable(); } tidy(); hist = [state()]; }, 50);
        })();
    {% endmacro %}""")

    def __init__(self, draw, fmap, group):
        super().__init__()
        self.draw, self.map, self.fg = draw, fmap, group


@st.cache_data(show_spinner=False, max_entries=8)
def _lane_layers(net_path, mtime, centre, radius, internal):
    from sumoapp import laneview
    net = laneview.read_full(net_path)
    cxy = None if centre is None else net.convertLonLat2XY(centre[1], centre[0])
    return laneview.build(net, cxy, radius, internal)


def netedit_map(p, net, sel, focus, radius, show_conn, big, cluster=None):
    """One netedit-like map: lanes at real width over the satellite picture, junction shapes and turning
    paths; the selected road or junction can be dragged and bent on the same map."""
    import math
    from sumoapp import laneview, mapedit
    from branca.element import MacroElement
    from jinja2 import Template
    lat0, lon0, lat1, lon1 = network.bounds_latlon(net)
    # what to draw lane by lane: the whole network when small, otherwise the area around the selection
    detail_lv = st.session_state.get("ne_detail", "normal")
    if st.session_state.get("_ne_detail_prev") != detail_lv:      # other squares: old drag results no longer fit
        st.session_state.pop("edit_drawings", None)
        st.session_state["_ne_detail_prev"] = detail_lv
    lines, points = mapedit.editable_items(net, sel, detail_lv) if sel else ([], [])
    jshape = {"node": sel["id"], "coords": mapedit.junction_shape(net, sel["id"])} if sel and sel["kind"] == "node" else None
    # view: the selection, else the whole network
    if sel:
        pts = [c for l in lines for c in l["coords"]] + [q["latlon"] for q in points]
        if sel["kind"] == "node":
            pts = [q["latlon"] for q in points[:1]] + (jshape["coords"] if jshape else [])
        la = [a for a, b in pts]
        lo = [b for a, b in pts]
        lat_c, lon_c = (min(la) + max(la)) / 2, (min(lo) + max(lo)) / 2
        span = max((max(la) - min(la)) * 111000, (max(lo) - min(lo)) * 111000 * math.cos(math.radians(lat_c)), 25)
    else:
        lat_c, lon_c = (lat0 + lat1) / 2, (lon0 + lon1) / 2
        span = max((lat1 - lat0) * 111000, (lon1 - lon0) * 111000 * math.cos(math.radians(lat_c)), 100)
    zoom = int(max(13, min(20, math.log2(156543 * math.cos(math.radians(lat_c)) * 600 / span))))
    if big and not focus:
        detail = None
    else:
        centre, rad = None, None
        if big:   # around the selection (all of it), else around the last click
            centre = (round(lat_c, 6), round(lon_c, 6)) if sel else tuple(focus)
            rad = int(max(radius, span / 2 + 60)) if sel else radius
        detail = _lane_layers(p.base_net, os.path.getmtime(p.base_net), centre, rad, show_conn)
    m = folium.Map(location=[lat_c, lon_c], zoom_start=zoom, tiles=None, control_scale=True, max_zoom=21)
    folium.TileLayer("OpenStreetMap", name="Map", max_zoom=21, max_native_zoom=19).add_to(m)
    folium.TileLayer(tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                     attr="Esri World Imagery", name="Satellite", max_zoom=21, max_native_zoom=19).add_to(m)
    drawn = {f["properties"]["edge"] for f in detail["lanes"]["features"]} if detail else set()
    sel_edges = set()
    if sel and sel["kind"] == "road":
        sel_edges = {l["edge"] for l in lines} | {l["reverse"] for l in lines if l["reverse"]}
    # roads outside the detailed area: centrelines
    gj = network.geojson(net)
    gj = {"type": "FeatureCollection", "features": [f for f in gj["features"] if f["properties"]["edge"] not in drawn]}
    if gj["features"]:
        folium.GeoJson(gj, name="Roads (centre lines)",
                       style_function=lambda f: {"color": "#ff00aa" if f["properties"]["edge"] in sel_edges else "#3b6fd8",
                                                 "weight": 3, "opacity": 0.8},
                       tooltip=folium.GeoJsonTooltip(fields=["edge", "name", "lanes", "speed_kmh"])).add_to(m)
    if detail:
        sel_node = sel["id"] if sel and sel["kind"] == "node" else None
        cl_nodes, cl_edges = (set(cluster[0]), set(cluster[1])) if cluster else (set(), set())

        def jstyle(f):
            nd = f["properties"]["node"]
            if nd in cl_nodes and len(cl_nodes) > 1:
                return {"color": "#ff2a2a", "weight": 3, "dashArray": "6,4", "fillColor": "#7a5a5a", "fillOpacity": 0.95}
            return {"color": "#ff8c00" if nd == sel_node else "#202020", "weight": 3 if nd == sel_node else 1,
                    "fillColor": "#6e6e6e", "fillOpacity": 0.95}
        folium.GeoJson(detail["junctions"], name="Junction shapes", style_function=jstyle,
                       tooltip=folium.GeoJsonTooltip(fields=["node", "type"], aliases=["junction", "control"])).add_to(m)
        folium.GeoJson(detail["lanes"], name="Lanes",
                       style_function=lambda f: {"color": "#ff2a2a" if f["properties"]["edge"] in cl_edges else "#202020",
                                                 "weight": 2 if f["properties"]["edge"] in cl_edges else 0.6,
                                                 "fillColor": "#ff4fb8" if f["properties"]["edge"] in sel_edges else
                                                 ("#8a5050" if f["properties"]["edge"] in cl_edges else "#4a4a4a"),
                                                 "fillOpacity": 0.9},
                       tooltip=folium.GeoJsonTooltip(fields=["edge", "name", "lane", "width_m", "speed_kmh"],
                                                     aliases=["road", "name", "lane", "width (m)", "speed (km/h)"])).add_to(m)
        lane_marks = folium.FeatureGroup(name="Lane lines and arrows")
        folium.GeoJson(detail["dividers"], interactive=False,
                       style_function=lambda f: {"color": "#ffffff", "weight": 1.2, "dashArray": "5,7", "opacity": 0.9}).add_to(lane_marks)
        folium.GeoJson(detail["arrows"], interactive=False,
                       style_function=lambda f: {"color": "#ffffff", "weight": 0, "fillColor": "#ffffff", "fillOpacity": 0.9}).add_to(lane_marks)
        lane_marks.add_to(m)
        if detail["connections"]["features"]:
            folium.GeoJson(detail["connections"], name="Turning paths", interactive=False,
                           style_function=lambda f: {"color": "#ffd84a", "weight": 1, "opacity": 0.85}).add_to(m)
    out_drawings = None
    if sel:
        fg = folium.FeatureGroup(name="Editing")

        class Props(MacroElement):
            _template = Template("""{% macro script(this, kwargs) %}
                {{ this._parent.get_name() }}.feature = {"type": "Feature", "properties": {{ this.props }} };
            {% endmacro %}""")

            def __init__(self, props):
                super().__init__()
                self.props = json.dumps(props)
        if jshape and len(jshape["coords"]) >= 3:
            pg = folium.Polygon(jshape["coords"], color="#ff8c00", weight=2, fill=False,
                                tooltip="Junction outline: drag its corners to reshape the junction")
            pg.add_child(Props({"kind": "jshape", "node": jshape["node"]}))
            pg.add_to(fg)
        for l in lines:
            pl = folium.PolyLine(l["coords"], color="#ff00aa", weight=4, opacity=0.95,
                                 tooltip="%s [%s] - click to add a bend" % (l["name"] or "road", l["edge"]))
            pl.add_child(Props({"kind": "road", "edge": l["edge"], "from": l["from"], "to": l["to"]}))
            pl.add_to(fg)
        for q in points:
            mk = folium.Marker(q["latlon"], tooltip=q["label"] + " - drag to move",
                               icon=folium.DivIcon(html='<div style="width:16px;height:16px;background:#ff8c00;'
                                                        'border:3px solid #fff;box-shadow:0 0 3px #000;"></div>',
                                                   icon_size=(22, 22), icon_anchor=(11, 11), class_name="sumo-node"))
            mk.add_child(Props({"kind": "node", "node": q["node"]}))
            mk.add_to(fg)
        fg.add_to(m)
        # "edit" must be an options object: with edit=True Leaflet.draw never makes the bend-point squares
        draw = Draw(feature_group=fg, draw_options={k: False for k in ("polyline", "polygon", "rectangle", "circle",
                                                                        "circlemarker", "marker")},
                    edit_options={"edit": {"selectedPathOptions": {"maintainColor": True, "dashArray": None,
                                                                   "opacity": 0.95, "fill": False}},
                                  "remove": False},
                    show_geometry_on_click=False)
        draw.add_to(m)
        m.add_child(LinkedEdit(draw, m, fg))
    folium.LayerControl(collapsed=True).add_to(m)
    out = st_folium(m, height=620, width=None, use_container_width=True,
                    key="ne_%s_%s_%s_%s_%s" % (sel["kind"] if sel else "", sel["id"] if sel else "", radius, show_conn,
                                              detail_lv),
                    returned_objects=["last_clicked", "all_drawings"])
    if out and out.get("last_clicked"):
        lc = (out["last_clicked"]["lat"], out["last_clicked"]["lng"])
        if st.session_state.get("last_click") != lc:
            st.session_state["last_click"] = lc
            st.session_state["edit_focus"] = list(lc)
            new = laneview.pick(net, lc[0], lc[1])
            if new and not (sel and new["kind"] == sel["kind"] and new["id"] == sel["id"]):
                st.session_state["edit_sel"] = new
                st.session_state.pop("edit_drawings", None)
                st.rerun()
            elif not new and big and not sel:
                st.rerun()
    if big and not focus:
        st.caption("This network is large, so lanes are drawn only near what you select. Click on the map to look closer.")
    if not sel:
        return
    drawings = (out or {}).get("all_drawings")
    if drawings:
        st.session_state["edit_drawings"] = drawings
    edits = mapedit.diff(net, lines, points, st.session_state.get("edit_drawings"), jshape=jshape)
    c1, c2 = st.columns([1, 2])
    if edits:
        c2.write("Ready to apply: " + "; ".join(describe_edit(e) for e in edits))
    else:
        c2.caption("No shape changes yet. Drag a square, or click the pink line to add a bend.")
    if c1.button("Apply shape changes", type="primary", disabled=not edits, key="apply_shape"):
        p.cfg.setdefault("base_edits", []).extend(edits)
        st.session_state.pop("edit_drawings", None)
        _save_base_edits(p, len(edits))


def road_panel(p, net, sel):
    from sumoapp import mapedit
    e = net.getEdge(sel["id"])
    rev = mapedit.road_pairs([e])[0][1]
    st.subheader("Road: %s" % (e.getName() or e.getID()))
    st.caption("Edge %s%s, %.0f m long, from junction %s to %s."
               % (e.getID(), (" and the opposite direction %s" % rev.getID()) if rev is not None else " (one-way)",
                  e.getLength(), e.getFromNode().getID(), e.getToNode().getID()))
    c1, c2, c3, c4, c5 = st.columns(5)
    lanes = c1.number_input("Lanes", 1, 8, e.getLaneNumber(), key="rp_lanes_" + e.getID())
    width = c2.number_input("Lane width (m)", 2.0, 5.0, round(e.getLanes()[0].getWidth(), 2), 0.1, key="rp_width_" + e.getID())
    speed = c3.number_input("Speed (km/h)", 5.0, 140.0, round(e.getSpeed() * 3.6, 1), key="rp_speed_" + e.getID())
    both = c4.checkbox("Both directions", rev is not None, disabled=rev is None, key="rp_both_" + e.getID())
    close = c5.checkbox("Close this road", False, key="rp_close_" + e.getID())
    if st.button("Save road", type="primary"):
        ids = [e.getID()] + ([rev.getID()] if (both and rev is not None) else [])
        edits = []
        for i in ids:
            ee = net.getEdge(i)
            if close:
                edits.append({"kind": "close", "edge": i})
                continue
            if int(lanes) != ee.getLaneNumber():
                edits.append({"kind": "lanes", "edge": i, "value": int(lanes)})
            if abs(float(speed) - ee.getSpeed() * 3.6) > 0.05:
                edits.append({"kind": "speed", "edge": i, "value": float(speed)})
            if abs(float(width) - ee.getLanes()[0].getWidth()) > 0.04:
                edits.append({"kind": "width", "edge": i, "value": float(width)})
        if edits:
            p.cfg.setdefault("base_edits", []).extend(edits)
            if close:
                st.session_state.pop("edit_sel", None)
            _save_base_edits(p, len(edits))
        else:
            st.info("Nothing changed.")
    with st.expander("Cut this road in two where you clicked (for a new access road or junction)"):
        lat, lon = sel["click"]
        nid = st.text_input("Name of the new junction", "split%d" % (len(p.cfg.get("base_edits", [])) + 1), key="sp_id")
        if st.button("Cut the road here"):
            p.cfg.setdefault("base_edits", []).append({"kind": "split_edge", "edge": e.getID(), "lat": lat, "lon": lon,
                                                       "node": nid, "both": True})
            _save_base_edits(p, 1)
        st.caption("The second part gets the id %s_b. If this road is an arm of a counted junction, check its movements in step 3." % e.getID())


def junction_panel(p, net, sel):
    n = net.getNode(sel["id"])
    st.subheader("Junction: %s" % n.getID())
    st.caption("%s, %d roads in, %d roads out." % (n.getType().replace("_", " "), len(n.getIncoming()), len(n.getOutgoing())))
    types = ["traffic_light", "priority", "right_before_left", "allway_stop", "priority_stop"]
    labels = {"traffic_light": "Traffic signal", "priority": "Priority (main road first)", "right_before_left":
              "Equal (first come)", "allway_stop": "All-way stop", "priority_stop": "Stop on minor roads"}
    cur = n.getType() if n.getType() in types else ("traffic_light" if n.getType().startswith("traffic_light") else "priority")
    c1, c2 = st.columns([2, 1])
    typ = c1.selectbox("Control", types, index=types.index(cur), format_func=labels.get, key="jp_type_" + n.getID())
    if c2.button("Save junction", type="primary", disabled=typ == cur):
        p.cfg.setdefault("base_edits", []).append({"kind": "node_type", "node": n.getID(), "value": typ})
        _save_base_edits(p, 1)
    if typ == "traffic_light" and cur == typ:
        st.caption("Set its timings or police control in the Signals tab.")
    if st.button("Go back to the automatic junction shape", key="jp_auto_" + n.getID(),
                 help="Removes a junction shape you drew, so the shape is worked out from the roads again."):
        p.cfg.setdefault("base_edits", []).append({"kind": "node_shape", "node": n.getID(), "points": []})
        _save_base_edits(p, 1)
    junction_cleanup(p, net, n)
    junction_turns_editor(p, net, n)


def _preview(p, edits, tag):
    """Apply edits to a copy of the current network, for a before/after look. Returns (path, warnings)."""
    import tempfile
    d = tempfile.mkdtemp(prefix="prev_")
    out = os.path.join(d, "preview.net.xml")
    w = network.apply_edits(p.base_net, edits, out, lefthand=p.cfg.get("lefthand", True),
                            log=os.path.join(d, "netconvert.log"))
    st.session_state["preview_" + tag] = {"path": out, "warn": w, "edits": edits}
    return out, w


def lane_preview_map(net_path, centre, key, height=360):
    """A small, look-only netedit-style map of one area of a network file."""
    from sumoapp import laneview
    net = laneview.read_full(net_path)
    lay = laneview.build(net, net.convertLonLat2XY(centre[1], centre[0]), 110, True)
    m = folium.Map(location=centre, zoom_start=19, tiles=None, max_zoom=21, control_scale=True)
    folium.TileLayer(tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                     attr="Esri World Imagery", name="Satellite", max_zoom=21, max_native_zoom=19).add_to(m)
    folium.GeoJson(lay["junctions"], style_function=lambda f: {"color": "#ff8c00", "weight": 2, "fillColor": "#6e6e6e",
                                                               "fillOpacity": 0.95},
                   tooltip=folium.GeoJsonTooltip(fields=["node", "type"], aliases=["junction", "control"])).add_to(m)
    folium.GeoJson(lay["lanes"], style_function=lambda f: {"color": "#202020", "weight": 0.6, "fillColor": "#4a4a4a",
                                                           "fillOpacity": 0.9},
                   tooltip=folium.GeoJsonTooltip(fields=["edge", "lane", "width_m"], aliases=["road", "lane", "width (m)"])).add_to(m)
    folium.GeoJson(lay["dividers"], interactive=False,
                   style_function=lambda f: {"color": "#fff", "weight": 1.2, "dashArray": "5,7"}).add_to(m)
    folium.GeoJson(lay["arrows"], interactive=False,
                   style_function=lambda f: {"weight": 0, "fillColor": "#fff", "fillOpacity": 0.9}).add_to(m)
    folium.GeoJson(lay["connections"], interactive=False,
                   style_function=lambda f: {"color": "#ffd84a", "weight": 1.2, "opacity": 0.9}).add_to(m)
    st_folium(m, height=height, width=None, use_container_width=True, key=key, returned_objects=[])


def junction_cleanup(p, net, n):
    nid = n.getID()
    st.markdown("#### Clean up this junction")
    st.caption("For a junction drawn as several small nodes with short stub roads between them (typical where a "
               "divided road crosses another). The app gathers them, merges them into one junction, and works out its "
               "shape and turning paths again from scratch.")
    c1, c2 = st.columns([2, 3])
    rad = c1.slider("Gather nodes joined by roads shorter than (m)", 5, 80, st.session_state.get("jc_radius", 30), 5,
                    key="jc_radius")
    members, inner = network.junction_cluster(net, nid, rad)
    if len(members) > 1:
        c2.info("This junction is made of **%d nodes** (%s) with **%d short roads** inside it. They are outlined in "
                "red on the map." % (len(members), ", ".join(members), len(inner)))
    else:
        c2.info("Only this one node was found. A clean-up still redraws its shape and its turning paths from "
                "scratch. Raise the distance if the junction's other parts were missed.")
    o1, o2 = st.columns(2)
    square = o1.checkbox("Make every arm meet the junction square-on", True, key="jc_square",
                         help="The last stretch of each road runs straight into the junction. The two one-way roads "
                              "of a divided road come together into one two-way road just before it.")
    stubs = o2.checkbox("Remove dead-end stubs shorter than 40 m", True, key="jc_stubs")
    edit = {"kind": "clean_junction", "nodes": members, "node": nid, "straighten": square, "drop_stubs": stubs}
    b1, b2 = st.columns(2)
    if b1.button("Preview the clean junction", key="jc_prev"):
        with st.spinner("Building a preview"):
            try:
                _preview(p, [edit], "clean")
            except Exception as exc:
                st.error(str(exc))
    pv = st.session_state.get("preview_clean")
    if pv and pv["edits"] == [edit] and os.path.exists(pv["path"]):
        lats, lons = zip(*[mapedit_ll(net, m) for m in members])
        centre = [sum(lats) / len(lats), sum(lons) / len(lons)]
        l, r = st.columns(2)
        with l:
            st.caption("Now")
            lane_preview_map(p.base_net, centre, "jc_before")
        with r:
            st.caption("After the clean-up")
            lane_preview_map(pv["path"], centre, "jc_after")
        if pv["warn"]:
            with st.expander("netconvert messages"):
                st.code("\n".join(pv["warn"][:30]))
        if b2.button("Apply the clean-up", type="primary", key="jc_apply"):
            p.cfg.setdefault("base_edits", []).append(edit)
            new_id = ("C_" + members[0]) if len(members) > 1 else nid
            st.session_state["edit_sel"] = {"kind": "node", "id": new_id, "click": centre}
            st.session_state.pop("preview_clean", None)
            _save_base_edits(p, 1)
    else:
        b2.button("Apply the clean-up", type="primary", key="jc_apply_off", disabled=True,
                  help="Look at the preview first.")


TURN_COLS = {"L": "Left", "T": "Through", "R": "Right", "U": "U-turn"}


def junction_turns_editor(p, net, n):
    nid = n.getID()
    st.markdown("#### Arms, lanes and turns")
    st.caption("One row per arm of the junction. Change the lanes coming in and going out, and tick the turns allowed "
               "from each arm. The turning paths are then drawn lane by lane from this table: left turns from the "
               "left lanes, right turns from the right lanes, through traffic in between.")
    rows = network.junction_arms(net, nid)
    if not rows:
        st.caption("This junction has no arms.")
        return
    df = pd.DataFrame([{"arm": r["arm"], "road": r["road"] or (r["in_edge"] or r["out_edge"]),
                        "lanes in": r["lanes_in"], "lanes out": r["lanes_out"],
                        **{TURN_COLS[k]: (r[k] if r["in_edge"] else None) for k in TURN_COLS}} for r in rows])
    ed = st.data_editor(df, hide_index=True, width="stretch", key="jt_" + nid, disabled=["arm", "road"],
                        column_config={"lanes in": st.column_config.NumberColumn(min_value=1, max_value=8, step=1),
                                       "lanes out": st.column_config.NumberColumn(min_value=1, max_value=8, step=1),
                                       **{v: st.column_config.CheckboxColumn(v) for v in TURN_COLS.values()}})
    arms, changed = [], False
    for r, (_, e) in zip(rows, ed.iterrows()):
        a = {"in_edge": r["in_edge"], "out_edge": r["out_edge"],
             "lanes_in": int(e["lanes in"]) if r["in_edge"] and pd.notna(e["lanes in"]) else r["lanes_in"],
             "lanes_out": int(e["lanes out"]) if r["out_edge"] and pd.notna(e["lanes out"]) else r["lanes_out"]}
        for k, col in TURN_COLS.items():
            a[k] = bool(e[col]) if r["in_edge"] and pd.notna(e[col]) else False
        if a["lanes_in"] != r["lanes_in"] or a["lanes_out"] != r["lanes_out"] or any(a[k] != r[k] for k in TURN_COLS if r["in_edge"]):
            changed = True
        arms.append(a)
    edit = {"kind": "junction_turns", "node": nid, "arms": arms}
    b1, b2 = st.columns(2)
    if b1.button("Preview these turns", key="jt_prev", disabled=not changed):
        with st.spinner("Building a preview"):
            try:
                _preview(p, [edit], "turns")
            except Exception as exc:
                st.error(str(exc))
    pv = st.session_state.get("preview_turns")
    ready = bool(pv and pv["edits"] == [edit] and os.path.exists(pv["path"]))
    if ready:
        centre = mapedit_ll(net, nid)
        l, r = st.columns(2)
        with l:
            st.caption("Now")
            lane_preview_map(p.base_net, centre, "jt_before")
        with r:
            st.caption("With these turns")
            lane_preview_map(pv["path"], centre, "jt_after")
    if not changed:
        b2.caption("Change a number or a tick in the table to preview it.")
    elif b2.button("Apply these turns", type="primary", key="jt_apply", disabled=not ready,
                   help=None if ready else "Look at the preview first."):
        p.cfg.setdefault("base_edits", []).append(edit)
        st.session_state.pop("preview_turns", None)
        _save_base_edits(p, 1)


def mapedit_ll(net, nid):
    from sumoapp import mapedit
    return mapedit.node_latlon(net, nid)


def _save_base_edits(p, n):
    try:
        p.save()
        w = p.rebuild_base()
        p.invalidate_demand()
        st.success("Network rebuilt with %d new edit(s). Rebuild the demand (step 3) before running." % n)
        if w:
            with st.expander("netconvert warnings"):
                st.code("\n".join(w[:30]))
        time.sleep(0.5)
        st.rerun()
    except Exception as exc:
        st.error(str(exc))


def add_link_form(p, net, where, scen=None):
    lc = st.session_state.get("last_click")
    c1, c2, c3 = st.columns(3)
    lid = c1.text_input("New link id", "newlink%d" % (len(p.cfg.get("base_edits", [])) + 1), key="lid_" + where)
    nm = c2.text_input("Road name", "", key="lnm_" + where)
    lanes = c3.number_input("Lanes", 1, 6, 2, key="lla_" + where)
    d1, d2, d3 = st.columns(3)
    frm = d1.text_input("From node id (or leave empty and give lat,lon)", "", key="lfr_" + where)
    frm_ll = d1.text_input("From lat,lon", "", key="lfl_" + where, placeholder="%.6f,%.6f" % lc if lc else "")
    to = d2.text_input("To node id", "", key="lto_" + where)
    to_ll = d2.text_input("To lat,lon", "", key="ltl_" + where)
    sp = d3.number_input("Speed (km/h)", 10, 120, 40, key="lsp_" + where)
    tw = d3.checkbox("Two-way", True, key="ltw_" + where)
    st.caption("Tip: click the map, read the nearest node id under it, and paste it here.")

    def ll(s):
        try:
            a, b = [float(x) for x in s.split(",")]
            return [a, b]
        except ValueError:
            return None
    if st.button("Add link", key="ladd_" + where):
        e = {"kind": "add_link", "id": lid, "name": nm, "lanes": int(lanes), "speed": float(sp), "two_way": tw,
             "from": frm.strip() or None, "to": to.strip() or None, "from_latlon": ll(frm_ll), "to_latlon": ll(to_ll)}
        if not (e["from"] or e["from_latlon"]) or not (e["to"] or e["to_latlon"]):
            st.error("Give a node id or lat,lon for both ends.")
            return
        if where == "base":
            p.cfg["base_edits"].append(e)
            _save_base_edits(p, 1)
        else:
            scen["net_edits"].append(e)
            p.save()
            st.success("Added to the scenario.")


def tls_editor(p, net, store, key, tid=None):
    """Edit signal phases; store = dict tls id -> {"phases": [...]}"""
    progs = network.tls_programs(net)
    if not progs:
        st.info("No signals in this network. Set junction control to traffic_light first (View and edit).")
        return False
    if tid is None:
        tid = st.selectbox("Signal", sorted(progs), key="tls_sel_" + key,
                           format_func=lambda t: "%s (%d phases, cycle %.0f s)" % (t, len(progs[t]["phases"]), sum(x[0] for x in progs[t]["phases"])))
    cur = store.get(tid, {}).get("phases") or [[d, s] for d, s, _ in progs[tid]["phases"]]
    df = pd.DataFrame(cur, columns=["duration_s", "state"])
    st.caption("State letters per link: G/g green (priority / give way), y amber, r red. Link order:")
    try:
        links = network.tls_link_edges(net, tid)
        st.dataframe(pd.DataFrame([(i, f, t, d) for i, (f, t, d) in sorted(links.items())],
                                  columns=["link", "from edge", "to edge", "turn"]), height=180, width="stretch")
    except Exception:
        pass
    ed = st.data_editor(df, num_rows="dynamic", key="tls_ed_" + key + tid, width="stretch")
    st.write("Cycle: **%.0f s**" % ed.duration_s.sum())
    c1, c2 = st.columns(2)
    if c1.button("Save timing", key="tls_save_" + key):
        n = progs[tid]["links"]
        bad = [s for s in ed.state if len(str(s)) != n]
        if bad:
            st.error("Every state needs %d letters." % n)
            return False
        store[tid] = {"phases": [[float(d), str(s)] for d, s in zip(ed.duration_s, ed.state)]}
        p.save()
        st.success("Saved.")
        return True
    if c2.button("Back to the network's own timing", key="tls_reset_" + key):
        store.pop(tid, None)
        p.save()
        st.rerun()
    return False


def signal_panel(p, net, tls_store, police_store, key, scenario=False):
    """Pick a signal, then fixed timing or police control for it."""
    progs = network.tls_programs(net)
    if not progs:
        st.info("No signals in this network. Set junction control to traffic_light first (View and edit).")
        return
    base_pol = p.cfg.get("base_police") or {}

    def mode_of(t):
        if t in police_store:
            return "police" if police_store[t].get("enabled", True) else "fixed"
        if scenario:
            return "base"
        return "fixed"

    def lab(t):
        m = mode_of(t)
        tag = {"police": "police control", "fixed": "fixed timing", "base": "as base (%s)" % (
            "police" if base_pol.get(t, {}).get("enabled") else "fixed")}[m]
        return "%s (%s)" % (t, tag)
    tid = st.selectbox("Signal", sorted(progs), key="sig_sel_" + key, format_func=lab)
    opts = (["Same as base"] if scenario else []) + ["Fixed timing (signal plan)", "Police control (traffic officer)"]
    cur = {"base": 0, "fixed": 1 if scenario else 0, "police": 2 if scenario else 1}[mode_of(tid)]
    choice = st.radio("Control", opts, index=cur, horizontal=True, key="sig_mode_" + key + tid)
    if choice == "Same as base":
        if tid in police_store:
            police_store.pop(tid)
            p.save()
        st.caption("This signal runs as in the base network.")
    elif choice.startswith("Fixed"):
        if police_store.get(tid, {}).get("enabled", False) or (scenario and base_pol.get(tid, {}).get("enabled")
                                                               and tid not in police_store):
            if st.button("Use fixed timing here", key="sig_fix_" + key + tid):
                if scenario:
                    police_store[tid] = {"enabled": False}
                else:
                    police_store.pop(tid, None)
                p.save()
                st.rerun()
        tls_editor(p, net, tls_store, key, tid=tid)
    else:
        police_editor(p, net, tid, police_store, key)


def police_editor(p, net, tid, store, key):
    from sumoapp import police
    with st.expander("How police control works in the model (assumptions)"):
        st.markdown(POLICE_HELP)
    c1, c2 = st.columns([2, 1])
    tpl = c1.selectbox("Sample sequence", list(police.TEMPLATES), format_func=lambda k: police.TEMPLATE_LABELS[k],
                       key="pol_tpl_" + key + tid)
    c1.caption(police.TEMPLATES[tpl])
    cfg = store.get(tid)
    if cfg is None or not cfg.get("enabled", True) or not cfg.get("stages"):
        if c2.button("Use this sample", type="primary", key="pol_load_" + key + tid):
            store[tid] = police.make_config(net, tid, tpl)
            store[tid]["enabled"] = True
            p.save()
            st.rerun()
        st.info("Pick a sample sequence and press Use this sample. You can then edit the stages and times.")
        return
    if c2.button("Replace with this sample", key="pol_repl_" + key + tid):
        store[tid] = police.make_config(net, tid, tpl)
        store[tid]["enabled"] = True
        p.save()
        st.rerun()
    apps = police.approaches(net, tid)
    st.write("Arms at this signal: " + " · ".join(a["label"] for a in apps))
    modes = {"order": "Fixed order (rotation)", "longest": "Longest queue next", "priority": "Main road priority (first stage = main road)"}
    m1, m2, m3, m4 = st.columns(4)
    cfg["mode"] = m1.selectbox("Officer's rule", list(modes), index=list(modes).index(cfg.get("mode", "order")),
                               format_func=modes.get, key="pol_mode_" + key + tid)
    cfg["clear_queue_m"] = m2.number_input("Queue counted as cleared (m)", 0.0, 200.0, float(cfg.get("clear_queue_m", 15)),
                                           key="pol_clr_" + key + tid)
    cfg["trigger_m"] = m3.number_input("Side-arm queue that gets green (m)", 0.0, 500.0, float(cfg.get("trigger_m", 60)),
                                       key="pol_trg_" + key + tid, help="Main road priority only.")
    cfg["max_wait"] = m4.number_input("Longest wait for any arm (s)", 30.0, 600.0, float(cfg.get("max_wait", 180)),
                                      key="pol_mw_" + key + tid)
    n1, n2, n3, n4 = st.columns(4)
    cfg["amber"] = n1.number_input("Amber (s)", 0.0, 10.0, float(cfg.get("amber", 3)), key="pol_am_" + key + tid)
    cfg["all_red"] = n2.number_input("All-red (s)", 0.0, 10.0, float(cfg.get("all_red", 2)), key="pol_ar_" + key + tid)
    cfg["space_per_veh_m"] = n3.number_input("Queue space per vehicle (m)", 2.0, 12.0, float(cfg.get("space_per_veh_m", 5.5)),
                                             key="pol_sp_" + key + tid)
    cfg["free_left"] = n4.checkbox("Free left turns", bool(cfg.get("free_left", True)), key="pol_fl_" + key + tid)
    st.write("Stages in the order the officer serves them (fixed-order rule). Arms: edge ids separated by commas.")
    df = pd.DataFrame([{"stage": s_.get("name", ""), "arms (edge ids)": ", ".join(s_.get("edges", [])),
                        "min green (s)": s_.get("min_green", 10), "max green (s)": s_.get("max_green", 60)}
                       for s_ in cfg.get("stages", [])])
    ed = st.data_editor(df, num_rows="dynamic", width="stretch", key="pol_st_" + key + tid)
    seq = " → ".join("%s (%s-%s s)" % (r["stage"], r["min green (s)"], r["max green (s)"]) for _, r in ed.iterrows())
    st.caption("Sequence: %s, with %.0f s amber and %.0f s all-red between stages." % (seq, cfg["amber"], cfg["all_red"]))
    b1, b2 = st.columns(2)
    if b1.button("Save police control", type="primary", key="pol_save_" + key + tid):
        valid = {a["edge"] for a in apps}
        stages, bad = [], []
        for _, r in ed.iterrows():
            es = [e.strip() for e in str(r["arms (edge ids)"] or "").split(",") if e.strip()]
            bad += [e for e in es if e not in valid]
            if es:
                stages.append({"name": str(r["stage"] or "Stage %d" % (len(stages) + 1)), "edges": es,
                               "min_green": float(r["min green (s)"] or 10), "max_green": float(r["max green (s)"] or 60)})
        if bad:
            st.error("These are not arms of this signal: %s" % ", ".join(bad))
        elif not stages:
            st.error("Add at least one stage.")
        else:
            cfg["stages"] = stages
            cfg["enabled"] = True
            p.save()
            st.success("Saved. The officer controls %s in every run that uses this setting." % tid)
    if b2.button("Remove police control", key="pol_rm_" + key + tid):
        store.pop(tid, None)
        p.save()
        st.rerun()


POLICE_HELP = """
* The officer serves **stages** one after another. A stage is one or more arms that get green together;
  amber and then all-red follow before the next stage.
* The officer **watches the queue** on the arm being served and stops it when the queue has cleared
  (shorter than *queue counted as cleared*) or at the **maximum green**, never before the **minimum green**.
* **Rules:** *fixed order* serves the stages in turn and skips an arm with nobody waiting; *longest queue next*
  serves the arm with the longest queue; *main road priority* keeps the first stage (main road) green until a side
  arm's queue reaches the trigger length, or the main road reaches its maximum green.
* No arm waits longer than *longest wait*: it is served next whatever the rule.
* **Free left turns** (kerb side) move in every stage, giving way.
* With two arms in one stage (main road both directions), right turns and U-turns give way to oncoming traffic.
* Queue = stopped vehicles on the arm's approach lanes x the space per vehicle, checked every second.
* The signal plan of the network is not used at a police-controlled junction. Results include a table of how
  long each stage was served (mean green, cycles per hour).
* The samples are starting points. Watch the junction (or a video) and set the order and the times you see.
"""


def net_signals(p):
    st.caption("Base settings apply to every scenario. Scenario changes are set in step 4.")
    signal_panel(p, p.net(), p.cfg.setdefault("base_tls", {}), p.cfg.setdefault("base_police", {}), "base")


def net_io(p):
    with open(p.base_net, "rb") as fh:
        st.download_button("Download base network (.net.xml)", fh.read(), file_name="base.net.xml")
    st.caption("Edit it in netedit on another PC if you need detailed geometry work, then upload it in Build → SUMO .net.xml. "
               "Uploading replaces the network and clears the base edits; the movement mapping is kept but should be checked.")


# =============================================================================== 3 Demand
def page_demand():
    st.header("3 · Counts and demand")
    p = P()
    need(p, "Create or open a project first (step 1).")
    tabs = st.tabs(["Counts", "Junctions and movements", "Fixed routes", "Build demand"])
    with tabs[0]:
        dem_counts(p)
    with tabs[1]:
        if not p.has_net():
            st.info("Build the network first (step 2).")
        elif not len(p.counts()):
            st.info("Upload counts first.")
        else:
            dem_mapping(p)
    with tabs[2]:
        if p.has_net():
            fixed_routes_editor(p, p.net(), p.cfg.setdefault("base_fixed_routes", []), "base")
    with tabs[3]:
        dem_build(p)


def dem_counts(p):
    ct = p.class_table()
    st.caption("Upload one or more Excel files of 15-minute classified counts. The survey layout of the airshow files "
               "(TMC Data sheet with Direction blocks) and the app template are read automatically; other layouts use the "
               "column mapping below.")
    st.download_button("Download the count template (Excel)", tmc.template_bytes(ct), file_name="count_template.xlsx")
    ups = st.file_uploader("Count files", type=["xlsx", "xlsm", "csv"], accept_multiple_files=True, key="cnt_up")
    replace = st.checkbox("Replace the counts already loaded", value=False)
    if ups and st.button("Read files", type="primary"):
        tidy = [] if replace else [p.counts()]
        names = [] if replace else list(p.cfg.get("count_files", []))
        for f in ups:
            try:
                df, info = tmc.read_any(f.getvalue(), f.name, ct)
                if info.get("unmatched_classes"):
                    st.warning("%s: columns not matched to a vehicle class (ignored): %s. Add them as aliases in step 1."
                               % (f.name, ", ".join(info["unmatched_classes"])))
                done = set(tidy[0].junction) if tidy and len(tidy[0]) else set()
                if set(df.junction) & done:
                    st.warning("%s: junction %s was already loaded; its old counts were replaced."
                               % (f.name, ", ".join(set(df.junction) & done)))
                    tidy[0] = tidy[0][~tidy[0].junction.isin(df.junction)]
                tidy.append(df)
                names.append(f.name)
                st.write("✅ %s: %s, %d movements" % (f.name, info.get("junction"), df.movement.nunique()))
            except Exception as exc:
                st.error("%s: %s" % (f.name, exc))
                st.session_state["mapcols_file"] = (f.name, f.getvalue())
        all_ = pd.concat([t for t in tidy if len(t)], ignore_index=True) if any(len(t) for t in tidy) else pd.DataFrame()
        if len(all_):
            p.set_counts(all_)
            p.cfg["count_files"] = names
            p.invalidate_demand()
    if st.session_state.get("mapcols_file"):
        column_mapping_ui(p, ct)
    t = p.counts()
    if not len(t):
        return
    pcu = p.pcu()
    st.subheader("Loaded counts")
    s = tmc.summary(t, pcu)
    g = s.groupby("junction").agg(movements=("movement", "count"), vehicles=("count", "sum"), pcu=("pcu", "sum")).reset_index()
    st.dataframe(g.round(0), width="stretch")
    pk = tmc.peak_hour(t, pcu)
    if pk:
        st.write("Busiest hour over all junctions: **%s to %s** (%.0f PCU). Set the analysis period in step 1."
                 % (hhmm(pk[0]), hhmm(pk[1]), pk[2]))
    prof = t.copy()
    prof["pcu"] = prof["count"] * prof["vclass"].map(pcu).fillna(1)
    prof = prof[prof.kind == "turn"].groupby(["junction", "t0"], as_index=False)["pcu"].sum()
    prof["time"] = prof.t0.map(hhmm)
    st.plotly_chart(px.line(prof, x="time", y="pcu", color="junction", markers=True,
                            title="15-minute PCU entering each junction (turning counts)"), width="stretch")
    cls = t.groupby("vclass", as_index=False)["count"].sum()
    st.plotly_chart(px.pie(cls, names="vclass", values="count", title="Vehicle mix (all counts)"), width="stretch")
    if st.button("Remove all counts"):
        p.set_counts(t.iloc[0:0])
        p.cfg["count_files"] = []
        p.save()
        st.rerun()


def column_mapping_ui(p, ct):
    name, data = st.session_state["mapcols_file"]
    st.subheader("Column mapping for %s" % name)
    try:
        if name.lower().endswith(".csv"):
            raw = pd.read_csv(io.BytesIO(data), header=None)
            sheet = None
        else:
            xl = pd.ExcelFile(io.BytesIO(data))
            sheet = st.selectbox("Sheet", xl.sheet_names)
            raw = pd.read_excel(io.BytesIO(data), sheet_name=sheet, header=None)
    except Exception as exc:
        st.error(str(exc))
        return
    st.dataframe(raw.head(15), width="stretch")
    hr = st.number_input("Header row (0 = first row shown)", 0, 50, 0)
    df = raw.iloc[hr + 1:].copy()
    df.columns = [str(c) for c in raw.iloc[hr]]
    cols = ["(none)"] + list(df.columns)
    c1, c2, c3, c4, c5 = st.columns(5)
    jc = c1.selectbox("Junction column", cols)
    fixed = c1.text_input("or one junction name for the whole file", "")
    mc = c2.selectbox("Movement column", cols)
    kc = c3.selectbox("Kind column (turn/link)", cols)
    fc = c4.selectbox("Time / start column", cols)
    tc = c5.selectbox("End time column", cols)
    clsmap = {}
    st.write("Vehicle class columns:")
    cc = st.columns(4)
    for i, c in enumerate([c for c in df.columns if c not in (jc, mc, kc, fc, tc)]):
        guess = vtypes.match_class(c, ct)
        opts = ["(ignore)"] + list(ct.key)
        v = cc[i % 4].selectbox(str(c), opts, index=opts.index(guess) if guess in opts else 0, key="cm_" + str(c))
        if v != "(ignore)":
            clsmap[c] = v
    if st.button("Read with this mapping"):
        try:
            nz = lambda x: None if x == "(none)" else x
            tidy = tmc.read_mapped(df, {"junction": nz(jc), "movement": nz(mc), "kind": nz(kc), "from": nz(fc), "to": nz(tc)},
                                   ct, class_columns=clsmap, fixed_junction=fixed or None)
            old = p.counts()
            old = old[~old.junction.isin(tidy.junction)] if len(old) else old
            p.set_counts(pd.concat([old, tidy], ignore_index=True))
            p.cfg.setdefault("count_files", []).append(name)
            p.invalidate_demand()
            st.session_state.pop("mapcols_file", None)
            st.success("Read %d rows." % len(tidy))
            st.rerun()
        except Exception as exc:
            st.error(str(exc))


def dem_mapping(p):
    net = p.net()
    tidy = p.counts()
    js = sorted(tidy.junction.unique())
    J = p.cfg.setdefault("junctions", {})
    st.caption("1) Pick a junction, click its centre on the map (or type lat, lon), and press Set location. "
               "2) Fill in the arm each movement comes from and goes to, using your survey movement diagram.")
    c1, c2 = st.columns([1, 2])
    with c1:
        jsel = st.selectbox("Junction", js, format_func=lambda j: ("✅ " if j in J and J[j].get("nodes") else "⬜ ") + j)
        jd = J.get(jsel, {})
        lc = st.session_state.get("map_click")
        lat = st.number_input("Latitude", value=float(jd.get("lat", lc[0] if lc else network.bounds_latlon(net)[0])), format="%.6f")
        lon = st.number_input("Longitude", value=float(jd.get("lon", lc[1] if lc else network.bounds_latlon(net)[1])), format="%.6f")
        if lc and st.button("Use the last map click"):
            lat, lon = lc
        rad = st.slider("Junction radius (m)", 10, 120, int(jd.get("radius", 30)),
                        help="All network nodes within this radius form the junction (joined or dual-carriageway junctions).")
        if st.button("Set location", type="primary"):
            nodes = mapping.cluster_nodes(net, lat, lon, rad)
            J[jsel] = {"lat": lat, "lon": lon, "radius": rad, "nodes": nodes}
            p.save()
            st.rerun()
        if jd.get("nodes"):
            st.write("Nodes: %s" % ", ".join(jd["nodes"]))
    with c2:
        pts = [{"lat": v["lat"], "lon": v["lon"], "label": k, "color": "red" if k == jsel else "orange"} for k, v in J.items()]
        out = net_map(net, key="jmap", points=pts, height=420)
        if out and out.get("last_clicked"):
            st.session_state["map_click"] = (out["last_clicked"]["lat"], out["last_clicked"]["lng"])
            st.caption("Last click: %.6f, %.6f" % st.session_state["map_click"])
    if not jd.get("nodes"):
        st.info("Set the location of %s to map its movements." % jsel)
        return
    ins, outs = mapping.arms(net, jd["nodes"])
    m = p.mapping()
    sub = m[m.junction == jsel].copy()
    st.subheader("Movements at %s" % jsel)
    st.write("Arms in: " + " · ".join(a["label"] for a in ins))
    st.write("Arms out: " + " · ".join(a["label"] for a in outs))
    edge_opts = [""] + [a["label"] for a in ins] + [a["label"] for a in outs]
    for e in sub.edge:
        if e and e not in edge_opts:
            edge_opts.append(e)
    ed = st.data_editor(
        sub, key="map_ed_" + jsel, width="stretch", hide_index=True,
        disabled=["junction", "movement", "kind", "total_veh"],
        column_config={"from_arm": st.column_config.SelectboxColumn("from arm (turns)", options=[""] + [a["label"] for a in ins]),
                       "to_arm": st.column_config.SelectboxColumn("to arm (turns)", options=[""] + [a["label"] for a in outs]),
                       "edge": st.column_config.SelectboxColumn("edge (link counts)", options=edge_opts),
                       "include": st.column_config.CheckboxColumn("use"),
                       "total_veh": st.column_config.NumberColumn("vehicles in file", format="%d")})
    b1, b2, b3 = st.columns(3)
    if b1.button("Save movements", type="primary"):
        m = m[m.junction != jsel]
        m = pd.concat([m, ed], ignore_index=True)
        p.set_mapping(m)
        p.invalidate_demand()
        st.success("Saved.")
    if b2.button("Fill in clockwise order (then check!)"):
        m2 = mapping.autofill_in_order(m, jsel, ins, outs)
        p.set_mapping(m2)
        st.rerun()
    full = p.mapping()
    probs = mapping.check(net, full)
    if len(probs):
        st.warning("Problems in the mapping:")
        st.dataframe(probs, width="stretch")
    done = full[(full.include) & (((full.kind == "turn") & (full.from_arm != "") & (full.to_arm != "")) |
                                  ((full.kind == "link") & (full.edge != "")))]
    st.caption("%d of %d movements mapped over all junctions." % (len(done), int(full.include.sum())))
    with st.expander("Save or load the mapping as CSV (to reuse it in another project)"):
        download_df(full, "movement_mapping.csv", "Download mapping CSV")
        up = st.file_uploader("Upload mapping CSV", type=["csv"], key="map_up")
        if up is not None and st.button("Load mapping"):
            mm = pd.read_csv(up, dtype={"movement": str}).fillna("")
            p.set_mapping(mm)
            st.rerun()
        jj = st.file_uploader("Upload junction locations JSON", type=["json"], key="jj_up")
        st.download_button("Download junction locations JSON", json.dumps(J, indent=1), file_name="junctions.json")
        if jj is not None and st.button("Load junction locations"):
            J.update(json.loads(jj.getvalue()))
            for k, v in J.items():
                v["nodes"] = mapping.cluster_nodes(net, v["lat"], v["lon"], v.get("radius", 30))
            p.save()
            st.rerun()


def fixed_routes_editor(p, net, store, key):
    st.caption("Fixed routes: buses or shuttles that follow a set path (start, via, end edges) at a frequency, "
               "with optional stops. Edge ids show when you hover the map.")
    ct = p.class_table()
    if store:
        st.dataframe(pd.DataFrame([{"name": r["name"], "vehicle": r["vtype"], "edges": " > ".join(r["edges"]),
                                    "veh/h": r["vph"], "from": hhmm(r["begin"]), "to": hhmm(r["end"]),
                                    "stops": "; ".join("%s %ss" % (s["edge"], s["duration"]) for s in r.get("stops", []))}
                                   for r in store]), width="stretch")
        rm = st.multiselect("Remove routes", [r["name"] for r in store], key="frrm_" + key)
        if st.button("Remove selected routes", key="frrmb_" + key) and rm:
            store[:] = [r for r in store if r["name"] not in rm]
            p.save()
            st.rerun()
    edges = sorted(e.getID() for e in net.getEdges() if e.getFunction() != "internal")
    with st.form("fr_form_" + key):
        c1, c2, c3 = st.columns(3)
        nm = c1.text_input("Route name", "Shuttle %d" % (len(store) + 1))
        vt = c2.selectbox("Vehicle class", list(ct.key), index=list(ct.key).index("bus") if "bus" in list(ct.key) else 0)
        vph = c3.number_input("Vehicles per hour", 0.0, 600.0, 12.0)
        d1, d2, d3, d4 = st.columns(4)
        start = d1.selectbox("Start edge", edges)
        via = d2.multiselect("Via edges (in order)", edges)
        end = d3.selectbox("End edge", edges)
        b = d4.text_input("From", hhmm(p.cfg["period"]["begin_min"]))
        e = d4.text_input("To", hhmm(p.cfg["period"]["end_min"]))
        stops = st.data_editor(pd.DataFrame({"edge": pd.Series(dtype=str), "duration": pd.Series(dtype=float)}),
                               num_rows="dynamic", key="fr_stops_" + key,
                               column_config={"edge": st.column_config.SelectboxColumn(options=edges),
                                              "duration": st.column_config.NumberColumn("dwell (s)")})
        if st.form_submit_button("Add route"):
            r = {"name": nm, "vtype": vt, "vph": vph, "edges": [start] + via + [end],
                 "begin": parse_hhmm(b, p.cfg["period"]["begin_min"]), "end": parse_hhmm(e, p.cfg["period"]["end_min"]),
                 "stops": [{"edge": s, "duration": float(d or 30)} for s, d in zip(stops.edge, stops.duration) if s]}
            lines, probs = scenarios.fixed_route_xml([r], net, ct)
            if probs:
                st.error("; ".join(probs))
            else:
                store.append(r)
                p.save()
                st.success("Added %s (%d edges)." % (nm, len(lines[0].split('edges="')[1].split())))
    if store:
        lines, _ = scenarios.fixed_route_xml(store, net, ct)
        hl = []
        for l in lines:
            if l.strip().startswith("<route"):
                hl += l.split('edges="')[1].split('"')[0].split()
        net_map(net, highlight=hl, key="frmap_" + key, height=380)


def dem_build(p):
    if not p.has_net() or not len(p.counts()):
        st.info("Network and counts are needed.")
        return
    per = p.cfg["period"]
    rel = mapping.relations(p.mapping())
    st.write("Mapped movements: **%d**. Demand for %s to %s (+%d min warm-up)."
             % (len(rel), hhmm(per["begin_min"]), hhmm(per["end_min"]), per["warmup_min"]))
    c1, c2 = st.columns(2)
    opt = c1.checkbox("Best fit (linear programming)", value=True,
                      help="Uses routeSampler --optimize full. Slower but matches the counts more closely.")
    seed = c2.number_input("Random seed for the demand", 1, 999, 42)
    if st.button("Build demand", type="primary", disabled=not rel):
        bar = st.progress(0.0)
        try:
            res = demand.build(p.base_net, p.counts(), rel, list(p.class_table().key), per["begin_min"], per["end_min"],
                               p.path("demand"), warmup_min=per["warmup_min"], seed=int(seed), optimize=opt,
                               progress=lambda x, s: bar.progress(min(1.0, x), s), log=p.path("demand", "demand.log"))
            g, stt = demand.fit_summary(res["fit"], per["a0_min"] * 60, per["a1_min"] * 60)
            p.cfg["demand"] = {"vehicles": res["vehicles"], "candidates": res["candidates"], "stats": stt,
                               "built": time.strftime("%Y-%m-%d %H:%M")}
            p.save()
            bar.progress(1.0, "Done")
        except Exception as exc:
            st.error(str(exc))
    dm = p.cfg.get("demand") or {}
    if dm.get("vehicles"):
        stt = dm["stats"]
        a, b, c, d = st.columns(4)
        a.metric("Vehicles", "{:,}".format(dm["vehicles"]))
        b.metric("Movements with GEH < 5", "%d of %d" % (stt["geh_lt5"], stt["movements"]), "%.0f %%" % stt["geh_lt5_pct"])
        c.metric("R² (15-min counts)", stt["r2_15min"])
        d.metric("Candidate routes", "{:,}".format(dm["candidates"]))
        st.caption("This is the fit of the demand itself (vehicles by departure time). Step 6 shows the fit after "
                   "simulation, which is the real calibration check. Built %s." % dm.get("built"))
        fp = p.path("demand", "fit_intervals.csv")
        if os.path.exists(fp):
            fit = pd.read_csv(fp)
            g, _ = demand.fit_summary(fit, per["a0_min"] * 60, per["a1_min"] * 60)
            fig = px.scatter(g, x="observed_vph", y="model_vph", color="junction", hover_data=["movement", "GEH"],
                             title="Analysis period: counted vs demand flow per movement (veh/h)")
            mx = float(max(g.observed_vph.max(), g.model_vph.max(), 1))
            fig.add_trace(go.Scatter(x=[0, mx], y=[0, mx], mode="lines", line=dict(dash="dot", color="grey"), showlegend=False))
            st.plotly_chart(fig, width="stretch")
            st.dataframe(g.sort_values("GEH", ascending=False), width="stretch", height=300)
            download_df(g, "demand_fit.csv")


# =============================================================================== 4 Scenarios
def page_scenarios():
    st.header("4 · Scenarios")
    p = P()
    need(p and p.has_net(), "Build the network first (step 2).")
    S = p.cfg.setdefault("scenarios", [])
    st.write("**Base**: the network and demand as built in steps 2 and 3.")
    if S:
        st.dataframe(pd.DataFrame([{"scenario": s["name"], "contents": scenarios.describe(s), "notes": s.get("notes", "")}
                                   for s in S]), width="stretch", hide_index=True)
    c1, c2, c3 = st.columns(3)
    nm = c1.text_input("New scenario name", "Scenario %d" % (len(S) + 1))
    typ = c2.selectbox("Starting type (parts can be combined later)", list(scenarios.SCENARIO_TYPES))
    if c3.button("Add scenario", type="primary"):
        if nm in p.scenario_names():
            st.error("That name is already used.")
        else:
            s = scenarios.new_scenario(nm)
            s["type"] = scenarios.SCENARIO_TYPES[typ]
            S.append(s)
            p.save()
            st.session_state["scen_sel"] = nm
            st.rerun()
    if not S:
        return
    names = [s["name"] for s in S]
    sel = st.selectbox("Edit scenario", names, key="scen_sel")
    s = p.scenario(sel)
    net = p.net()
    t = s.get("type", "growth")
    s["notes"] = st.text_input("Notes", s.get("notes", ""))
    with st.expander("Demand growth", expanded=t == "growth"):
        s["growth_pct"] = st.number_input("Growth of all base traffic (%)", -90.0, 300.0, float(s.get("growth_pct", 0)), 1.0)
        gb = pd.DataFrame([{"class": k, "growth %": s.get("growth_by_class", {}).get(k, None)} for k in p.class_table().key])
        gb = st.data_editor(gb, key="gb_" + sel, disabled=["class"], hide_index=True)
        s["growth_by_class"] = {r["class"]: float(r["growth %"]) for _, r in gb.iterrows() if pd.notna(r["growth %"])}
        st.caption("A class value overrides the overall growth for that class. Added vehicles copy the counted routes.")
    with st.expander("New development trips / event traffic", expanded=t in ("development", "event")):
        extra_editor(p, net, s, sel)
    with st.expander("Road widening, speeds and closures", expanded=t in ("widening", "links", "event")):
        scen_net_editor(p, net, s, sel)
    with st.expander("New link", expanded=t == "links"):
        add_link_form(p, net, "scen_" + sel, scen=s)
    with st.expander("Signal timing and police control", expanded=t == "signals"):
        signal_panel(p, net, s.setdefault("tls", {}), s.setdefault("police", {}), "scen_" + sel, scenario=True)
    with st.expander("Fixed routes (shuttles, buses)", expanded=t == "event"):
        fixed_routes_editor(p, net, s.setdefault("fixed_routes", []), "scen_" + sel)
    with st.expander("Routing", expanded=t == "links"):
        use = st.checkbox("Use the project setting", value=s.get("rerouting") in (None, ""), key="rr_use_" + sel)
        if use:
            s["rerouting"] = None
        else:
            s["rerouting"] = st.slider("Share of drivers who re-route during the run", 0.0, 1.0,
                                       float(s.get("rerouting") or 0.5), 0.05, key="rr_" + sel)
        st.caption("Routes come from the count-matched base. With a new link or a widening, set a re-routing share so "
                   "that drivers can find the new road. Vehicles whose route uses a closed road are always re-routed.")
    c1, c2, c3 = st.columns(3)
    if c1.button("Save scenario", type="primary"):
        p.save()
        st.success("Saved: %s" % scenarios.describe(s))
    dup = c2.text_input("Copy as", sel + " copy")
    if c2.button("Copy scenario"):
        S.append(scenarios.copy_scenario(s, dup))
        p.save()
        st.rerun()
    if c3.button("Delete scenario"):
        p.cfg["scenarios"] = [x for x in S if x["name"] != sel]
        p.save()
        st.rerun()


def extra_editor(p, net, s, key):
    st.caption("Each row is a generator: vehicles arriving at the site (in) and leaving it (out) per hour, between two "
               "times. Origins and destinations are spread over the network boundaries in proportion to today's "
               "traffic. Use the site access edges (hover the map for ids). Class mix: counted mix unless given.")
    edges = [""] + sorted(e.getID() for e in net.getEdges() if e.getFunction() != "internal")
    rows = [{"name": b.get("name", ""), "in_edge": b.get("in_edge", ""), "out_edge": b.get("out_edge", ""),
             "in_vph": b.get("in_vph", 0), "out_vph": b.get("out_vph", 0), "from": hhmm(b.get("begin", 0)),
             "to": hhmm(b.get("end", 0)), "class mix": ", ".join("%s:%s" % kv for kv in (b.get("classes") or {}).items())}
            for b in s.get("extra_demand", [])]
    df = pd.DataFrame(rows, columns=["name", "in_edge", "out_edge", "in_vph", "out_vph", "from", "to", "class mix"])
    ed = st.data_editor(df, num_rows="dynamic", key="xd_" + key, width="stretch",
                        column_config={"in_edge": st.column_config.SelectboxColumn("arrive on edge", options=edges),
                                       "out_edge": st.column_config.SelectboxColumn("leave from edge", options=edges),
                                       "in_vph": st.column_config.NumberColumn("in veh/h"),
                                       "out_vph": st.column_config.NumberColumn("out veh/h"),
                                       "class mix": st.column_config.TextColumn(help="e.g. car:0.6, tw:0.3, bus:0.1 (empty = counted mix)")})
    per = p.cfg["period"]
    blocks = []
    for _, r in ed.iterrows():
        if not r["name"] and not r["in_edge"] and not r["out_edge"]:
            continue
        mix = {}
        for part in str(r.get("class mix") or "").split(","):
            if ":" in part:
                k, v = part.split(":", 1)
                try:
                    mix[k.strip()] = float(v)
                except ValueError:
                    pass
        blocks.append({"name": r["name"] or "block", "in_edge": r["in_edge"] or None, "out_edge": r["out_edge"] or None,
                       "in_vph": float(r["in_vph"] or 0), "out_vph": float(r["out_vph"] or 0),
                       "begin": parse_hhmm(r["from"], per["begin_min"]), "end": parse_hhmm(r["to"], per["end_min"]),
                       "classes": mix or None, "origins": "base"})
    s["extra_demand"] = blocks


def scen_net_editor(p, net, s, key):
    et = network.edge_table(net)
    edits = s.setdefault("net_edits", [])
    q = st.text_input("Filter roads by name or edge id", "", key="sf_" + key)
    show = et[et.edge.str.contains(q, case=False, regex=False) | et.name.str.contains(q, case=False, regex=False)] if q else et
    cur = {}
    for e in edits:
        cur.setdefault(e.get("edge"), {})[e["kind"]] = e.get("value", True)
    show = show.copy()
    show["new_lanes"] = [cur.get(e, {}).get("lanes", l) for e, l in zip(show.edge, show.lanes)]
    show["new_speed_kmh"] = [cur.get(e, {}).get("speed", v) for e, v in zip(show.edge, show.speed_kmh)]
    show["close"] = [bool(cur.get(e, {}).get("close", False)) for e in show.edge]
    ed = st.data_editor(show[["edge", "name", "lanes", "new_lanes", "speed_kmh", "new_speed_kmh", "close", "length_m"]],
                        key="sne_" + key, width="stretch", height=300,
                        disabled=["edge", "name", "lanes", "speed_kmh", "length_m"])
    both = st.checkbox("Closing a road closes both directions (untick for a one-way conversion)", value=True, key="both_" + key)
    if st.button("Apply road changes to scenario", key="sneb_" + key):
        shown = set(show.edge)
        keep = [e for e in edits if e.get("edge") not in shown or e["kind"] not in ("lanes", "speed", "close")]
        for _, r in ed.iterrows():
            if int(r["new_lanes"]) != int(r["lanes"]):
                keep.append({"kind": "lanes", "edge": r["edge"], "value": int(r["new_lanes"])})
            if abs(float(r["new_speed_kmh"]) - float(r["speed_kmh"])) > 0.05:
                keep.append({"kind": "speed", "edge": r["edge"], "value": float(r["new_speed_kmh"])})
            if bool(r["close"]):
                keep.append({"kind": "close", "edge": r["edge"], "both": both})
        s["net_edits"] = keep
        p.save()
        st.success("Scenario network changes: %s" % scenarios.describe(s))
    if edits:
        st.dataframe(pd.DataFrame(edits), width="stretch")
        rm = st.multiselect("Remove edits (row numbers)", list(range(len(edits))), key="sner_" + key)
        if st.button("Remove selected", key="snerb_" + key) and rm:
            s["net_edits"] = [e for i, e in enumerate(edits) if i not in rm]
            p.save()
            st.rerun()
    hl = [e["edge"] for e in edits if e.get("edge")]
    net_map(net, highlight=hl, key="snmap_" + key, height=380, legend="Changed roads are shown in pink.")


# =============================================================================== 5 Run
def page_run():
    st.header("5 · Run")
    p = P()
    need(p and p.has_net(), "Build the network first (step 2).")
    dm = p.cfg.get("demand") or {}
    need(dm.get("vehicles"), "Build the demand first (step 3).")
    ro, per = p.cfg["run"], p.cfg["period"]
    names = p.scenario_names()
    sel = st.multiselect("Scenarios to run", names, default=[n for n in names if p.load_result(n) is None] or names)
    st.write("%d seed(s) each, %d at a time, %s to %s plus %d min warm-up. Change these in step 1."
             % (ro["seeds"], ro.get("workers", 2), hhmm(per["begin_min"]), hhmm(per["end_min"]), per["warmup_min"]))
    running = jobs.is_running(p)
    c1, c2 = st.columns(2)
    if c1.button("Start runs", type="primary", disabled=running or not sel):
        jobs.start(p, sel)
        time.sleep(1.5)
        st.rerun()
    if c2.button("Stop runs", disabled=not running):
        jobs.stop(p)
        st.rerun()
    status_panel(p)


@st.fragment(run_every=4)
def status_panel(p):
    js = jobs.job_status(p)
    if not js:
        st.caption("No runs started yet.")
        return
    state = js.get("state")
    running = jobs.is_running(p)
    if state == "running" and not running:
        state = "stopped (the app restarted or the run was interrupted)"
    st.write("**Status: %s** — %s" % (state, js.get("step", "")))
    per = p.cfg["period"]
    b, e = (per["begin_min"] - per["warmup_min"]) * 60, per["end_min"] * 60
    rows = []
    for name in js.get("scenarios", []):
        for s in range(1, int(p.cfg["run"]["seeds"]) + 1):
            stt = run.read_status(p.run_dir(name, s))
            if not stt:
                continue
            frac = (float(stt.get("sim_time", b)) - b) / max(1, e - b)
            el = (stt.get("finished") or time.time()) - stt.get("started", time.time())
            rows.append({"scenario": name, "seed": s, "state": stt.get("state"), "progress": min(1.0, max(0.0, frac)),
                         "simulated": hhmm(float(stt.get("sim_time", b)) / 60), "minutes": round(el / 60, 1)})
    if rows:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True,
                     column_config={"progress": st.column_config.ProgressColumn(min_value=0, max_value=1)})
    if js.get("error"):
        st.error(js["error"])
    with st.expander("Log"):
        st.code("\n".join(js.get("log", [])[-40:]))
        for name in js.get("scenarios", []):
            for s in range(1, int(p.cfg["run"]["seeds"]) + 1):
                stt = run.read_status(p.run_dir(name, s))
                if stt.get("state") == "failed":
                    st.write("%s seed %d:" % (name, s))
                    st.code(stt.get("tail", ""))
    if js.get("state") == "done":
        st.success("All runs finished. Open step 6 for the results.")


# =============================================================================== 6 Results
def page_results():
    st.header("6 · Results")
    p = P()
    need(p, "Create or open a project first (step 1).")
    avail = [n for n in p.scenario_names() if p.load_result(n) is not None]
    need(avail, "No results yet. Run the scenarios in step 5.")
    c1, c2 = st.columns(2)
    base_name = c1.selectbox("Compare against", avail, index=avail.index("Base") if "Base" in avail else 0)
    others = [n for n in avail if n != base_name]
    scen_name = c2.selectbox("Scenario", others or [base_name])
    B, S = p.load_result(base_name), p.load_result(scen_name)
    st.caption("%s: %s (built %s, %d seeds). %s: %s (built %s, %d seeds)."
               % (base_name, B.get("description"), B.get("built"), B.get("seeds", 1), scen_name, S.get("description"),
                  S.get("built"), S.get("seeds", 1)))
    per = p.cfg["period"]
    st.write("Analysis period **%s to %s**." % (hhmm(per["a0_min"]), hhmm(per["a1_min"])))
    xl = p.path("results", "results.xlsx")
    if st.button("Make Excel of all scenarios"):
        allr = {n: p.load_result(n) for n in avail}
        results.to_excel(xl, allr, base_name, {"project": p.cfg["name"], "analysis period": "%s-%s" % (hhmm(per["a0_min"]), hhmm(per["a1_min"])),
                                               "base": base_name, "seeds": p.cfg["run"]["seeds"],
                                               "made": time.strftime("%Y-%m-%d %H:%M"), "sumo": env.version()})
    if os.path.exists(xl):
        with open(xl, "rb") as fh:
            st.download_button("⬇ Download results Excel", fh.read(), file_name=project.safe(p.cfg["name"]) + "_results.xlsx")
    tabs = st.tabs(["Network", "Junctions", "Links and map", "Calibration (GEH)", "Fixed routes and extra demand",
                    "Over time", "Police control", "Recording"])
    same = scen_name == base_name
    with tabs[0]:
        nt = B["network"][["measure", "unit", "value"]].rename(columns={"value": base_name})
        if not same:
            nt[scen_name] = S["network"]["value"].values
            nt["change"] = nt[scen_name] - nt[base_name]
            nt["change %"] = 100 * nt["change"] / nt[base_name].where(nt[base_name].abs() > 1e-9)
        st.dataframe(results.round_df(nt, 1), width="stretch", hide_index=True)
    with tabs[1]:
        for name, title in (("junctions", "Junctions"), ("approaches", "Approaches")):
            st.subheader(title)
            t = B[name] if same else results.compare(B, S, name)
            st.dataframe(results.round_df(t), width="stretch", hide_index=True)
            download_df(t, "%s_%s.csv" % (name, project.safe(scen_name)))
        if len(B["junctions"]):
            jd = B["junctions"][["junction", "delay_s_per_veh"]].assign(scenario=base_name)
            if not same:
                jd = pd.concat([jd, S["junctions"][["junction", "delay_s_per_veh"]].assign(scenario=scen_name)])
            st.plotly_chart(px.bar(jd, x="junction", y="delay_s_per_veh", color="scenario", barmode="group",
                                   title="Junction delay (s/veh)"), width="stretch")
    with tabs[2]:
        lk = B["links"] if same else results.compare(B, S, "links")
        named = st.checkbox("Only roads with a name or more than 100 veh/h", True)
        if named and len(lk):
            vcol = "volume_vph" if same else "volume_vph base"
            lk = lk[(lk["name"].astype(str) != "") | (lk[vcol] > 100)]
        st.dataframe(results.round_df(lk), width="stretch", hide_index=True, height=320)
        download_df(lk, "links_%s.csv" % project.safe(scen_name))
        net = p.net()
        try:
            from sumoapp import network as nw
            net = nw.read(os.path.join(p.scen_dir(scen_name), "net.net.xml"))
        except Exception:
            pass
        what = st.radio("Map", ["V/C", "Speed (km/h)", "Speed change vs base (km/h)", "Volume change vs base (veh/h)"],
                        horizontal=True)
        Sl = S["links"].set_index("edge")
        Bl = B["links"].set_index("edge")
        vals = {}
        for e in Sl.index:
            v = {}
            if what == "V/C":
                v["value"] = round(float(Sl.at[e, "v_c"]), 2) if pd.notna(Sl.at[e, "v_c"]) else None
                f = lambda x: ramp(x, 0.3, 1.1)
            elif what.startswith("Speed ("):
                v["value"] = round(float(Sl.at[e, "speed_kmh"]), 1) if pd.notna(Sl.at[e, "speed_kmh"]) else None
                f = lambda x: ramp(x, 5, 45, reverse=True)
            elif what.startswith("Speed change"):
                v["value"] = round(float(Sl.at[e, "speed_kmh"] - Bl.at[e, "speed_kmh"]), 1) if e in Bl.index and pd.notna(Sl.at[e, "speed_kmh"]) and pd.notna(Bl.at[e, "speed_kmh"]) else None
                f = lambda x: ramp(x, -15, 15, reverse=True)
            else:
                v["value"] = round(float(Sl.at[e, "volume_vph"] - Bl.at[e, "volume_vph"])) if e in Bl.index else None
                f = lambda x: ramp(x, -500, 500)
            vals[e] = v
        J = p.cfg.get("junctions", {})
        pts = [{"lat": v["lat"], "lon": v["lon"], "label": k, "color": "black", "r": 5} for k, v in J.items()]
        net_map(net, values=vals, color_by=("value", f), key="resmap", points=pts,
                legend="Green = good, red = poor. Grey = no traffic or no value.")
    with tabs[3]:
        for nm_, R in ((base_name, B), (scen_name, S)):
            fs = R.get("fit_stats") or {}
            if fs:
                st.write("**%s**: %d of %d movements with GEH < 5 (%.0f %%) after simulation."
                         % (nm_, fs.get("geh_lt5", 0), fs.get("movements", 0), fs.get("geh_lt5_pct", 0)))
            if same:
                break
        mv = B.get("movements")
        if mv is not None and len(mv):
            fig = px.scatter(mv, x="observed_vph", y="model_vph", color="junction", hover_data=["movement", "GEH"],
                             title="%s: counted vs simulated flow per movement (veh/h)" % base_name)
            mx = float(max(mv.observed_vph.max(), mv.model_vph.max(), 1))
            fig.add_trace(go.Scatter(x=[0, mx], y=[0, mx], mode="lines", line=dict(dash="dot", color="grey"), showlegend=False))
            st.plotly_chart(fig, width="stretch")
            st.dataframe(results.round_df(mv.sort_values("GEH", ascending=False)), width="stretch", hide_index=True)
    with tabs[4]:
        for name, title in (("fixed_routes", "Fixed routes"), ("extra_demand", "Extra demand (development / event trips)")):
            st.subheader(title)
            t = S.get(name)
            if t is not None and len(t):
                st.dataframe(results.round_df(t), width="stretch", hide_index=True)
            else:
                st.caption("None in %s." % scen_name)
    with tabs[5]:
        tl = B["timeline"].assign(scenario=base_name)
        if not same:
            tl = pd.concat([tl, S["timeline"].assign(scenario=scen_name)])
        tl = tl.copy()
        tl["clock"] = (tl.time / 60).map(hhmm)
        tl.loc[tl.running <= 0, "mean_speed_kmh"] = None
        for y, title in (("running", "Vehicles in the network"), ("waiting", "Vehicles waiting to enter"),
                         ("mean_speed_kmh", "Mean speed (km/h)")):
            st.plotly_chart(px.line(tl, x="clock", y=y, color="scenario", title=title), width="stretch")
    with tabs[6]:
        shown = False
        for nm_, R in ((base_name, B), (scen_name, S)):
            t = R.get("police")
            if t is not None and len(t):
                st.subheader(nm_)
                st.caption("How the officer served each stage in the analysis period (mean over seeds).")
                st.dataframe(results.round_df(t), width="stretch", hide_index=True)
                shown = True
            if same:
                break
        if not shown:
            st.caption("No police-controlled signals in these runs. Set them in step 2 (Signals) or in a scenario.")
    with tabs[7]:
        recording_tab(p, avail, scen_name)


def recording_tab(p, avail, default):
    from sumoapp import recording
    st.caption("Makes a frame-by-frame recording (PNG pictures in a zip, plus an MP4 video) of part of a run. The app "
               "re-simulates the chosen window from a state saved during the run (seed 1), so the main results are "
               "not touched. Keep windows short: a 10-minute window at 1 frame per second is 600 pictures.")
    c1, c2, c3 = st.columns(3)
    name = c1.selectbox("Scenario", avail, index=avail.index(default) if default in avail else 0, key="rec_scen")
    rd = p.run_dir(name, 1)
    states = run.saved_states(rd)
    if not states:
        st.info("This run has no saved states. Runs made with this version save one every 15 minutes; run the scenario again.")
        return
    t0 = c2.selectbox("Start at", list(states), format_func=lambda t: hhmm(t / 60), key="rec_t0")
    dur = c3.number_input("Length (minutes)", 1, 30, 5, key="rec_dur")
    d1, d2, d3 = st.columns(3)
    step = d1.selectbox("Frame every (simulated seconds)", [0.5, 1.0, 2.0, 5.0], index=1, key="rec_step")
    fps = d2.number_input("Video frames per second", 1, 60, 10, key="rec_fps",
                          help="With 1 frame per simulated second, 10 fps plays at 10 times real speed.")
    size = d3.selectbox("Picture size", ["1280x720", "1920x1080", "960x540"], key="rec_size")
    e1, e2, e3 = st.columns(3)
    J = p.cfg.get("junctions", {})
    area_opts = ["Whole network"] + ["Around %s" % j for j in J] + (["Around the last map click"] if st.session_state.get("last_click") else [])
    area = e1.selectbox("Area", area_opts, key="rec_area")
    rad = e2.number_input("Radius around the point (m)", 50, 3000, 250, key="rec_rad")
    bg = e3.selectbox("Background", ["network", "satellite", "map"], key="rec_bg",
                      format_func={"network": "Roads only", "satellite": "Satellite", "map": "Street map"}.get)
    colour = st.radio("Colour vehicles by", ["class", "speed"], horizontal=True, key="rec_col")
    nframes = int(dur * 60 / step)
    st.write("%d frames, about %.0f s of video." % (nframes, nframes / fps))
    if nframes > 2000:
        st.warning("That is a lot of pictures for the free cloud; the app makes the first 2,000.")
    if st.button("Make recording", type="primary"):
        bbox = None
        if area != "Whole network":
            if area.startswith("Around the last"):
                lat, lon = st.session_state["last_click"]
            else:
                jd = J[area[len("Around "):]]
                lat, lon = jd["lat"], jd["lon"]
            import math as _m
            dlat = rad / 110540.0
            dlon = rad / (111320.0 * _m.cos(_m.radians(lat)))
            bbox = (lat - dlat, lon - dlon, lat + dlat, lon + dlon)
        rec_dir = p.path("recordings", project.safe(name) + "_%d" % int(t0))
        import shutil as _sh
        if os.path.isdir(rec_dir):
            _sh.rmtree(rec_dir)
        bar = st.progress(0.0, text="Re-simulating the window")
        try:
            ro = p.cfg["run"]
            scen = p.scenario(name) or {}
            opts = {k: ro[k] for k in ("step_length", "lateral_resolution", "time_to_teleport")}
            opts["rerouting"] = ro.get("rerouting", 0.0) if scen.get("rerouting") in (None, "") else scen["rerouting"]
            fcd = run.record(p.scen_dir(name), rd, rec_dir, float(t0), dur * 60.0, float(step), opts, bbox_latlon=bbox)
            bar.progress(0.15, text="Drawing frames")
            from sumoapp import network as nw
            net = nw.read(os.path.join(p.scen_dir(name), "net.net.xml"))
            w, h = [int(x) for x in size.split("x")]
            paths = recording.render(fcd, net, os.path.join(rec_dir, "frames"), p.class_table(), bbox_latlon=bbox,
                                     size=(w, h), colour_by=colour, background=bg,
                                     title="%s  |  %s" % (p.cfg["name"], name),
                                     tls_path=os.path.join(rec_dir, "tls_states.xml"),
                                     progress=lambda f: bar.progress(0.15 + 0.7 * f, text="Drawing frames"))
            bar.progress(0.88, text="Making the video and the zip")
            mp4 = recording.make_mp4(os.path.join(rec_dir, "frames"), os.path.join(rec_dir, "recording.mp4"), fps=int(fps))
            readme = ("SUMO Studio recording\nProject: %s\nScenario: %s (seed 1)\nWindow: %s for %d min, one frame every %s s\n"
                      "Frames are numbered in time order (frame_00000.png ...). To make a video yourself: import the "
                      "pictures as an image sequence in Clipchamp, PowerPoint or any video editor, or run\n"
                      "ffmpeg -framerate %d -i frames/frame_%%05d.png -pix_fmt yuv420p video.mp4\n"
                      % (p.cfg["name"], name, hhmm(t0 / 60), dur, step, fps))
            recording.zip_frames(paths, os.path.join(rec_dir, "frames.zip"), readme)
            bar.progress(1.0, text="Done")
            st.session_state["rec_last"] = rec_dir
        except Exception as exc:
            st.error(str(exc))
    rec_dir = st.session_state.get("rec_last")
    if rec_dir and os.path.isdir(rec_dir):
        frames = sorted(f for f in os.listdir(os.path.join(rec_dir, "frames")) if f.endswith(".png"))
        if frames:
            st.image(os.path.join(rec_dir, "frames", frames[len(frames) // 2]), caption="Middle frame")
        if os.path.exists(os.path.join(rec_dir, "recording.mp4")):
            st.video(os.path.join(rec_dir, "recording.mp4"))
            with open(os.path.join(rec_dir, "recording.mp4"), "rb") as fh:
                st.download_button("Download video (MP4)", fh.read(), file_name=os.path.basename(rec_dir) + ".mp4")
        if os.path.exists(os.path.join(rec_dir, "frames.zip")):
            with open(os.path.join(rec_dir, "frames.zip"), "rb") as fh:
                st.download_button("Download frames (zip of PNG pictures)", fh.read(),
                                   file_name=os.path.basename(rec_dir) + "_frames.zip", mime="application/zip")
        if bg != "network" and frames:
            st.caption("If the background is plain grey, the map tiles could not be downloaded; the roads are drawn instead.")


# =============================================================================== main
def main():
    step = sidebar()
    {"1 Project": page_project, "2 Network": page_network, "3 Demand": page_demand, "4 Scenarios": page_scenarios,
     "5 Run": page_run, "6 Results": page_results}[step]()


main()
