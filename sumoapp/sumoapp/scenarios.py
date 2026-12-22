"""Scenario definitions and building the input files of one scenario.

A scenario is a dict; every part is optional, so the six scenario types combine freely:
  name
  growth_pct            demand growth applied to the base vehicles, % (all classes)
  growth_by_class       {class key: %} overrides growth_pct for a class
  net_edits             list of network edits (see network.apply_edits): widening = "lanes",
                        new link = "add_link", closure / one-way = "close", junction type
  tls                   {tls id: {"phases": [[duration, state], ...], "offset": s}}  signal timing
  extra_demand          list of generators (new development trips, event traffic):
                        {name, in_edge, out_edge, in_vph, out_vph, begin, end (min after midnight),
                         classes {key: share}, origins: "base" | {edge: weight}}
  fixed_routes          list of fixed routes (shuttles, buses): {name, vtype, edges [start, via.., end],
                        begin, end (min), vph, stops [{edge, duration}]}
  rerouting             share of vehicles (0-1) that may re-route during the run
"""
import copy
import math
import os
import random
import shutil
import xml.etree.ElementTree as ET
from collections import Counter
from xml.sax.saxutils import quoteattr

from . import network, vtypes

SCENARIO_TYPES = {
    "Demand growth %": "growth",
    "New development trips": "development",
    "Road widening": "widening",
    "New link or closure": "links",
    "Signal timing change": "signals",
    "Special event (e.g. aero show)": "event",
}


def new_scenario(name):
    return {"name": name, "growth_pct": 0.0, "growth_by_class": {}, "net_edits": [], "tls": {}, "police": {},
            "extra_demand": [], "fixed_routes": [], "rerouting": None, "notes": ""}


def describe(s):
    parts = []
    if s.get("growth_pct") or s.get("growth_by_class"):
        parts.append("growth %+.0f %%" % float(s.get("growth_pct") or 0))
    k = Counter(e["kind"] for e in s.get("net_edits", []))
    if k.get("lanes"):
        parts.append("%d widened edges" % k["lanes"])
    if k.get("add_link"):
        parts.append("%d new links" % k["add_link"])
    if k.get("close"):
        parts.append("%d closures" % k["close"])
    if k.get("speed"):
        parts.append("%d speed changes" % k["speed"])
    if k.get("node_type"):
        parts.append("%d junction control changes" % k["node_type"])
    if s.get("tls"):
        parts.append("%d signal timings" % len(s["tls"]))
    pol = [k for k, v in (s.get("police") or {}).items() if v and v.get("enabled", True)]
    if pol:
        parts.append("police control at %d signals" % len(pol))
    off = [k for k, v in (s.get("police") or {}).items() if v and not v.get("enabled", True)]
    if off:
        parts.append("fixed signals instead of police at %d" % len(off))
    if s.get("extra_demand"):
        tot = sum(float(d.get("in_vph", 0)) + float(d.get("out_vph", 0)) for d in s["extra_demand"])
        parts.append("%d extra demand blocks (%.0f veh/h)" % (len(s["extra_demand"]), tot))
    if s.get("fixed_routes"):
        parts.append("%d fixed routes" % len(s["fixed_routes"]))
    return ", ".join(parts) or "same as base"


# --------------------------------------------------------------------------- demand processing
def _vehicles(path):
    out = []
    for _, el in ET.iterparse(path):
        if el.tag == "vehicle":
            r = el.find("route")
            out.append((dict(el.attrib), r.get("edges").split() if r is not None else []))
            el.clear()
    return out


def scale_and_repair(base_routes, out_path, net, growth_pct=0.0, growth_by_class=None, seed=1, jitter_s=450):
    """Apply growth and convert routes that use removed edges into trips. Returns stats."""
    rnd = random.Random(seed)
    vehs = _vehicles(base_routes)
    growth_by_class = growth_by_class or {}
    rows = []
    stats = Counter()
    for att, edges in vehs:
        g = float(growth_by_class.get(att.get("type"), growth_pct) or 0) / 100.0
        f = 1.0 + g
        n = int(math.floor(f)) + (1 if rnd.random() < f - math.floor(f) else 0)
        for k in range(n):
            a = dict(att)
            if k > 0:
                a["id"] = "%s_g%d" % (att["id"], k)
                a["depart"] = "%.2f" % max(0.0, float(att["depart"]) + rnd.uniform(-jitter_s, jitter_s))
                stats["added"] += 1
            rows.append((float(a["depart"]), a, edges))
        if n == 0:
            stats["removed"] += 1
    rows.sort(key=lambda r: r[0])
    with open(out_path, "w") as fh:
        fh.write("<routes>\n")
        for dep, a, edges in rows:
            ok = all(net.hasEdge(e) for e in edges)
            attr = " ".join("%s=%s" % (k, quoteattr(v)) for k, v in a.items())
            if ok:
                fh.write('  <vehicle %s><route edges="%s"/></vehicle>\n' % (attr, " ".join(edges)))
                continue
            keep = [e for e in edges if net.hasEdge(e)]
            if len(keep) >= 1 and keep[0] != keep[-1]:
                fh.write('  <trip %s from=%s to=%s/>\n' % (attr, quoteattr(keep[0]), quoteattr(keep[-1])))
                stats["rerouted"] += 1
            else:
                stats["dropped"] += 1
        fh.write("</routes>\n")
    stats["vehicles"] = len(rows) - stats["dropped"]
    return dict(stats)


def _boundary_weights(vehs, net):
    o, d = Counter(), Counter()
    for att, edges in vehs:
        if edges:
            if net.hasEdge(edges[0]):
                o[edges[0]] += 1
            if net.hasEdge(edges[-1]):
                d[edges[-1]] += 1
    return o, d


def _pick(weights, rnd):
    tot = sum(weights.values())
    x = rnd.uniform(0, tot)
    acc = 0
    for k, v in weights.items():
        acc += v
        if acc >= x:
            return k
    return next(iter(weights))


def extra_trips(blocks, base_routes, net, class_mix, seed=1):
    """Trips for new-development / event blocks. Returns (xml lines, stats)."""
    rnd = random.Random(seed)
    vehs = _vehicles(base_routes)
    o_w, d_w = _boundary_weights(vehs, net)
    lines = []
    st = Counter()
    for bi, b in enumerate(blocks):
        mix = {k: float(v) for k, v in (b.get("classes") or class_mix).items() if float(v) > 0}
        if not mix:
            mix = {"car": 1.0}
        t0, t1 = float(b.get("begin", 0)) * 60, float(b.get("end", 0)) * 60
        hours = max(0.0, (t1 - t0) / 3600.0)
        orig = b.get("origins") or "base"
        ow = o_w if orig == "base" else Counter({k: float(v) for k, v in orig.items() if net.hasEdge(k)})
        dw = d_w if orig == "base" else Counter({k: float(v) for k, v in (b.get("destinations") or orig).items()
                                                  if net.hasEdge(k)})
        for direction, edge_key, vph in (("in", "in_edge", b.get("in_vph", 0)), ("out", "out_edge", b.get("out_vph", 0))):
            edge = b.get(edge_key)
            n = int(round(float(vph or 0) * hours))
            if n <= 0 or not edge:
                continue
            if not net.hasEdge(edge):
                st["missing_edge"] += n
                continue
            for k in range(n):
                cls = _pick(mix, rnd)
                dep = rnd.uniform(t0, t1)
                if direction == "in":
                    frm, to = _pick(ow, rnd), edge
                else:
                    frm, to = edge, _pick(dw, rnd)
                if frm == to:
                    continue
                lines.append((dep, '  <trip id="x%d_%s_%d" type="%s" depart="%.2f" from=%s to=%s departLane="best" departSpeed="max"/>'
                              % (bi, direction, k, cls, dep, quoteattr(frm), quoteattr(to))))
                st[direction] += 1
    lines.sort(key=lambda x: x[0])
    return [l for _, l in lines], dict(st)


def fixed_route_xml(routes, net, vtype_table):
    """Routes + flows (+ stops) for fixed routes. Returns (xml lines, problems)."""
    vc = {r["key"]: r["vClass"] for _, r in vtype_table.iterrows()}
    lines, probs = [], []
    for i, fr in enumerate(routes):
        edges = [e for e in fr.get("edges", []) if e]
        if len(edges) < 1:
            continue
        missing = [e for e in edges if not net.hasEdge(e)]
        if missing:
            probs.append("Fixed route %s: edges not in this network: %s" % (fr.get("name"), ", ".join(missing)))
            continue
        path = [edges[0]]
        ok = True
        for a, b in zip(edges[:-1], edges[1:]):
            p, _ = net.getShortestPath(net.getEdge(a), net.getEdge(b), vClass=vc.get(fr.get("vtype"), "bus"))
            if not p:
                probs.append("Fixed route %s: no path from %s to %s" % (fr.get("name"), a, b))
                ok = False
                break
            path += [e.getID() for e in p[1:]]
        if not ok:
            continue
        rid = "fixed_%d" % i
        lines.append('  <route id="%s" edges="%s"/>' % (rid, " ".join(path)))
        vph = float(fr.get("vph", 0) or 0)
        if vph <= 0:
            continue
        stops = []
        pos = 0
        for s in fr.get("stops", []) or []:
            e = s.get("edge")
            if e in path[pos:]:
                pos = path.index(e, pos)
                lane = net.getEdge(e).getLanes()[0]
                stops.append('    <stop lane="%s" endPos="%.1f" duration="%.0f"/>'
                             % (lane.getID(), max(1.0, lane.getLength() - 1.0), float(s.get("duration", 30))))
            else:
                probs.append("Fixed route %s: stop edge %s is not on the route (or out of order)" % (fr.get("name"), e))
        lines.append('  <flow id="fixed_%d_%s" type="%s" route="%s" begin="%.0f" end="%.0f" period="%.2f" departLane="best">'
                     % (i, _safe(fr.get("name", "")), fr.get("vtype", "bus"), rid, float(fr["begin"]) * 60,
                        float(fr["end"]) * 60, 3600.0 / vph))
        lines += stops
        lines.append("  </flow>")
    return lines, probs


def _safe(s):
    return "".join(c if c.isalnum() else "_" for c in str(s))[:30]


def class_mix_from_counts(tidy, begin_min, end_min):
    t = tidy[(tidy.t0 >= begin_min) & (tidy.t0 < end_min) & (tidy.kind == "turn")]
    s = t.groupby("vclass")["count"].sum()
    tot = s.sum()
    return {k: round(float(v / tot), 4) for k, v in s.items()} if tot > 0 else {"car": 1.0}


def build(scen, base_net, base_routes, out_dir, vtype_table, class_mix, base_tls=None, base_fixed=None,
          lefthand=True, seed=1, log=None, base_police=None):
    """Write net.net.xml, demand.rou.xml, extra.rou.xml, fixed.rou.xml, vtypes.add.xml, tls.add.xml."""
    os.makedirs(out_dir, exist_ok=True)
    rep = {"warnings": []}
    net_path = os.path.join(out_dir, "net.net.xml")
    w = network.apply_edits(base_net, scen.get("net_edits", []), net_path, lefthand=lefthand, log=log)
    rep["warnings"] += [x for x in w if "connection" not in x.lower()][:10]
    net = network.read(net_path)
    tls = copy.deepcopy(base_tls or {})
    tls.update(scen.get("tls") or {})
    rep["warnings"] += network.signal_programs_xml(net, tls, os.path.join(out_dir, "tls.add.xml"))
    from . import police
    pol = copy.deepcopy(base_police or {})
    pol.update(scen.get("police") or {})
    rep["warnings"] += police.write_runtime(net, pol, os.path.join(out_dir, "police.json"), lefthand=lefthand)
    rep["police"] = sorted(k for k, v in pol.items() if v and v.get("enabled", True))
    vtypes.write_vtypes(vtype_table, os.path.join(out_dir, "vtypes.add.xml"))
    rep["demand"] = scale_and_repair(base_routes, os.path.join(out_dir, "demand.rou.xml"), net,
                                     scen.get("growth_pct", 0) or 0, scen.get("growth_by_class") or {}, seed=seed)
    lines, st = extra_trips(scen.get("extra_demand") or [], base_routes, net, class_mix, seed=seed)
    rep["extra"] = st
    with open(os.path.join(out_dir, "extra.rou.xml"), "w") as fh:
        fh.write("<routes>\n" + "\n".join(lines) + "\n</routes>\n")
    fl, probs = fixed_route_xml((base_fixed or []) + (scen.get("fixed_routes") or []), net, vtype_table)
    rep["warnings"] += probs
    with open(os.path.join(out_dir, "fixed.rou.xml"), "w") as fh:
        fh.write("<routes>\n" + "\n".join(fl) + "\n</routes>\n")
    return rep


def copy_scenario(s, name):
    c = copy.deepcopy(s)
    c["name"] = name
    return c
