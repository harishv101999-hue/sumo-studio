"""Netedit-style drawing of a SUMO network for the web map.

Each lane becomes a polygon at its real width (from the lane shape in the .net.xml), with dashed white
lines between lanes of one road and a white arrow at the end of each lane. Junctions are drawn from their
junction shapes, and the connections inside junctions (internal lanes) as thin lines. Everything is
returned as GeoJSON in lat/lon, for one area around a point (or the whole network if it is small).
"""
import math
import os

from shapely.geometry import LineString, Point, Polygon

# above this many lanes the whole network is too heavy to draw lane by lane, so only an area is drawn
WHOLE_NET_LIMIT = int(os.environ.get("SUMO_LANE_LIMIT", "2500"))


def read_full(net_path):
    import sumolib
    return sumolib.net.readNet(net_path, withInternal=True, withPrograms=False)


def _ll(net, xy):
    lon, lat = net.convertXY2LonLat(xy[0], xy[1])
    return [round(lon, 7), round(lat, 7)]


def _ring(net, coords):
    r = [_ll(net, c) for c in coords]
    if r and r[0] != r[-1]:
        r.append(r[0])
    return r


def _arrow(shape, width, length):
    """Triangle pointing along the lane, close to its end."""
    if length < 8:
        return None
    ls = LineString(shape)
    tip_d, base_d = length - 1.5, length - min(6.0, length * 0.35)
    tip, base = ls.interpolate(tip_d), ls.interpolate(base_d)
    dx, dy = tip.x - base.x, tip.y - base.y
    n = math.hypot(dx, dy)
    if n < 1e-6:
        return None
    hw = width * 0.3
    px, py = -dy / n * hw, dx / n * hw
    return [(base.x + px, base.y + py), (tip.x, tip.y), (base.x - px, base.y - py)]


def _between(a, b):
    """Line midway between two lane centrelines (the dashed lane divider)."""
    if len(a) == len(b):
        return [((p[0] + q[0]) / 2, (p[1] + q[1]) / 2) for p, q in zip(a, b)]
    la, lb = LineString(a), LineString(b)
    n = max(len(a), len(b), 2)
    out = []
    for i in range(n):
        f = i / (n - 1)
        p, q = la.interpolate(f, normalized=True), lb.interpolate(f, normalized=True)
        out.append(((p.x + q.x) / 2, (p.y + q.y) / 2))
    return out


def in_area(net, centre_xy, radius_m):
    """Edge ids (normal and internal) and node ids within radius of a point (None = everything)."""
    if centre_xy is None:
        return None, None
    x, y = centre_xy
    edges = {e.getID() for e, d in net.getNeighboringEdges(x, y, radius_m, includeJunctions=True)}
    nodes = {n.getID() for n in net.getNodes()
             if math.hypot(n.getCoord()[0] - x, n.getCoord()[1] - y) <= radius_m + 30}
    return edges, nodes


def count_lanes(net):
    return sum(e.getLaneNumber() for e in net.getEdges() if e.getFunction() != "internal")


def build(net, centre_xy=None, radius_m=300, internal=True):
    """GeoJSON FeatureCollections: lanes, dividers, arrows, junctions, connections."""
    edges, nodes = in_area(net, centre_xy, radius_m)
    lanes, dividers, arrows, junctions, conns = [], [], [], [], []
    for e in net.getEdges():
        fn = e.getFunction()
        if edges is not None and e.getID() not in edges:
            # internal edges are named after their junction (":node_..."): keep those of drawn junctions
            if not (fn == "internal" and nodes is not None and e.getID()[1:].rsplit("_", 1)[0] in nodes):
                continue
        if fn == "internal":
            if not internal:
                continue
            for ln in e.getLanes():
                shp = ln.getShape()
                if len(shp) >= 2:
                    conns.append({"type": "Feature", "properties": {"lane": ln.getID()},
                                  "geometry": {"type": "LineString", "coordinates": [_ll(net, c) for c in shp]}})
            continue
        shapes = []
        for ln in e.getLanes():
            shp = [tuple(c[:2]) for c in ln.getShape()]
            if len(shp) < 2:
                continue
            w = ln.getWidth()
            poly = LineString(shp).buffer(w / 2, cap_style=2, join_style=2, mitre_limit=3)
            if poly.is_empty or poly.geom_type != "Polygon":
                continue
            lanes.append({"type": "Feature",
                          "properties": {"edge": e.getID(), "name": e.getName() or "", "lane": ln.getIndex(),
                                         "lanes": e.getLaneNumber(), "width_m": round(w, 2),
                                         "speed_kmh": round(ln.getSpeed() * 3.6, 1)},
                          "geometry": {"type": "Polygon", "coordinates": [_ring(net, poly.exterior.coords)]}})
            ar = _arrow(shp, w, ln.getLength())
            if ar:
                arrows.append({"type": "Feature", "properties": {},
                               "geometry": {"type": "Polygon", "coordinates": [_ring(net, ar)]}})
            shapes.append(shp)
        for a, b in zip(shapes, shapes[1:]):
            dividers.append({"type": "Feature", "properties": {},
                             "geometry": {"type": "LineString", "coordinates": [_ll(net, c) for c in _between(a, b)]}})
    for n in net.getNodes():
        if nodes is not None and n.getID() not in nodes:
            continue
        shp = [tuple(c[:2]) for c in (n.getShape() or [])]
        if len(shp) < 3:
            continue
        junctions.append({"type": "Feature", "properties": {"node": n.getID(), "type": n.getType().replace("_", " ")},
                          "geometry": {"type": "Polygon", "coordinates": [_ring(net, shp)]}})
    fc = lambda f: {"type": "FeatureCollection", "features": f}
    return {"lanes": fc(lanes), "dividers": fc(dividers), "arrows": fc(arrows), "junctions": fc(junctions),
            "connections": fc(conns)}


def pick(net, lat, lon):
    """What a click selects, netedit-like: the junction whose shape holds the point, else the lane the
    point lies on, else the nearest junction (15 m) or road (40 m). Returns {kind, id, click} or None."""
    x, y = net.convertLonLat2XY(lon, lat)
    pt = Point(x, y)
    for n in net.getNodes():
        if math.hypot(n.getCoord()[0] - x, n.getCoord()[1] - y) > 80:
            continue
        shp = n.getShape() or []
        if len(shp) >= 3 and Polygon([c[:2] for c in shp]).buffer(0.5).contains(pt):
            return {"kind": "node", "id": n.getID(), "click": [lat, lon]}
    best = None
    for ln, d in net.getNeighboringLanes(x, y, 12):
        e = ln.getEdge()
        if e.getFunction() == "internal":
            continue
        if d <= ln.getWidth() / 2 + 0.5 and (best is None or d < best[0]):
            best = (d, e.getID())
    if best:
        return {"kind": "road", "id": best[1], "click": [lat, lon]}
    from . import mapedit
    return mapedit.select_at(net, lat, lon)
