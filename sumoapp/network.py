"""Build, inspect and edit SUMO networks.

Sources: OpenStreetMap for a drawn area (Overpass API), GIS line layers from QGIS
(GeoPackage, Shapefile zip, GeoJSON), or an existing .net.xml.
Edits (lanes, speed, closures, new links, junction type) are applied as netconvert patch
files on top of a .net.xml, so the same edit list can be replayed for every scenario.
Signal timing edits are written as SUMO additional tlLogic programs (see signal_programs).
"""
import json
import math
import os
import shutil
import tempfile
import zipfile
from xml.sax.saxutils import quoteattr

import requests

from . import env

OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
TILE_KM = 2.5  # areas wider than this are downloaded in tiles, so each request stays small

ROAD_LEVELS = {
    "Main roads (motorway to tertiary)": "motorway|trunk|primary|secondary|tertiary|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link",
    "Main + local roads (adds residential, unclassified)": "motorway|trunk|primary|secondary|tertiary|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link|unclassified|residential|living_street",
    "All drivable roads (adds service roads)": "motorway|trunk|primary|secondary|tertiary|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link|unclassified|residential|living_street|service",
}

# Common netconvert options. India drives on the left.
def base_options(lefthand=True, patch=False):
    opts = ["--output.street-names", "true", "--output.original-names", "true",
            "--junctions.corner-detail", "5", "--tls.default-type", "static"]
    if patch:  # keep the coordinates of the loaded network
        opts += ["--offset.disable-normalization", "true"]
    if lefthand:
        opts += ["--lefthand", "true"]
    return opts


def osm_options(join_dist=15, guess_signals=True):
    return ["--geometry.remove", "true", "--roundabouts.guess", "true", "--ramps.guess", "true",
            "--junctions.join", "true", "--junctions.join-dist", str(join_dist),
            "--tls.guess-signals", "true" if guess_signals else "false", "--tls.discard-simple", "true",
            "--tls.join", "true", "--edges.join", "true", "--remove-edges.isolated", "true",
            "--keep-edges.by-vclass", "passenger,motorcycle,bus,truck", "--osm.turn-lanes", "true",
            "--osm.bike-access", "false", "--osm.sidewalks", "false"]


# --------------------------------------------------------------------------- OSM
def _overpass(query, timeout, log_lines):
    """Try every Overpass server, twice, with a short pause. Returns (content, url)."""
    import time
    for attempt in range(2):
        for url in OVERPASS_URLS:
            try:
                r = requests.post(url, data={"data": query}, timeout=timeout + 30,
                                  headers={"User-Agent": "sumo-studio/1.1"})
                if r.status_code == 200 and b"<osm" in r.content[:500]:
                    return r.content, url
                log_lines.append("%s answered %s" % (url.split("/")[2], r.status_code))
            except requests.RequestException as exc:
                log_lines.append("%s: %s" % (url.split("/")[2], type(exc).__name__))
        time.sleep(5 + 10 * attempt)
    raise RuntimeError("Could not download OpenStreetMap data. All map servers were busy (%s). "
                       "Try again in a few minutes, choose main roads only, draw a smaller area, "
                       "or upload an .osm file instead." % "; ".join(log_lines[-4:]))


def _tiles(bounds, tile_km=TILE_KM):
    import math
    s, w, n, e = bounds
    dlat = tile_km / 110.5
    dlon = tile_km / (111.3 * max(math.cos(math.radians((s + n) / 2)), 0.1))
    ny, nx = max(1, math.ceil((n - s) / dlat)), max(1, math.ceil((e - w) / dlon))
    hy, hx = (n - s) / ny, (e - w) / nx
    return [(s + i * hy, w + j * hx, s + (i + 1) * hy, w + (j + 1) * hx) for i in range(ny) for j in range(nx)]


def fetch_osm(bounds, out_path, levels_regex, polygon=None, timeout=180, progress=None):
    """Download OSM roads for bounds=(south, west, north, east), optionally clipped to a polygon
    [(lat, lon), ...]. Large areas are fetched as tiles. Returns a list of .osm files and the server used."""
    tiles = _tiles(bounds)
    if polygon and len(tiles) == 1:
        poly = " ".join("%.6f %.6f" % (lat, lon) for lat, lon in polygon)
        areas = ['(poly:"%s")' % poly]
    else:
        areas = ["(%.6f,%.6f,%.6f,%.6f)" % t for t in tiles]
    files, used, log_lines = [], set(), []
    for i, area in enumerate(areas):
        q = ('[out:xml][timeout:%d];(way["highway"~"^(%s)$"]%s;);(._;>;);out body;'
             % (timeout, levels_regex, area))
        content, url = _overpass(q, timeout, log_lines)
        path = out_path if len(areas) == 1 else out_path.replace(".osm", "_%02d.osm" % i)
        with open(path, "wb") as fh:
            fh.write(content)
        files.append(path)
        used.add(url.split("/")[2])
        if progress:
            progress((i + 1) / len(areas))
    return files, ", ".join(sorted(used))


def build_from_osm(osm_path, out_net, bounds=None, lefthand=True, join_dist=15, guess_signals=True, log=None,
                   india_speeds=True, polygon=None):
    """osm_path may be one path or a list of tile files."""
    if isinstance(osm_path, (list, tuple)):
        osm_path = ",".join(osm_path)
    types = [env.tool("..", "data", "typemap", "osmNetconvert.typ.xml")]
    if india_speeds:
        types.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "india_urban.typ.xml"))
    types = [t for t in types if os.path.exists(t)]
    cmd = [env.binary("netconvert"), "--osm-files", osm_path, "-o", out_net]
    if types:
        cmd += ["--type-files", ",".join(types)]
    if polygon and len(polygon) >= 3:
        cmd += ["--keep-edges.in-geo-boundary", ",".join("%.6f,%.6f" % (lon, lat) for lat, lon in polygon)]
    elif bounds:
        s, w, n, e = bounds
        cmd += ["--keep-edges.in-geo-boundary", "%.6f,%.6f,%.6f,%.6f" % (w, s, e, n)]
    cmd += osm_options(join_dist, guess_signals) + base_options(lefthand) + ["--ignore-errors", "true"]
    code, out = env.run(cmd, log=log)
    if code != 0 or not os.path.exists(out_net):
        raise RuntimeError("netconvert failed:\n" + _errors(out))
    return _warnings(out)


# --------------------------------------------------------------------------- GIS (QGIS)
GIS_FIELDS = ["name", "lanes", "speed_kmh", "oneway", "width", "type", "id"]


def read_gis(upload_name, data):
    """Read a QGIS layer from bytes. Returns a GeoDataFrame in WGS84 (lines only)."""
    import geopandas as gpd
    tmp = tempfile.mkdtemp(prefix="gis_")
    path = os.path.join(tmp, os.path.basename(upload_name))
    with open(path, "wb") as fh:
        fh.write(data)
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            for m in z.infolist():
                nm = os.path.basename(m.filename)
                if not nm or m.is_dir() or ".." in m.filename:
                    continue
                with z.open(m) as src, open(os.path.join(tmp, nm), "wb") as dst:
                    shutil.copyfileobj(src, dst)
        cand = [f for f in os.listdir(tmp) if f.lower().endswith((".shp", ".gpkg", ".geojson", ".json"))]
        if not cand:
            raise ValueError("The zip has no .shp, .gpkg or .geojson file.")
        path = os.path.join(tmp, cand[0])
    gdf = gpd.read_file(path)
    if gdf.crs is None:
        raise ValueError("The layer has no coordinate system (CRS). Set one in QGIS and export again.")
    gdf = gdf.to_crs(4326)
    gdf = gdf[gdf.geometry.notna()]
    gdf = gdf.explode(index_parts=False)
    gdf = gdf[gdf.geometry.geom_type == "LineString"].reset_index(drop=True)
    if gdf.empty:
        raise ValueError("No line features found. The network layer must be lines.")
    return gdf


def _utm_crs(lon, lat):
    zone = int((lon + 180) // 6) + 1
    return "EPSG:%d" % ((32600 if lat >= 0 else 32700) + zone)


def build_from_gis(gdf, field_map, out_net, defaults, lefthand=True, split_at_crossings=True,
                   snap_m=1.0, log=None):
    """Write plain nodes/edges from line features and run netconvert.

    field_map: {app field: layer column or None} for GIS_FIELDS.
    defaults: {"lanes": 2, "speed_kmh": 40, "oneway": False}
    oneway values: yes/true/1 = drawn direction only, -1/reverse = against, else two-way.
    """
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    c = gdf.geometry.union_all().centroid
    crs = _utm_crs(c.x, c.y)
    g = gdf.to_crs(crs).copy()
    feats = []
    if split_at_crossings:
        # split lines where they cross or touch (QGIS layers are not always noded)
        merged = unary_union(list(g.geometry))
        pieces = list(merged.geoms) if hasattr(merged, "geoms") else [merged]
        tree_src = list(g.geometry)
        from shapely.strtree import STRtree
        tree = STRtree(tree_src)
        for p in pieces:
            mid = p.interpolate(0.5, normalized=True)
            idx = tree.query_nearest(mid)[0]
            feats.append((p, g.iloc[int(idx)]))
    else:
        feats = [(geom, row) for geom, (_, row) in zip(g.geometry, g.iterrows())]

    nodes = {}

    def node_for(x, y):
        key = (round(x / snap_m), round(y / snap_m))
        if key not in nodes:
            nodes[key] = ("n%d" % len(nodes), x, y)
        return nodes[key][0]

    def val(row, f, default=None):
        col = field_map.get(f)
        if not col or col not in row.index:
            return default
        v = row[col]
        try:
            import pandas as pd
            if pd.isna(v):
                return default
        except (TypeError, ValueError):
            pass
        return v

    edges = []
    for k, (geom, row) in enumerate(feats):
        if not isinstance(geom, LineString) or geom.length < 0.5:
            continue
        coords = list(geom.coords)
        a = node_for(*coords[0][:2])
        b = node_for(*coords[-1][:2])
        if a == b:
            continue
        lanes = int(float(val(row, "lanes", defaults.get("lanes", 2)) or defaults.get("lanes", 2)))
        speed = float(val(row, "speed_kmh", defaults.get("speed_kmh", 40)) or defaults.get("speed_kmh", 40))
        ow = str(val(row, "oneway", "yes" if defaults.get("oneway") else "no")).strip().lower()
        name = val(row, "name", "")
        width = val(row, "width", None)
        base_id = str(val(row, "id", "") or "g%d" % k).replace(" ", "_")
        shape = coords
        dirs = []
        if ow in ("yes", "true", "1", "y", "t", "f"):
            dirs = [(base_id, a, b, shape)]
        elif ow in ("-1", "reverse", "backward"):
            dirs = [(base_id, b, a, shape[::-1])]
        else:
            dirs = [(base_id, a, b, shape), ("-" + base_id, b, a, shape[::-1])]
        for eid, fa, fb, sh in dirs:
            edges.append(dict(id=eid, frm=fa, to=fb, lanes=max(1, lanes), speed=speed / 3.6, name=name or "",
                              width=width, shape=sh))
    # make ids unique
    seen = {}
    for e in edges:
        i = e["id"]
        if i in seen:
            seen[i] += 1
            e["id"] = "%s_%d" % (i, seen[i])
        else:
            seen[i] = 0
    tmp = tempfile.mkdtemp(prefix="plain_")
    nod = os.path.join(tmp, "g.nod.xml")
    edg = os.path.join(tmp, "g.edg.xml")
    from pyproj import Transformer
    tr = Transformer.from_crs(crs, 4326, always_xy=True)
    with open(nod, "w") as fh:
        fh.write("<nodes>\n")
        for _, (nid, x, y) in nodes.items():
            lon, lat = tr.transform(x, y)
            fh.write('  <node id="%s" x="%.7f" y="%.7f"/>\n' % (nid, lon, lat))
        fh.write("</nodes>\n")
    with open(edg, "w") as fh:
        fh.write("<edges>\n")
        for e in edges:
            sh = " ".join("%.7f,%.7f" % tr.transform(x, y) for x, y in [(p[0], p[1]) for p in e["shape"]])
            w = ""
            if e["width"] not in (None, ""):
                try:
                    w = ' width="%.2f"' % (float(e["width"]) / e["lanes"])
                except (TypeError, ValueError):
                    w = ""
            nm = (" name=%s" % quoteattr(str(e["name"]))) if str(e["name"] or "").strip() else ""
            fh.write('  <edge id=%s from="%s" to="%s" numLanes="%d" speed="%.2f"%s shape="%s"%s/>\n'
                     % (quoteattr(e["id"]), e["frm"], e["to"], e["lanes"], e["speed"], nm, sh, w))
        fh.write("</edges>\n")
    cmd = [env.binary("netconvert"), "-n", nod, "-e", edg, "-o", out_net, "--proj.utm", "true",
           "--geometry.remove", "false", "--junctions.join", "true", "--junctions.join-dist", "8",
           "--tls.guess", "false", "--remove-edges.isolated", "true"] + base_options(lefthand) + ["--ignore-errors", "true"]
    code, out = env.run(cmd, log=log)
    if code != 0 or not os.path.exists(out_net):
        raise RuntimeError("netconvert failed:\n" + _errors(out))
    return {"nodes": len(nodes), "edges": len(edges), "warnings": _warnings(out)}


# --------------------------------------------------------------------------- reading
def read(net_path, programs=True):
    import sumolib
    return sumolib.net.readNet(net_path, withPrograms=programs, withInternal=False)


def edge_table(net):
    rows = []
    for e in net.getEdges():
        if e.getFunction() == "internal":
            continue
        rows.append({"edge": e.getID(), "name": e.getName() or "", "from": e.getFromNode().getID(),
                     "to": e.getToNode().getID(), "type": e.getType() or "", "lanes": e.getLaneNumber(),
                     "speed_kmh": round(e.getSpeed() * 3.6, 1), "length_m": round(e.getLength(), 1),
                     "lane_width_m": round(e.getLanes()[0].getWidth(), 2) if e.getLanes() else 3.2,
                     "priority": e.getPriority()})
    import pandas as pd
    return pd.DataFrame(rows)


def node_table(net):
    import pandas as pd
    rows = []
    for n in net.getNodes():
        x, y = n.getCoord()
        lon, lat = net.convertXY2LonLat(x, y)
        rows.append({"node": n.getID(), "type": n.getType(), "lat": round(lat, 6), "lon": round(lon, 6),
                     "in": len(n.getIncoming()), "out": len(n.getOutgoing())})
    return pd.DataFrame(rows)


def edge_lonlat(net, e):
    return [net.convertXY2LonLat(x, y) for x, y in e.getShape()]


def geojson(net, values=None, closed=None):
    """GeoJSON of edges. values: {edge id: {prop: value}} added to properties."""
    feats = []
    for e in net.getEdges():
        if e.getFunction() == "internal":
            continue
        props = {"edge": e.getID(), "name": e.getName() or "", "lanes": e.getLaneNumber(),
                 "speed_kmh": round(e.getSpeed() * 3.6), "from": e.getFromNode().getID(),
                 "to": e.getToNode().getID()}
        if values and e.getID() in values:
            props.update(values[e.getID()])
        feats.append({"type": "Feature", "properties": props,
                      "geometry": {"type": "LineString", "coordinates": [list(p) for p in edge_lonlat(net, e)]}})
    return {"type": "FeatureCollection", "features": feats}


def bounds_latlon(net):
    xmin, ymin, xmax, ymax = net.getBoundary()
    lon0, lat0 = net.convertXY2LonLat(xmin, ymin)
    lon1, lat1 = net.convertXY2LonLat(xmax, ymax)
    return (lat0, lon0, lat1, lon1)


def tls_programs(net):
    """{tls id: {"links": n, "phases": [(duration, state, name)], "nodes": [...]}}"""
    out = {}
    for t in net.getTrafficLights():
        progs = t.getPrograms()
        if not progs:
            continue
        pid, prog = sorted(progs.items())[0]
        phases = [(float(p.duration), p.state, getattr(p, "name", "") or "") for p in prog.getPhases()]
        n = len(phases[0][1]) if phases else 0
        out[t.getID()] = {"programID": pid, "links": n, "phases": phases,
                          "nodes": sorted({lk[0][0].getEdge().getToNode().getID() for lk in t.getLinks().values()}),
                          "offset": float(prog.getOffset() or 0)}
    return out


def tls_link_edges(net, tls_id):
    """link index -> (from edge, to edge, direction)"""
    t = net.getTLS(tls_id)
    res = {}
    for idx, lst in t.getLinks().items():
        fl, tl, _ = lst[0]
        con = [c for c in fl.getEdge().getConnections(tl.getEdge())]
        res[idx] = (fl.getEdge().getID(), tl.getEdge().getID(), con[0].getDirection() if con else "")
    return res


# --------------------------------------------------------------------------- edits
EDIT_KINDS = ["lanes", "speed", "width", "node_shape", "clean_junction", "junction_turns", "close", "add_link", "node_type",
              "move_node", "edge_shape", "join_nodes", "split_edge", "patch", "break_junction", "join_all", "batch"]


def _apply_patch(src_net, edits, out_net, lefthand=True, log=None):
    """Apply a list of edit dicts to src_net and write out_net.

    {"kind": "lanes", "edge": id, "value": n}
    {"kind": "speed", "edge": id, "value": km/h}
    {"kind": "width", "edge": id, "value": metres}      (width of every lane of the edge)
    {"kind": "node_shape", "node": id, "points": [[lat, lon], ...]}  (custom junction shape; [] = automatic)
    {"kind": "close", "edge": id}                       (edge removed; also "both": True removes the reverse)
    {"kind": "add_link", "id": id, "from": node, "to": node, "lanes": n, "speed": km/h,
         "two_way": bool, "name": str, "from_latlon": [lat, lon] (new node), "to_latlon": [...]}
    {"kind": "node_type", "node": id, "value": "traffic_light" | "priority" | "allway_stop" | ...}
    {"kind": "move_node", "node": id, "lat": .., "lon": ..}
    {"kind": "edge_shape", "edge": id, "points": [[lat, lon], ...] (bend points between the end nodes),
         "both": True also reshapes the opposite direction}
    {"kind": "join_nodes", "nodes": [id, id, ...]}      (one junction from several nodes)
    {"kind": "split_edge", "edge": id, "lat": .., "lon": .., "node": new node id, "both": True}
    """
    if not edits:
        shutil.copy(src_net, out_net)
        return []
    net = read(src_net, programs=False)
    tmp = tempfile.mkdtemp(prefix="patch_")
    nod_l, edg_l, del_l = [], [], []
    join_warn = []
    moved = {}
    for ed in edits:
        if ed.get("kind") == "move_node" and net.hasNode(ed["node"]):
            moved[ed["node"]] = net.convertLonLat2XY(float(ed["lon"]), float(ed["lat"]))

    def node_xy(nid):
        return moved.get(nid) or net.getNode(nid).getCoord()

    def reverse_of(e):
        for o in e.getToNode().getOutgoing():
            if o.getToNode() == e.getFromNode():
                return o
        return None
    for ed in edits:
        k = ed.get("kind")
        if k == "move_node" and ed["node"] in moved:
            x, y = moved[ed["node"]]
            nod_l.append('<node id=%s x="%.2f" y="%.2f"/>' % (quoteattr(ed["node"]), x, y))
    for ed in edits:
        k = ed.get("kind")
        if k == "lanes" and net.hasEdge(ed["edge"]):
            edg_l.append('<edge id=%s numLanes="%d"/>' % (quoteattr(ed["edge"]), int(ed["value"])))
        elif k == "speed" and net.hasEdge(ed["edge"]):
            edg_l.append('<edge id=%s speed="%.3f"/>' % (quoteattr(ed["edge"]), float(ed["value"]) / 3.6))
        elif k == "close":
            ids = [ed["edge"]]
            if ed.get("both") and net.hasEdge(ed["edge"]):
                e = net.getEdge(ed["edge"])
                for o in e.getToNode().getOutgoing():
                    if o.getToNode() == e.getFromNode():
                        ids.append(o.getID())
            for i in ids:
                if net.hasEdge(i):
                    del_l.append('<delete id=%s/>' % quoteattr(i))
        elif k == "width" and net.hasEdge(ed["edge"]):
            edg_l.append('<edge id=%s width="%.2f"/>' % (quoteattr(ed["edge"]), float(ed["value"])))
        elif k == "node_shape" and net.hasNode(ed["node"]):
            pts = [net.convertLonLat2XY(float(b), float(a)) for a, b in ed.get("points") or []]
            shp = " ".join("%.2f,%.2f" % (x, y) for x, y in pts) if len(pts) >= 3 else ""
            nod_l.append('<node id=%s shape="%s"/>' % (quoteattr(ed["node"]), shp))
        elif k == "node_type" and net.hasNode(ed["node"]):
            nod_l.append('<node id=%s type="%s"/>' % (quoteattr(ed["node"]), ed["value"]))
        elif k == "add_link":
            ends = []
            for side in ("from", "to"):
                nid = ed.get(side)
                ll = ed.get(side + "_latlon")
                if ll and (not nid or not net.hasNode(nid)):
                    nid = nid or "%s_%s" % (ed["id"], side)
                    x, y = net.convertLonLat2XY(float(ll[1]), float(ll[0]))
                    nod_l.append('<node id=%s x="%.2f" y="%.2f" type="priority"/>' % (quoteattr(nid), x, y))
                ends.append(nid)
            lanes = int(ed.get("lanes", 2))
            sp = float(ed.get("speed", 40)) / 3.6
            nm = (" name=%s" % quoteattr(ed["name"])) if ed.get("name") else ""
            edg_l.append('<edge id=%s from=%s to=%s numLanes="%d" speed="%.3f" priority="%d"%s/>'
                         % (quoteattr(ed["id"]), quoteattr(ends[0]), quoteattr(ends[1]), lanes, sp,
                            int(ed.get("priority", 7)), nm))
            if ed.get("two_way", True):
                edg_l.append('<edge id=%s from=%s to=%s numLanes="%d" speed="%.3f" priority="%d"%s/>'
                             % (quoteattr("-" + ed["id"]), quoteattr(ends[1]), quoteattr(ends[0]), lanes, sp,
                                int(ed.get("priority", 7)), nm))
    # widened edges: connect the added lanes like the old median-side lane (netconvert keeps the old
    # connections of a loaded network, so new lanes would otherwise be unconnected)
    con_l = []
    for ed in edits:
        if ed.get("kind") != "lanes" or not net.hasEdge(ed["edge"]):
            continue
        e = net.getEdge(ed["edge"])
        old, new = e.getLaneNumber(), int(ed["value"])
        if new <= old:
            continue
        top = old - 1
        for inc in e.getIncoming():
            for c in inc.getConnections(e):
                if c.getToLane().getIndex() == top:
                    for k in range(old, new):
                        con_l.append('<connection from=%s to=%s fromLane="%d" toLane="%d"/>'
                                     % (quoteattr(inc.getID()), quoteattr(e.getID()), c.getFromLane().getIndex(), k))
        for out in e.getOutgoing():
            for c in e.getConnections(out):
                if c.getFromLane().getIndex() == top:
                    for k in range(old, new):
                        con_l.append('<connection from=%s to=%s fromLane="%d" toLane="%d"/>'
                                     % (quoteattr(e.getID()), quoteattr(out.getID()), k, c.getToLane().getIndex()))
    # new links: connect the existing roads that arrive at their start node. netconvert keeps the
    # loaded connections, so lanes are given explicitly: straight lane to lane, a turn to the kerb
    # side from the kerb lane, a turn to the median side from the median lane.
    for ed in edits:
        if ed.get("kind") != "add_link":
            continue
        n_new = int(ed.get("lanes", 2))
        pairs = [(ed["id"], ed.get("from"), ed.get("to"), ed.get("to_latlon"))]
        if ed.get("two_way", True):
            pairs.append(("-" + ed["id"], ed.get("to"), ed.get("from"), ed.get("from_latlon")))
        for eid, fn, tn, tll in pairs:
            if not fn or not net.hasNode(fn):
                continue
            fx, fy = net.getNode(fn).getCoord()
            if tn and net.hasNode(tn):
                tx, ty = net.getNode(tn).getCoord()
            elif tll:
                tx, ty = net.convertLonLat2XY(float(tll[1]), float(tll[0]))
            else:
                continue
            for inc in net.getNode(fn).getIncoming():
                if inc.getFunction() == "internal" or (tn and inc.getFromNode().getID() == tn):
                    continue
                sh = inc.getShape()
                (ax, ay), (bx, by) = sh[-2], sh[-1]
                dx1, dy1, dx2, dy2 = bx - ax, by - ay, tx - fx, ty - fy
                ang = math.degrees(math.atan2(dx1 * dy2 - dy1 * dx2, dx1 * dx2 + dy1 * dy2))
                if abs(ang) > 160:
                    continue   # U-turn
                n_in = inc.getLaneNumber()
                kerb_turn = (ang > 0) == bool(lefthand)
                if abs(ang) < 45:
                    lanes_ = [(k, min(k, n_new - 1)) for k in range(n_in)]
                elif kerb_turn:
                    lanes_ = [(0, 0)]
                else:
                    lanes_ = [(n_in - 1, n_new - 1)]
                for a, b in lanes_:
                    con_l.append('<connection from=%s to=%s fromLane="%d" toLane="%d"/>'
                                 % (quoteattr(inc.getID()), quoteattr(eid), a, b))
    nod = os.path.join(tmp, "p.nod.xml")
    edg = os.path.join(tmp, "p.edg.xml")
    con = os.path.join(tmp, "p.con.xml")
    with open(nod, "w") as fh:
        fh.write("<nodes>\n" + "\n".join(nod_l) + "\n</nodes>\n")
    with open(edg, "w") as fh:
        fh.write("<edges>\n" + "\n".join(edg_l + del_l) + "\n</edges>\n")
    with open(con, "w") as fh:
        fh.write("<connections>\n" + "\n".join(sorted(set(con_l))) + "\n</connections>\n")
    cmd = [env.binary("netconvert"), "-s", src_net, "-n", nod, "-e", edg, "-x", con, "-o", out_net] + \
        base_options(lefthand, patch=True) + ["--ignore-errors", "true"]
    code, out = env.run(cmd, log=log)
    if code != 0 or not os.path.exists(out_net):
        raise RuntimeError("netconvert failed while applying edits:\n" + _errors(out))
    return join_warn + _warnings(out)


GEOMETRY_KINDS = ("edge_shape", "split_edge", "join_nodes", "clean_junction", "junction_turns", "break_junction",
                  "join_all")
# edits after which node and road ids can change, so they end a run of edits applied together
ID_CHANGING = ("join_nodes", "clean_junction", "break_junction", "join_all")


def _apply_raw_patch(src_net, ed, out_net, lefthand=True, log=None):
    """{"kind": "patch", "files": {"nod": xml, "edg": xml, "con": xml, "tll": xml}} from the network editor,
    in the network's own x/y coordinates, applied with netconvert -s."""
    tmp = tempfile.mkdtemp(prefix="nspatch_")
    cmd = [env.binary("netconvert"), "-s", src_net]
    for k, opt in (("nod", "-n"), ("edg", "-e"), ("con", "-x"), ("tll", "-i")):
        txt = (ed.get("files") or {}).get(k)
        if txt and txt.strip():
            f = os.path.join(tmp, "patch.%s.xml" % k)
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(txt)
            cmd += [opt, f]
    if len(cmd) == 3:
        if os.path.abspath(src_net) != os.path.abspath(out_net):
            shutil.copyfile(src_net, out_net)
        return []
    cmd += ["-o", out_net] + base_options(lefthand, patch=True)
    code, out = env.run(cmd, log=log)
    if code != 0 or not os.path.exists(out_net):
        raise RuntimeError("netconvert could not apply the editor's changes:\n" + _errors(out))
    return _warnings(out)


def apply_edits(src_net, edits, out_net, lefthand=True, log=None):
    """Apply a list of edit dicts to src_net and write out_net.

    {"kind": "lanes", "edge": id, "value": n}
    {"kind": "speed", "edge": id, "value": km/h}
    {"kind": "close", "edge": id}                       (edge removed; also "both": True removes the reverse)
    {"kind": "add_link", "id": id, "from": node, "to": node, "lanes": n, "speed": km/h,
         "two_way": bool, "name": str, "from_latlon": [lat, lon] (new node), "to_latlon": [...]}
    {"kind": "node_type", "node": id, "value": "traffic_light" | "priority" | "allway_stop" | ...}
    {"kind": "move_node", "node": id, "lat": .., "lon": ..}
    {"kind": "join_nodes", "nodes": [id, id, ...]}      (one junction from several nodes)
    {"kind": "edge_shape", "edge": id, "points": [[lat, lon], ...] (bend points between the end nodes),
         "both": True also reshapes the opposite direction}
    {"kind": "split_edge", "edge": id, "lat": .., "lon": .., "node": new node id, "both": True}
    Road and node edits go through a netconvert patch of the loaded network; shape and split edits
    through a plain-XML round trip, because netconvert cannot patch those.
    """
    edits = list(edits or [])
    if not any(e.get("kind") in GEOMETRY_KINDS or e.get("kind") in ("patch", "batch") for e in edits):
        return _apply_patch(src_net, edits, out_net, lefthand, log)
    # edits run in the order they were made: runs of road/node edits as one patch, runs of shape edits as one
    # plain-XML round trip; a merge ends a run, because it changes node and road ids for the edits after it
    steps, cur, cur_geo = [], [], None
    for e in edits:
        if e.get("kind") == "patch":   # the network editor's own patch files: a step of their own
            if cur:
                steps.append((cur_geo, cur))
                cur = []
            steps.append(("raw", [e]))
            continue
        if e.get("kind") == "batch":   # everything from one Apply in the network editor: its patch files, then
            if cur:                    # its break / merge actions together in one plain-XML round trip (they all
                steps.append((cur_geo, cur))   # name junctions of the network the editor showed)
                cur = []
            if any((e.get("files") or {}).values()):
                steps.append(("raw", [e]))
            acts = [a for a in e.get("actions") or [] if a.get("kind") in ("break_junction", "join_nodes", "clean_junction", "join_all")]
            if acts:
                steps.append((True, acts))
            continue
        g = e.get("kind") in GEOMETRY_KINDS
        if cur and g != cur_geo:
            steps.append((cur_geo, cur))
            cur = []
        cur.append(e)
        cur_geo = g
        if e.get("kind") in ID_CHANGING:
            steps.append((cur_geo, cur))
            cur = []
    if cur:
        steps.append((cur_geo, cur))
    tmp = tempfile.mkdtemp(prefix="geo_")
    w, src = [], src_net
    for i, (g, ch) in enumerate(steps):
        dst = out_net if i == len(steps) - 1 else os.path.join(tmp, "stage%d.net.xml" % (i + 1))
        if g == "raw":
            w += _apply_raw_patch(src, ch[0], dst, lefthand, log)
        else:
            w += (_apply_geometry if g else _apply_patch)(src, ch, dst, lefthand, log)
        src = dst
    return w


def _apply_geometry(src_net, edits, out_net, lefthand=True, log=None):
    import xml.etree.ElementTree as ET
    net = read(src_net, programs=False)
    tmp = tempfile.mkdtemp(prefix="plain_")
    pre = os.path.join(tmp, "p")
    code, out = env.run([env.binary("netconvert"), "-s", src_net, "--plain-output-prefix", pre] +
                        base_options(lefthand, patch=True), log=log)
    if code != 0:
        raise RuntimeError("netconvert could not export the network:\n" + _errors(out))
    edg_t = ET.parse(pre + ".edg.xml")
    edges = {e.get("id"): e for e in edg_t.getroot().iter("edge")}
    touched_edges, touched_nodes = set(), set()
    after = {}
    joins, resets, turn_edits = [], [], []
    nod_t = ET.parse(pre + ".nod.xml")

    def reverse_of(e):
        for o in e.getToNode().getOutgoing():
            if o.getToNode() == e.getFromNode():
                return o
        return None
    probs = []
    breaks = []
    for ed in edits:
        k = ed["kind"]
        if k == "break_junction":
            if net.hasNode(ed.get("node", "")):
                # how far the junction area reaches: the ends go clear of it, so each one can be seen and picked
                nd = net.getNode(ed["node"])
                cx_, cy_ = nd.getCoord()
                r = 0.0
                for e_ in list(nd.getIncoming()) + list(nd.getOutgoing()):
                    if e_.getFunction() == "internal":
                        continue
                    for ln in e_.getLanes():
                        sh = ln.getShape()
                        q = sh[-1] if e_.getToNode() == nd else sh[0]
                        r = max(r, math.hypot(q[0] - cx_, q[1] - cy_))
                breaks.append(dict(ed, _radius=r))
            else:
                probs.append("Warning: junction %s not found to break" % ed.get("node"))
            continue
        if k == "join_all":
            taken = {i for ids_, _n, _c in joins for i in ids_}
            dist = float(ed.get("dist", 15))
            for n in net.getNodes():
                nid0 = n.getID()
                if nid0 in taken or n.getType() == "internal":
                    continue
                ids, _inner = junction_cluster(net, nid0, dist)
                ids = [i for i in ids if i not in taken]
                if len(ids) >= 2:
                    taken.update(ids)
                    if ed.get("tidy"):
                        joins.append((ids, "C_" + ids[0], {"kind": "clean_junction", "nodes": ids, "node": ids[0],
                                                           "straighten": True, "drop_stubs": True}))
                    else:
                        joins.append((ids, "J_" + "_".join(ids)[:60], None))
            continue
        if k == "join_nodes":
            ids = [n for n in ed.get("nodes", []) if net.hasNode(n)]
            c0 = net.getNode(ids[0]).getCoord() if ids else (0, 0)
            if any(math.hypot(net.getNode(n).getCoord()[0] - c0[0], net.getNode(n).getCoord()[1] - c0[1]) > 80 for n in ids):
                probs.append("Warning: nodes %s are more than 80 m apart and were not joined" % ", ".join(ids))
            elif len(ids) >= 2:
                joins.append((ids, "J_" + "_".join(ids), None))
            continue
        if k == "clean_junction":
            ids = [n for n in ed.get("nodes", []) if net.hasNode(n)]
            c0 = net.getNode(ids[0]).getCoord() if ids else (0, 0)
            if not ids:
                probs.append("Warning: junction %s not found for a clean-up" % ed.get("node"))
            elif any(math.hypot(net.getNode(n).getCoord()[0] - c0[0], net.getNode(n).getCoord()[1] - c0[1]) > 120 for n in ids):
                probs.append("Warning: nodes %s are more than 120 m apart and were not merged" % ", ".join(ids))
            elif len(ids) >= 2:
                joins.append((ids, ed.get("new_id") or "C_" + ids[0], ed))
            else:
                resets.append((ids[0], ed))
            continue
        if k == "junction_turns":
            turn_edits.append(ed)
            continue
        if not net.hasEdge(ed.get("edge", "")):
            probs.append("Warning: edge %s not found for a %s edit" % (ed.get("edge"), k))
            continue
        e = net.getEdge(ed["edge"])
        r = reverse_of(e) if ed.get("both", True) else None
        if k == "edge_shape":
            pts = [net.convertLonLat2XY(float(lo), float(la)) for la, lo in ed.get("points", [])]
            for ee, pp in [(e, pts)] + ([(r, pts[::-1])] if r is not None else []):
                full = [ee.getFromNode().getCoord()] + pp + [ee.getToNode().getCoord()]
                if ee.getID() in edges:
                    edges[ee.getID()].set("shape", " ".join("%.2f,%.2f" % (q[0], q[1]) for q in full))
                    touched_edges.add(ee.getID())
        elif k == "split_edge":
            x, y = net.convertLonLat2XY(float(ed["lon"]), float(ed["lat"]))
            nid = ed.get("node") or "%s_split" % e.getID()
            for ee in [e] + ([r] if r is not None else []):
                pos = _position_on(ee, x, y)
                if 1.0 < pos < ee.getLength() - 1.0 and ee.getID() in edges:
                    sp = ET.SubElement(edges[ee.getID()], "split")
                    sp.set("pos", "%.2f" % pos)
                    sp.set("id", nid)
                    sp.set("idBefore", ee.getID())
                    sp.set("idAfter", ee.getID() + "_b")
                    after[ee.getID()] = ee.getID() + "_b"
                    touched_edges.add(ee.getID())
                    touched_nodes.update([ee.getFromNode().getID(), ee.getToNode().getID()])
                else:
                    probs.append("Warning: split point is too close to the end of edge %s" % ee.getID())
    # joins: one new node at the centre of the members; edges between members removed, edges ending
    # at a member moved to the new node, connections there recomputed. (netconvert's own <join>
    # gives a broken junction position in left-hand networks.)
    nodes_el = {n.get("id"): n for n in nod_t.getroot().iter("node")}
    rejoined = set()      # edges arriving at a joined junction (their connections are recomputed)
    removed_e = set()     # edges inside a joined junction
    cleaned = []          # (new node id, clean-up options) for the square-on pass below
    for ids, nid, ced in joins:
        ids = [i for i in ids if i in nodes_el]
        if len(ids) < 2:
            continue
        xs = [float(nodes_el[i].get("x")) for i in ids]
        ys = [float(nodes_el[i].get("y")) for i in ids]
        cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
        typ = "traffic_light" if any(nodes_el[i].get("type", "").startswith("traffic_light") for i in ids) else "priority"
        for i in ids:
            nod_t.getroot().remove(nodes_el[i])
        nn = ET.SubElement(nod_t.getroot(), "node")
        nn.set("id", nid)
        nn.set("x", "%.2f" % cx)
        nn.set("y", "%.2f" % cy)
        nn.set("type", typ)
        members = set(ids)
        if ced is not None:
            # the roads' own lines before the merge: the square-on pass rejoins them after its taper
            orig = {}
            for e in edg_t.getroot():
                if e.tag == "edge" and (e.get("from") in members or e.get("to") in members) and \
                        not (e.get("from") in members and e.get("to") in members):
                    if e.get("shape"):
                        orig[e.get("id")] = [tuple(map(float, q.split(",")[:2])) for q in e.get("shape").split()]
                    else:
                        a, b = nodes_el.get(e.get("from")), nodes_el.get(e.get("to"))
                        if a is not None and b is not None:
                            orig[e.get("id")] = [(float(a.get("x")), float(a.get("y"))), (float(b.get("x")), float(b.get("y")))]
            ced = dict(ced, _orig=orig)
            cleaned.append((nid, ced))
        for e in list(edg_t.getroot()):
            if e.tag != "edge":
                continue
            f, t = e.get("from"), e.get("to")
            if f in members and t in members:
                edg_t.getroot().remove(e)
                rejoined.add(e.get("id"))
                removed_e.add(e.get("id"))
                continue
            if f in members or t in members:
                shp = e.get("shape")
                pts = shp.split() if shp else None
                if f in members:
                    e.set("from", nid)
                    if pts:
                        pts[0] = "%.2f,%.2f" % (cx, cy)
                if t in members:
                    e.set("to", nid)
                    if pts:
                        pts[-1] = "%.2f,%.2f" % (cx, cy)
                    rejoined.add(e.get("id"))
                if pts:
                    e.set("shape", " ".join(pts))
    # clean-up of a single junction: automatic shape and fresh connections
    for nid, ced in resets:
        if nid in nodes_el:
            for a in ("shape", "customShape", "radius"):
                nodes_el[nid].attrib.pop(a, None)
        for e in edg_t.getroot().iter("edge"):
            if e.get("to") == nid:
                rejoined.add(e.get("id"))
        cleaned.append((nid, ced))
    for ed in breaks:
        _break_junction(nod_t, edg_t, nodes_el, ed, rejoined, probs)
    for nid, ced in cleaned:
        _square_on(nod_t, edg_t, nid, ced, rejoined, removed_e, probs)
    # arm table: lane counts and allowed turns, connections written lane by lane
    explicit = []
    for ed in turn_edits:
        nid = ed.get("node")
        if not net.hasNode(nid):
            probs.append("Warning: junction %s not found for a turns edit" % nid)
            continue
        node = net.getNode(nid)
        outs = [e for e in node.getOutgoing() if e.getFunction() != "internal"]
        lanes_new = {}
        for a in ed.get("arms", []):
            for key, lk in (("in_edge", "lanes_in"), ("out_edge", "lanes_out")):
                eid, n_ = a.get(key), a.get(lk)
                if eid and n_ and net.hasEdge(eid) and int(n_) != net.getEdge(eid).getLaneNumber() and eid in edges:
                    edges[eid].set("numLanes", str(int(n_)))
                    for ln in list(edges[eid]):
                        if ln.tag == "lane":
                            edges[eid].remove(ln)
                    lanes_new[eid] = int(n_)
                    touched_edges.add(eid)
                    # connections into / out of this road at its other end are worked out again
                    e_ = net.getEdge(eid)
                    if key == "in_edge":
                        for up in e_.getFromNode().getIncoming():
                            rejoined.add(up.getID())
                    else:
                        rejoined.add(eid)
        for a in ed.get("arms", []):
            eid = a.get("in_edge")
            if not eid or not net.hasEdge(eid):
                continue
            inc = net.getEdge(eid)
            n_in = lanes_new.get(eid, inc.getLaneNumber())
            moves = {m for m in ("L", "T", "R", "U") if a.get(m)}
            plan = _lane_plan(n_in, moves, lefthand)
            rejoined.add(eid)
            for mv, lanes_ in plan.items():
                tg = [o for o in outs if turn_of(inc, o) == mv]
                for o in tg:
                    nt = lanes_new.get(o.getID(), o.getLaneNumber())
                    cnt = len(lanes_)
                    for j, li in enumerate(lanes_):
                        if mv == "T":
                            tl = round(j * (nt - 1) / max(cnt - 1, 1)) if cnt > 1 else min(li, nt - 1)
                        elif (mv == "L") == lefthand:      # kerb-side turn: into the kerb lanes
                            tl = min(j, nt - 1)
                        else:                              # median-side turn or U-turn: into the median lanes
                            tl = max(0, nt - cnt + j)
                        explicit.append((eid, o.getID(), li, int(tl)))
            if moves and not plan:
                probs.append("Warning: no turns written for %s" % eid)
    if rejoined:
        drop_tls = set()
        for f in (pre + ".con.xml", pre + ".tll.xml"):
            if not os.path.exists(f):
                continue
            t = ET.parse(f)
            r_ = t.getroot()
            for c in list(r_):
                if c.tag == "connection" and (c.get("from") in rejoined or c.get("to") in removed_e):
                    if c.get("tl"):
                        drop_tls.add(c.get("tl"))
                    r_.remove(c)
            t.write(f)
        for f in (pre + ".con.xml", pre + ".tll.xml"):
            if not os.path.exists(f):
                continue
            t = ET.parse(f)
            r_ = t.getroot()
            for c in list(r_):
                if c.tag == "tlLogic" and c.get("id") in drop_tls:
                    r_.remove(c)
                elif c.tag == "connection" and c.get("tl") in drop_tls:
                    if f.endswith(".tll.xml"):
                        r_.remove(c)
                    else:
                        for a in ("tl", "linkIndex", "linkIndex2"):
                            c.attrib.pop(a, None)
            t.write(f)
    if explicit:
        f = pre + ".con.xml"
        t = ET.parse(f) if os.path.exists(f) else ET.ElementTree(ET.Element("connections"))
        for fr, to, fl, tl in explicit:
            c = ET.SubElement(t.getroot(), "connection")
            c.set("from", fr)
            c.set("to", to)
            c.set("fromLane", str(fl))
            c.set("toLane", str(tl))
        t.write(f)
    edg_t.write(pre + ".edg.xml")
    nod_t.write(pre + ".nod.xml")
    # connections leaving a split edge now leave its second part
    for f in (pre + ".con.xml", pre + ".tll.xml"):
        if not os.path.exists(f) or not after:
            continue
        t = ET.parse(f)
        for c in t.getroot().iter("connection"):
            if c.get("from") in after:
                c.set("from", after[c.get("from")])
        t.write(f)
    cmd = [env.binary("netconvert"), "-n", pre + ".nod.xml", "-e", pre + ".edg.xml", "-x", pre + ".con.xml",
           "-o", out_net]
    if os.path.exists(pre + ".tll.xml"):
        cmd += ["-i", pre + ".tll.xml"]
    if os.path.exists(pre + ".typ.xml"):
        cmd += ["-t", pre + ".typ.xml"]
    cmd += base_options(lefthand, patch=True) + ["--ignore-errors", "true"]
    code, out = env.run(cmd, log=log)
    if code != 0 or not os.path.exists(out_net):
        raise RuntimeError("netconvert failed while applying shape/split edits:\n" + _errors(out))
    return probs + _warnings(out)


def _break_junction(nod_t, edg_t, nodes_el, ed, rejoined, probs):
    """Break a junction into separate link ends (like netedit's "split junction"): every road that met there
    gets its own end node a few metres back along its line; the two directions of a two-way road share it.
    The junction node is removed, so no turns are left there until the ends are joined or linked again."""
    import xml.etree.ElementTree as ET
    nid = ed.get("node")
    if nid not in nodes_el:
        probs.append("Warning: junction %s not found to break" % nid)
        return
    jx, jy = float(nodes_el[nid].get("x")), float(nodes_el[nid].get("y"))
    root = edg_t.getroot()

    def poly(e):
        if e.get("shape"):
            return [tuple(map(float, q.split(",")[:2])) for q in e.get("shape").split()]
        a, b = nodes_el.get(e.get("from")), nodes_el.get(e.get("to"))
        if a is None or b is None:
            return None
        return [(float(a.get("x")), float(a.get("y"))), (float(b.get("x")), float(b.get("y")))]

    def cut_start(pts, d):
        run = 0.0
        for i in range(1, len(pts)):
            (ax, ay), (bx, by) = pts[i - 1], pts[i]
            L = math.hypot(bx - ax, by - ay)
            if run + L >= d and L > 0:
                t = (d - run) / L
                return [(ax + (bx - ax) * t, ay + (by - ay) * t)] + pts[i:]
            run += L
        return pts[-2:]

    # each end sits clear of the old junction area (its radius plus 6 m, at least 10 m), but never more than
    # 45 % along a short link, so the link keeps a visible length
    gap = float(ed.get("gap") or max(10.0, float(ed.get("_radius", 0)) + 6.0))
    arms = {}
    for e in list(root):
        if e.tag != "edge":
            continue
        f, t = e.get("from"), e.get("to")
        if f == nid and t == nid:
            root.remove(e)
            continue
        if f == nid or t == nid:
            arms.setdefault(t if f == nid else f, []).append(e)
    if not arms:
        probs.append("Warning: junction %s has no roads to break" % nid)
        return
    for k, (other, es) in enumerate(sorted(arms.items())):
        # the arm's line, oriented away from the junction
        e0 = es[0]
        p0 = poly(e0)
        if not p0:
            continue
        if e0.get("to") == nid:
            p0 = p0[::-1]
        length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(p0, p0[1:]))
        d = min(gap, 0.45 * length)
        cut = cut_start([(jx, jy)] + p0[1:], d)
        ex, ey = cut[0]
        new_id = "%s_end%d" % (nid, k + 1)
        nn = ET.SubElement(nod_t.getroot(), "node")
        nn.set("id", new_id)
        nn.set("x", "%.2f" % ex)
        nn.set("y", "%.2f" % ey)
        for e in es:
            pts = poly(e)
            outward = e.get("from") == nid
            line = pts if outward else pts[::-1]
            line = cut_start([(jx, jy)] + line[1:], d)
            if outward:
                e.set("from", new_id)
            else:
                e.set("to", new_id)
                rejoined.add(e.get("id"))
                line = line[::-1]
            e.set("shape", " ".join("%.2f,%.2f" % q for q in line))
            for ln in e:
                if ln.tag == "lane":
                    ln.attrib.pop("shape", None)
    nod_t.getroot().remove(nodes_el[nid])
    del nodes_el[nid]


def _square_on(nod_t, edg_t, nid, opts, rejoined, removed_e, probs):
    """Tidy the roads at a cleaned junction (plain XML, in place), so it looks like a hand-drawn one:
    - short dead-end stubs at the junction are removed;
    - each arm ends straight and square-on: the last stretch of every road runs along the arm's axis;
    - the two one-way roads of a divided carriageway share that last stretch, so they meet the junction as
      one two-way road (lanes side by side, spread to the driving side);
    - lane ends are cut square at the junction edge, and its corners are rounded."""
    nodes = {n.get("id"): n for n in nod_t.getroot().iter("node")}
    if nid not in nodes:
        return
    cx, cy = float(nodes[nid].get("x")), float(nodes[nid].get("y"))
    root = edg_t.getroot()

    def poly(e):
        if e.get("shape"):
            return [tuple(map(float, q.split(",")[:2])) for q in e.get("shape").split()]
        a, b = nodes.get(e.get("from")), nodes.get(e.get("to"))
        if a is None or b is None:
            return None
        return [(float(a.get("x")), float(a.get("y"))), (float(b.get("x")), float(b.get("y")))]

    def length(pts):
        return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))

    def at(pts, d):
        run = 0.0
        for a, b in zip(pts, pts[1:]):
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            if run + L >= d and L > 0:
                t = (d - run) / L
                return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            run += L
        return pts[-1]
    attached = [e for e in root.iter("edge") if nid in (e.get("from"), e.get("to")) and e.get("id") not in removed_e]
    # 1. dead-end stubs shorter than the set length
    if opts.get("drop_stubs", True):
        deg = {}
        for e in root.iter("edge"):
            for k in (e.get("from"), e.get("to")):
                deg[k] = deg.get(k, 0) + 1
        stub_len = float(opts.get("stub_m", 40))
        for e in list(attached):
            other = e.get("to") if e.get("from") == nid else e.get("from")
            pts = poly(e)
            rev = [x for x in attached if x is not e and {x.get("from"), x.get("to")} == {e.get("from"), e.get("to")}]
            if pts and deg.get(other, 0) <= 1 + len(rev) and length(pts) < stub_len:
                root.remove(e)
                removed_e.add(e.get("id"))
                rejoined.add(e.get("id"))
                attached.remove(e)
                probs.append("Note: removed the dead-end stub %s at junction %s" % (e.get("id"), nid))
    if not opts.get("straighten", True):
        return
    # 2. arms: roads leaving the junction in about the same direction
    items = []
    for e in attached:
        pts = poly(e)
        if not pts or len(pts) < 2:
            continue
        away = pts if e.get("from") == nid else pts[::-1]
        o = (opts.get("_orig") or {}).get(e.get("id"))
        if o and len(o) >= 2:
            o_away = o if e.get("from") == nid else o[::-1]
            away = o_away      # the road as it was: its taper rejoins this line
        L = length(away)
        rep = at(away, min(80.0, 0.6 * L))
        b = math.atan2(rep[1] - cy, rep[0] - cx)
        items.append({"e": e, "away": away, "len": L, "b": b})
    arms = []
    for it in sorted(items, key=lambda t: t["b"]):
        for a in arms:
            if abs((math.degrees(it["b"] - a["b"]) + 180) % 360 - 180) <= 25:
                a["items"].append(it)
                break
        else:
            arms.append({"b": it["b"], "items": [it]})
    for a in arms:
        ux = sum(math.cos(i["b"]) for i in a["items"])
        uy = sum(math.sin(i["b"]) for i in a["items"])
        n = math.hypot(ux, uy) or 1.0
        ux, uy = ux / n, uy / n
        short = min(i["len"] for i in a["items"])
        d_axis = min(25.0, 0.45 * short)
        divided = len({i["e"].get("id") for i in a["items"]}) >= 2 and not any(
            {x["e"].get("from"), x["e"].get("to")} == {y["e"].get("from"), y["e"].get("to")}
            for x in a["items"] for y in a["items"] if x is not y)
        for i in a["items"]:
            away = i["away"]
            # how far this road lies off the arm's axis decides how long the taper back to it is
            px, py = at(away, min(d_axis + 30, i["len"]))
            off = abs((px - cx) * (-uy) + (py - cy) * ux)
            keep_from = d_axis + max(12.0, 3.0 * off)
            if i["len"] <= keep_from + 3:
                new = [away[0], away[-1]]
            else:
                run, k = 0.0, len(away) - 1
                for j in range(1, len(away)):
                    run += math.hypot(away[j][0] - away[j - 1][0], away[j][1] - away[j - 1][1])
                    if run > keep_from + 0.5:
                        k = j
                        break
                # back on the road's own line at keep_from, then the road as it was
                new = [(cx, cy), (cx + ux * d_axis, cy + uy * d_axis), at(away, keep_from)] + away[k:]
            e = i["e"]
            pts = new if e.get("from") == nid else new[::-1]
            e.set("shape", " ".join("%.2f,%.2f" % q for q in pts))
            if divided or e.get("spreadType") == "center":
                # one-way roads that now share a stretch: lanes side by side, not on top of each other
                if divided:
                    e.set("spreadType", "right")
            for ln in list(e):
                if ln.tag == "lane" and ln.get("shape"):
                    ln.attrib.pop("shape")
            rejoined.add(e.get("id"))
    for a in ("shape", "customShape"):
        nodes[nid].attrib.pop(a, None)


# --------------------------------------------------------------------------- junction clean-up
def junction_cluster(net, nid, radius=35.0):
    """Nodes that make up one real junction: the node, and nodes reached from it over roads shorter than
    radius, within 1.5 x radius of it. Returns (node ids, ids of the short roads between them)."""
    seed = net.getNode(nid)
    sx, sy = seed.getCoord()
    members, todo = {nid}, [seed]
    while todo:
        n = todo.pop()
        for e in list(n.getOutgoing()) + list(n.getIncoming()):
            if e.getFunction() == "internal" or e.getLength() > radius:
                continue
            for o in (e.getFromNode(), e.getToNode()):
                if o.getID() in members:
                    continue
                if math.hypot(o.getCoord()[0] - sx, o.getCoord()[1] - sy) <= radius * 1.5:
                    members.add(o.getID())
                    todo.append(o)
    inner = sorted({e.getID() for e in net.getEdges() if e.getFunction() != "internal"
                    and e.getFromNode().getID() in members and e.getToNode().getID() in members})
    return sorted(members), inner


def _heading(pts, at_end):
    (ax, ay), (bx, by) = (pts[-2], pts[-1]) if at_end else (pts[0], pts[1])
    return math.degrees(math.atan2(by - ay, bx - ax))


def _edge_pts(e):
    raw = e.getRawShape()
    pts = raw if len(raw) >= 2 else e.getShape()
    # drop points within 3 m of the junction so a tiny kink there does not decide the direction
    return pts


def turn_of(inc, out):
    """L, T, R or U for going from edge inc into edge out (by the angle at the junction)."""
    a = _heading(_edge_pts(inc), True)
    b = _heading(_edge_pts(out), False)
    d = (b - a + 180) % 360 - 180
    if inc.getFromNode() == out.getToNode() or abs(d) > 150:
        return "U"
    if abs(d) <= 30:
        return "T"
    return "L" if d > 0 else "R"


def _bearing(net, nid, other):
    x0, y0 = net.getNode(nid).getCoord()
    x1, y1 = other.getCoord()
    return (math.degrees(math.atan2(x1 - x0, y1 - y0)) + 360) % 360   # 0 = north, clockwise


def _compass(b):
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int((b + 22.5) // 45) % 8]


def junction_arms(net, nid):
    """One row per arm of a junction: the road coming in and the road going out on the same side,
    their lane counts and the turns allowed now from the road coming in."""
    n = net.getNode(nid)
    ins = [e for e in n.getIncoming() if e.getFunction() != "internal"]
    outs = [e for e in n.getOutgoing() if e.getFunction() != "internal"]
    items = [(_bearing(net, nid, e.getFromNode()), "in", e) for e in ins] + \
            [(_bearing(net, nid, e.getToNode()), "out", e) for e in outs]
    items.sort(key=lambda t: t[0])
    arms = []
    for b, kind, e in items:
        arm = None
        for a in arms:
            if abs((a["bearing"] - b + 180) % 360 - 180) <= 30 and a[kind] is None:
                arm = a
                break
        if arm is None:
            arm = {"bearing": b, "in": None, "out": None}
            arms.append(arm)
        arm[kind] = e
    rows = []
    for a in sorted(arms, key=lambda a: a["bearing"]):
        inc, out = a["in"], a["out"]
        turns = {"L": False, "T": False, "R": False, "U": False}
        if inc is not None:
            for tgt in inc.getOutgoing():
                if tgt.getFunction() != "internal":
                    turns[turn_of(inc, tgt)] = True
        name = (inc or out).getName() or ""
        rows.append({"arm": _compass(a["bearing"]), "road": name,
                     "in_edge": inc.getID() if inc is not None else None,
                     "out_edge": out.getID() if out is not None else None,
                     "lanes_in": inc.getLaneNumber() if inc is not None else None,
                     "lanes_out": out.getLaneNumber() if out is not None else None, **turns})
    return rows


def _lane_plan(n_in, moves, lefthand):
    """Which incoming lanes serve which movement. moves: set of 'L','T','R','U'.
    Lane 0 is the kerb lane (left in left-hand traffic). Returns {move: [lane indices]}."""
    kerb, median = ("L", "R") if lefthand else ("R", "L")
    order = [m for m in (kerb, "T", median) if m in moves]
    plan = {}
    if order:
        m = len(order)
        for k, mv in enumerate(order):
            a = (k * n_in) // m
            b = max(a, -(-((k + 1) * n_in) // m) - 1)
            plan[mv] = list(range(a, b + 1))
    if "U" in moves:
        plan["U"] = [n_in - 1]
    return plan


def _position_on(edge, x, y):
    """Distance along the edge (m) of the point on its shape closest to (x, y)."""
    shp = edge.getShape()
    best, pos, run = None, 0.0, 0.0
    for (ax, ay), (bx, by) in zip(shp[:-1], shp[1:]):
        dx, dy = bx - ax, by - ay
        L = math.hypot(dx, dy)
        if L <= 0:
            continue
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (L * L)))
        d = math.hypot(ax + t * dx - x, ay + t * dy - y)
        if best is None or d < best:
            best, pos = d, run + t * L
        run += L
    geo_len = run or 1.0
    return pos * edge.getLength() / geo_len


def signal_programs_xml(net, tls_edits, path):
    """Write additional tlLogic programs. tls_edits: {tls id: {"phases": [(dur, state)], "offset": s}}.

    Returns a list of problems (programs skipped because the state length no longer fits)."""
    progs = tls_programs(net)
    problems = []
    lines = ["<additional>"]
    for tid, ed in (tls_edits or {}).items():
        if tid not in progs:
            problems.append("Signal %s is not in this network; its timing edit was skipped." % tid)
            continue
        n = progs[tid]["links"]
        ph = ed.get("phases") or []
        if not ph or any(len(str(s)) != n for _, s in ph):
            problems.append("Signal %s: phase states must have %d characters; edit skipped." % (tid, n))
            continue
        lines.append('    <tlLogic id=%s type="static" programID="user" offset="%.0f">'
                     % (quoteattr(tid), float(ed.get("offset", 0))))
        for d, s in ph:
            lines.append('        <phase duration="%.0f" state="%s"/>' % (float(d), s))
        lines.append("    </tlLogic>")
    lines.append("</additional>")
    with open(path, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    return problems


def _errors(out):
    lines = [l for l in out.splitlines() if "Error" in l]
    return "\n".join(lines[:20]) or out[-2000:]


def _warnings(out):
    w = [l for l in out.splitlines() if l.startswith("Error")] + \
        [l for l in out.splitlines() if l.startswith("Warning") and "SUMO_HOME" not in l]
    return w[:50]


def lonlat_to_xy(net, lat, lon):
    return net.convertLonLat2XY(lon, lat)


def nearest_edge(net, lat, lon, radius=40):
    """(edge id, distance m) of the road closest to a map point, or (None, None)."""
    x, y = net.convertLonLat2XY(lon, lat)
    best = (None, None)
    for e, d in net.getNeighboringEdges(x, y, radius):
        if e.getFunction() == "internal":
            continue
        if best[1] is None or d < best[1]:
            best = (e.getID(), d)
    return best


def nearest_nodes(net, lat, lon, radius=30):
    x, y = net.convertLonLat2XY(lon, lat)
    res = []
    for n in net.getNodes():
        nx, ny = n.getCoord()
        d = math.hypot(nx - x, ny - y)
        if d <= radius:
            res.append((d, n.getID()))
    res.sort()
    return res


def stats(net):
    edges = [e for e in net.getEdges() if e.getFunction() != "internal"]
    return {"edges": len(edges), "nodes": len(net.getNodes()), "signals": len(net.getTrafficLights()),
            "km": round(sum(e.getLength() for e in edges) / 1000.0, 1),
            "lane_km": round(sum(e.getLength() * e.getLaneNumber() for e in edges) / 1000.0, 1)}


def write_json(obj, path):
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=1)
