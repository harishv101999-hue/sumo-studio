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
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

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
def fetch_osm(bounds, out_path, levels_regex, polygon=None, timeout=180):
    """Download OSM roads for bounds=(south, west, north, east) or a polygon [(lat, lon), ...]."""
    if polygon:
        poly = " ".join("%.6f %.6f" % (lat, lon) for lat, lon in polygon)
        area = '(poly:"%s")' % poly
    else:
        s, w, n, e = bounds
        area = "(%.6f,%.6f,%.6f,%.6f)" % (s, w, n, e)
    q = ('[out:xml][timeout:%d];(way["highway"~"^(%s)$"]%s;);(._;>;);out body;'
         % (timeout, levels_regex, area))
    last = None
    for url in OVERPASS_URLS:
        try:
            r = requests.post(url, data={"data": q}, timeout=timeout + 30,
                              headers={"User-Agent": "sumo-studio/1.0"})
            if r.status_code == 200 and b"<osm" in r.content[:500]:
                with open(out_path, "wb") as fh:
                    fh.write(r.content)
                return url
            last = "%s answered %s" % (url, r.status_code)
        except requests.RequestException as exc:
            last = "%s: %s" % (url, exc)
    raise RuntimeError("Could not download OpenStreetMap data (%s)." % last)


def build_from_osm(osm_path, out_net, bounds=None, lefthand=True, join_dist=15, guess_signals=True, log=None,
                   india_speeds=True):
    types = [env.tool("..", "data", "typemap", "osmNetconvert.typ.xml")]
    if india_speeds:
        types.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "india_urban.typ.xml"))
    types = [t for t in types if os.path.exists(t)]
    cmd = [env.binary("netconvert"), "--osm-files", osm_path, "-o", out_net]
    if types:
        cmd += ["--type-files", ",".join(types)]
    if bounds:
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
            fh.write('  <edge id=%s from="%s" to="%s" numLanes="%d" speed="%.2f" name=%s shape="%s"%s/>\n'
                     % (quoteattr(e["id"]), e["frm"], e["to"], e["lanes"], e["speed"], quoteattr(str(e["name"])), sh, w))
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
EDIT_KINDS = ["lanes", "speed", "close", "add_link", "node_type", "remove_node"]


def apply_edits(src_net, edits, out_net, lefthand=True, log=None):
    """Apply a list of edit dicts to src_net and write out_net.

    {"kind": "lanes", "edge": id, "value": n}
    {"kind": "speed", "edge": id, "value": km/h}
    {"kind": "close", "edge": id}                       (edge removed; also "both": True removes the reverse)
    {"kind": "add_link", "id": id, "from": node, "to": node, "lanes": n, "speed": km/h,
         "two_way": bool, "name": str, "from_latlon": [lat, lon] (new node), "to_latlon": [...]}
    {"kind": "node_type", "node": id, "value": "traffic_light" | "priority" | "allway_stop" | ...}
    """
    if not edits:
        shutil.copy(src_net, out_net)
        return []
    net = read(src_net, programs=False)
    tmp = tempfile.mkdtemp(prefix="patch_")
    nod_l, edg_l, del_l = [], [], []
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
    return _warnings(out)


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
