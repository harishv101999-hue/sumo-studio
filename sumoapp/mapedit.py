"""Drag-to-edit on the map: what is selected, what is drawn as editable, and which edits follow.

The app draws the selected road(s) as editable lines and their end junctions as draggable markers
(Leaflet.draw edit mode in streamlit-folium). Each drawn item carries properties saying what it is.
When the user saves on the map, the edited geometry comes back and diff() turns it into network
edits: moved junctions -> move_node, changed bend points -> edge_shape (both directions).
"""
import math


def _dist_m(net, a, b):
    """Metres between two (lat, lon) points (via the network projection)."""
    xa, ya = net.convertLonLat2XY(a[1], a[0])
    xb, yb = net.convertLonLat2XY(b[1], b[0])
    return math.hypot(xa - xb, ya - yb)


def simplify(xy, tol=1.5):
    """Douglas-Peucker: keep only the points that make a real bend (more than tol metres off the straight line)."""
    if len(xy) <= 2:
        return list(xy)
    (x0, y0), (x1, y1) = xy[0], xy[-1]
    dx, dy = x1 - x0, y1 - y0
    seg = math.hypot(dx, dy)
    best, idx = -1.0, 0
    for i in range(1, len(xy) - 1):
        px, py = xy[i]
        d = abs(dy * (px - x0) - dx * (py - y0)) / seg if seg > 1e-9 else math.hypot(px - x0, py - y0)
        if d > best:
            best, idx = d, i
    if best <= tol:
        return [xy[0], xy[-1]]
    return simplify(xy[:idx + 1], tol)[:-1] + simplify(xy[idx:], tol)


DETAIL = {"fewer": (5.0, 20.0), "normal": (2.5, 10.0), "more": (1.0, 4.0)}   # (off-line tolerance m, min gap m)


def handles(xy, detail="normal", hard_max=80):
    """The bend points to offer as drag handles: a point is kept where the road bends away from a straight line
    by more than the tolerance (Douglas-Peucker), so the pink line follows the drawn lanes. Points closer
    together than the minimum gap are merged, so the wobble of traced OSM roads doesn't flood the road."""
    if len(xy) <= 2:
        return list(xy)
    tol, gap = DETAIL.get(detail, DETAIL["normal"])
    pts = simplify(xy, tol)
    while len(pts) - 2 > hard_max:
        tol *= 1.5
        pts = simplify(xy, tol)
    out = [pts[0]]
    for q in pts[1:-1]:
        if math.hypot(q[0] - out[-1][0], q[1] - out[-1][1]) >= gap and math.hypot(q[0] - pts[-1][0], q[1] - pts[-1][1]) >= gap:
            out.append(q)
    out.append(pts[-1])
    return out


def node_latlon(net, nid):
    lon, lat = net.convertXY2LonLat(*net.getNode(nid).getCoord())
    return [lat, lon]


def road_pairs(edges):
    """Group edges with their opposite direction: list of (main edge, reverse edge or None)."""
    seen, out = set(), []
    for e in edges:
        if e.getID() in seen:
            continue
        rev = None
        for o in e.getToNode().getOutgoing():
            if o.getToNode() == e.getFromNode() and o.getFunction() != "internal":
                rev = o
                break
        seen.add(e.getID())
        if rev is not None:
            seen.add(rev.getID())
        out.append((e, rev))
    return out


def select_at(net, lat, lon, node_radius=15, road_radius=40):
    """What a map click selects: a junction (node) if one is close, otherwise the nearest road."""
    x, y = net.convertLonLat2XY(lon, lat)
    best_n = None
    for n in net.getNodes():
        d = math.hypot(n.getCoord()[0] - x, n.getCoord()[1] - y)
        if d <= node_radius and (best_n is None or d < best_n[0]):
            best_n = (d, n.getID())
    if best_n:
        return {"kind": "node", "id": best_n[1], "click": [lat, lon]}
    best_e = None
    for e, d in net.getNeighboringEdges(x, y, road_radius):
        if e.getFunction() == "internal":
            continue
        if best_e is None or d < best_e[0]:
            best_e = (d, e.getID())
    if best_e:
        return {"kind": "road", "id": best_e[1], "click": [lat, lon]}
    return None


def editable_items(net, sel, detail="normal"):
    """Lines (roads) and points (junctions) to draw as editable for a selection.

    Returns (lines, points): lines = [{edge, reverse, name, coords [[lat, lon], ...]}],
    points = [{node, latlon, label}]."""
    if not sel:
        return [], []
    if sel["kind"] == "road":
        if not net.hasEdge(sel["id"]):
            return [], []
        e = net.getEdge(sel["id"])
        pairs = road_pairs([e])
        nodes = [e.getFromNode().getID(), e.getToNode().getID()]
    else:
        if not net.hasNode(sel["id"]):
            return [], []
        n = net.getNode(sel["id"])
        edges = [x for x in list(n.getIncoming()) + list(n.getOutgoing()) if x.getFunction() != "internal"]
        pairs = road_pairs(edges)
        nodes = [sel["id"]] + sorted({x for e, _ in pairs for x in (e.getFromNode().getID(), e.getToNode().getID())}
                                     - {sel["id"]})
    lines = []
    for e, rev in pairs:
        # the edge's own geometry (what netconvert built it from, and what a reshape changes); sumolib's
        # getShape() averages the lane shapes, which can zig-zag. Only real bends get a handle.
        raw = e.getRawShape() if len(e.getRawShape()) > 2 else e.getShape()
        xy = [tuple(c[:2]) for c in raw]
        xy = [c for i, c in enumerate(xy) if i == 0 or math.hypot(c[0] - xy[i - 1][0], c[1] - xy[i - 1][1]) > 0.3]
        shp = [net.convertXY2LonLat(x, y) for x, y in handles(xy, detail)]
        coords = [[lat, lon] for lon, lat in shp]
        coords[0] = node_latlon(net, e.getFromNode().getID())
        coords[-1] = node_latlon(net, e.getToNode().getID())
        lines.append({"edge": e.getID(), "reverse": rev.getID() if rev is not None else None,
                      "name": e.getName() or "", "coords": coords,
                      "from": e.getFromNode().getID(), "to": e.getToNode().getID()})
    points = [{"node": nid, "latlon": node_latlon(net, nid),
               "label": "Junction %s (%s)" % (nid, net.getNode(nid).getType().replace("_", " "))} for nid in nodes]
    return lines, points


def junction_shape(net, nid):
    """The junction's outline as [[lat, lon], ...] (open ring), with near-straight points dropped."""
    shp = [tuple(c[:2]) for c in (net.getNode(nid).getShape() or [])]
    if len(shp) < 3:
        return []
    if shp[0] == shp[-1]:
        shp = shp[:-1]
    keep = []
    n = len(shp)
    for i in range(n):   # drop points that lie on the line between their neighbours (under 0.4 m off)
        (ax, ay), (bx, by), (cx, cy) = shp[i - 1], shp[i], shp[(i + 1) % n]
        seg = math.hypot(cx - ax, cy - ay)
        off = abs((cy - ay) * (bx - ax) - (cx - ax) * (by - ay)) / seg if seg > 1e-9 else 0
        if off > 0.4 or seg < 1e-9:
            keep.append(shp[i])
    keep = [c for i, c in enumerate(keep) if i == 0 or math.hypot(c[0] - keep[i - 1][0], c[1] - keep[i - 1][1]) > 0.3]
    out = []
    for x, y in keep if len(keep) >= 3 else shp:
        lon, lat = net.convertXY2LonLat(x, y)
        out.append([lat, lon])
    return out


def diff(net, lines, points, drawings, tol_m=0.8, jshape=None):
    """Edits from the geometry returned by the map (GeoJSON features with our properties).
    jshape = {"node": id, "coords": [[lat, lon], ...]} when a junction outline was drawn for editing."""
    edits = []
    by_edge = {l["edge"]: l for l in lines}
    by_node = {p["node"]: p for p in points}
    moved = {}
    for f in drawings or []:
        props = f.get("properties") or {}
        g = f.get("geometry") or {}
        if props.get("kind") == "node" and g.get("type") == "Point" and props.get("node") in by_node:
            lon, lat = g["coordinates"][:2]
            if _dist_m(net, by_node[props["node"]]["latlon"], [lat, lon]) > tol_m:
                moved[props["node"]] = [lat, lon]
    for f in drawings or []:
        props = f.get("properties") or {}
        g = f.get("geometry") or {}
        if props.get("kind") != "road" or g.get("type") != "LineString" or props.get("edge") not in by_edge:
            continue
        line = by_edge[props["edge"]]
        new = [[c[1], c[0]] for c in g["coordinates"]]
        if len(new) < 2:
            continue
        # dragging a road's end = moving that junction (unless its marker was moved too)
        for end, nid in ((new[0], line["from"]), (new[-1], line["to"])):
            if nid not in moved and _dist_m(net, node_latlon(net, nid), end) > tol_m:
                moved[nid] = end
        old_mid, new_mid = line["coords"][1:-1], new[1:-1]
        changed = len(old_mid) != len(new_mid) or any(_dist_m(net, a, b) > tol_m for a, b in zip(old_mid, new_mid))
        if changed:
            edits.append({"kind": "edge_shape", "edge": line["edge"], "points": new_mid,
                          "both": line["reverse"] is not None})
    if jshape and jshape.get("coords"):
        nid = jshape["node"]
        old = jshape["coords"]
        # moving the junction square drags its outline along: that alone is no custom shape
        dlat = dlon = 0.0
        if nid in moved:
            o = node_latlon(net, nid)
            dlat, dlon = moved[nid][0] - o[0], moved[nid][1] - o[1]
        for f in drawings or []:
            props = f.get("properties") or {}
            g = f.get("geometry") or {}
            if props.get("kind") != "jshape" or g.get("type") != "Polygon" or not g.get("coordinates"):
                continue
            ring = [[c[1], c[0]] for c in g["coordinates"][0]]
            if len(ring) > 1 and ring[0] == ring[-1]:
                ring = ring[:-1]
            ref = [[a + dlat, b + dlon] for a, b in old]
            if len(ring) != len(ref) or any(_dist_m(net, a, b) > tol_m for a, b in zip(ring, ref)):
                edits.append({"kind": "node_shape", "node": nid, "points": ring})
    for nid, ll in moved.items():
        edits.insert(0, {"kind": "move_node", "node": nid, "lat": ll[0], "lon": ll[1]})
    return edits
