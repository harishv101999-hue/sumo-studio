"""Place count junctions on the network and map each counted movement to network edges.

A junction is located by a point (lat, lon). All network nodes within a radius form the
junction cluster (joined junctions and dual carriageways have several nodes). Its arms are:
  IN arms  = edges that end in the cluster and start outside it
  OUT arms = edges that start in the cluster and end outside it
A turning movement is (IN arm edge -> OUT arm edge). A link (tube) count is one edge.
"""
import math

import pandas as pd

COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def _bearing(dx, dy):
    return math.degrees(math.atan2(dx, dy)) % 360


def compass(b):
    return COMPASS[int(((b + 22.5) % 360) // 45)]


def cluster_nodes(net, lat, lon, radius=30, node_ids=None):
    if node_ids:
        return [n for n in node_ids if net.hasNode(n)]
    x, y = net.convertLonLat2XY(lon, lat)
    best = None
    ids = []
    for n in net.getNodes():
        if n.getType() in ("dead_end",):
            continue
        nx, ny = n.getCoord()
        d = math.hypot(nx - x, ny - y)
        if d <= radius:
            ids.append(n.getID())
        if best is None or d < best[0]:
            best = (d, n.getID())
    if not ids and best and best[0] <= radius * 3:
        ids = [best[1]]
    return ids


def arms(net, node_ids):
    """Return (in_arms, out_arms) as lists of dicts with edge, label, bearing, name, lanes."""
    nodes = set(node_ids)
    if not nodes:
        return [], []
    cx = sum(net.getNode(n).getCoord()[0] for n in nodes) / len(nodes)
    cy = sum(net.getNode(n).getCoord()[1] for n in nodes) / len(nodes)
    ins, outs = [], []
    for n in nodes:
        node = net.getNode(n)
        for e in node.getIncoming():
            if e.getFromNode().getID() not in nodes:
                shp = e.getShape()
                px, py = shp[max(0, len(shp) - 2)] if len(shp) > 1 else shp[0]
                px, py = e.getFromNode().getCoord() if e.getLength() < 40 else (px, py)
                b = _bearing(px - cx, py - cy)
                ins.append({"edge": e.getID(), "bearing": round(b), "dir": compass(b), "name": e.getName() or "",
                            "lanes": e.getLaneNumber()})
        for e in node.getOutgoing():
            if e.getToNode().getID() not in nodes:
                shp = e.getShape()
                px, py = shp[1] if len(shp) > 1 else shp[0]
                px, py = e.getToNode().getCoord() if e.getLength() < 40 else (px, py)
                b = _bearing(px - cx, py - cy)
                outs.append({"edge": e.getID(), "bearing": round(b), "dir": compass(b), "name": e.getName() or "",
                             "lanes": e.getLaneNumber()})
    ins.sort(key=lambda a: a["bearing"])
    outs.sort(key=lambda a: a["bearing"])
    for k, a in enumerate(ins):
        a["label"] = "from %s%s [%s]" % (a["dir"], (" " + a["name"]) if a["name"] else "", a["edge"])
    for k, a in enumerate(outs):
        a["label"] = "to %s%s [%s]" % (a["dir"], (" " + a["name"]) if a["name"] else "", a["edge"])
    return ins, outs


def label_edge(label):
    """'from N Main Rd [123#4]' -> '123#4'"""
    if not label or "[" not in str(label):
        return None
    return str(label)[str(label).rfind("[") + 1:-1]


def possible_turns(net, in_edge, out_edge, max_gap=5):
    """True if out_edge is reachable from in_edge through at most max_gap intermediate edges."""
    try:
        e = net.getEdge(in_edge)
        target = net.getEdge(out_edge)
    except KeyError:
        return False
    frontier = [e]
    seen = {e}
    for _ in range(max_gap + 1):
        nxt = []
        for f in frontier:
            for o in f.getOutgoing():
                if o == target:
                    return True
                if o not in seen:
                    seen.add(o)
                    nxt.append(o)
        frontier = nxt
    return False


def empty_mapping(tidy):
    """One row per counted movement; the user fills in the arms."""
    m = tidy.groupby(["junction", "movement", "kind"], as_index=False)["count"].sum()
    m = m.rename(columns={"count": "total_veh"})
    m["from_arm"] = ""
    m["to_arm"] = ""
    m["edge"] = ""
    m["include"] = True
    return m.sort_values(["junction", "kind", "movement"],
                         key=lambda s: s.map(_natkey) if s.name == "movement" else s).reset_index(drop=True)


def _natkey(v):
    parts = []
    for p in str(v).replace("-", ".").split("."):
        parts.append("%08d" % int(p) if p.isdigit() else p)
    return ".".join(parts)


def autofill_in_order(mapping, junction, ins, outs, include_uturns=True):
    """Fill a junction's turning movements in a fixed order: each IN arm (clockwise from N) to
    each OUT arm (clockwise, starting with the arm after it). Only a starting point: check it
    against the survey movement diagram."""
    pairs = []
    for a in ins:
        ordered = sorted(outs, key=lambda o: (o["bearing"] - a["bearing"]) % 360)
        for o in ordered:
            same_road = abs(((o["bearing"] - a["bearing"] + 180) % 360) - 180) < 20
            if same_road and not include_uturns:
                continue
            pairs.append((a["label"], o["label"]))
    m = mapping.copy()
    idx = m.index[(m.junction == junction) & (m.kind == "turn")]
    for i, k in zip(idx, range(len(pairs))):
        m.at[i, "from_arm"], m.at[i, "to_arm"] = pairs[k]
    return m


def relations(mapping):
    """Mapping rows -> list of dicts {junction, movement, kind, from, to | edge}."""
    rel = []
    for _, r in mapping.iterrows():
        if not bool(r.get("include", True)):
            continue
        if r["kind"] == "link":
            e = label_edge(r.get("edge")) or (str(r.get("edge")).strip() or None)
            if e:
                rel.append({"junction": r["junction"], "movement": str(r["movement"]), "kind": "link", "edge": e})
        else:
            f, t = label_edge(r.get("from_arm")), label_edge(r.get("to_arm"))
            if f and t:
                rel.append({"junction": r["junction"], "movement": str(r["movement"]), "kind": "turn",
                            "from": f, "to": t})
    return rel


def check(net, mapping, max_gap=5):
    """Problems per mapped movement (edge missing, turn not possible)."""
    probs = []
    for r in relations(mapping):
        if r["kind"] == "link":
            if not net.hasEdge(r["edge"]):
                probs.append((r["junction"], r["movement"], "edge %s is not in the network" % r["edge"]))
        else:
            if not net.hasEdge(r["from"]) or not net.hasEdge(r["to"]):
                probs.append((r["junction"], r["movement"], "an arm edge is not in the network"))
            elif not possible_turns(net, r["from"], r["to"], max_gap):
                probs.append((r["junction"], r["movement"],
                              "no connection from %s to %s (turn not allowed in the network)" % (r["from"], r["to"])))
    return pd.DataFrame(probs, columns=["junction", "movement", "problem"])
