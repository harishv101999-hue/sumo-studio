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


def net_edit(p):
    net = p.net()
    st.caption("Hover a road to see its edge id. Base network edits apply to every scenario; scenario-only changes "
               "are made in step 4.")
    view = st.radio("Colour by", ["Lanes", "Speed limit"], horizontal=True)
    if view == "Lanes":
        cb = ("lanes", lambda v: ramp(v, 1, 4, reverse=True))
    else:
        cb = ("speed_kmh", lambda v: ramp(v, 20, 80, reverse=True))
    out = net_map(net, color_by=cb, key="edit_map")
    if out and out.get("last_clicked"):
        lc = out["last_clicked"]
        near = network.nearest_nodes(net, lc["lat"], lc["lng"], 60)[:5]
        st.caption("Clicked %.6f, %.6f. Nearest nodes: %s" % (lc["lat"], lc["lng"], ", ".join("%s (%.0f m)" % (n, d) for d, n in near)))
        st.session_state["last_click"] = (lc["lat"], lc["lng"])

    st.subheader("Roads")
    et = network.edge_table(net)
    et["closed"] = False
    q = st.text_input("Filter by name or edge id", "")
    show = et[et.edge.str.contains(q, case=False, regex=False) | et.name.str.contains(q, case=False, regex=False)] if q else et
    ed = st.data_editor(show, width="stretch", height=300, key="edge_ed",
                        disabled=["edge", "name", "from", "to", "type", "length_m", "lane_width_m", "priority"],
                        column_config={"closed": st.column_config.CheckboxColumn("close road")})
    if st.button("Apply road changes"):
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

    with st.expander("Add a new link"):
        add_link_form(p, net, "base")
    with st.expander("Junction control (signal, priority, all-way stop)"):
        nt = network.node_table(net)
        nt = nt[(nt["in"] > 1) | (nt["out"] > 1)]
        c1, c2 = st.columns(2)
        sel = c1.multiselect("Junction nodes", list(nt.node), help="Click the map to see the nearest node ids.")
        typ = c2.selectbox("Control", ["traffic_light", "priority", "right_before_left", "allway_stop", "priority_stop"])
        if st.button("Set control") and sel:
            for n in sel:
                p.cfg["base_edits"].append({"kind": "node_type", "node": n, "value": typ})
            _save_base_edits(p, len(sel))
    st.subheader("Base network edits")
    be = p.cfg.get("base_edits", [])
    if be:
        df = pd.DataFrame(be)
        st.dataframe(df, width="stretch")
        c1, c2 = st.columns(2)
        drop = c1.multiselect("Remove edits (row numbers)", list(range(len(be))))
        if c1.button("Remove selected edits") and drop:
            p.cfg["base_edits"] = [e for i, e in enumerate(be) if i not in drop]
            _save_base_edits(p, 0)
    else:
        st.caption("No edits yet.")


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


def tls_editor(p, net, store, key):
    """Edit signal phases; store = dict tls id -> {"phases": [...]}"""
    progs = network.tls_programs(net)
    if not progs:
        st.info("No signals in this network. Set junction control to traffic_light first (View and edit).")
        return False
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


def net_signals(p):
    st.caption("Base timings apply to every scenario. Scenario timings are set in step 4.")
    tls_editor(p, p.net(), p.cfg.setdefault("base_tls", {}), "base")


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
    with st.expander("Signal timing", expanded=t == "signals"):
        tls_editor(p, net, s.setdefault("tls", {}), "scen_" + sel)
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
    tabs = st.tabs(["Network", "Junctions", "Links and map", "Calibration (GEH)", "Fixed routes and extra demand", "Over time"])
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


# =============================================================================== main
def main():
    step = sidebar()
    {"1 Project": page_project, "2 Network": page_network, "3 Demand": page_demand, "4 Scenarios": page_scenarios,
     "5 Run": page_run, "6 Results": page_results}[step]()


main()
