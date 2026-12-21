"""Turn 15-minute counts into SUMO vehicles whose routes reproduce the counts (count-based OD).

Steps
1. candidate routes: shortest and randomised routes between all boundary edges, plus routes
   forced through every counted movement (so U-turns and rare turns have candidates);
2. counts files: one edgeRelation (turn) / edge (link) file per vehicle class and 15 min interval,
   with a warm-up interval before the simulation start;
3. SUMO routeSampler per class picks routes so that every counted movement in every interval
   is matched as closely as possible; the result is one route file with typed vehicles;
4. fit report: GEH and R2 of sampled counts against the survey, per movement and interval.
"""
import math
import os
import random
import xml.etree.ElementTree as ET
from collections import defaultdict
from xml.sax.saxutils import quoteattr

import pandas as pd

from . import env


# --------------------------------------------------------------------------- boundary edges
def boundary_edges(net, vclass="passenger"):
    src, snk = [], []
    for e in net.getEdges():
        if e.getFunction() == "internal" or not e.allows(vclass):
            continue
        frm, to = e.getFromNode(), e.getToNode()
        inc = [i for i in e.getIncoming() if i.getFromNode() != to]
        out = [o for o in e.getOutgoing() if o.getToNode() != frm]
        if not inc:
            src.append(e.getID())
        if not out:
            snk.append(e.getID())
    return src, snk


def _reach(net, edge_id, forward=True, limit=4000):
    start = net.getEdge(edge_id)
    seen = {start}
    stack = [start]
    while stack and len(seen) < limit:
        e = stack.pop()
        nxt = e.getOutgoing() if forward else e.getIncoming()
        for o in nxt:
            if o not in seen and o.getFunction() != "internal":
                seen.add(o)
                stack.append(o)
    return {e.getID() for e in seen}


def candidate_routes(net_path, relations, work, max_pairs=8000, per_relation=8, seed=42, log=None):
    """Write work/candidates.rou.xml and return the number of distinct routes."""
    from . import network
    net = network.read(net_path, programs=False)
    rnd = random.Random(seed)
    src, snk = boundary_edges(net)
    if not src or not snk:
        raise RuntimeError("The network has no boundary edges where traffic can enter or leave.")
    pairs = [(a, b) for a in src for b in snk if a != b]
    if len(pairs) > max_pairs:
        pairs = rnd.sample(pairs, max_pairs)
    trips = []
    for k, (a, b) in enumerate(pairs):
        trips.append('<trip id="p%d" depart="0" from=%s to=%s/>' % (k, quoteattr(a), quoteattr(b)))
    srcset, snkset = set(src), set(snk)
    for k, r in enumerate(relations):
        first = r["edge"] if r["kind"] == "link" else r["from"]
        last = r["edge"] if r["kind"] == "link" else r["to"]
        if not net.hasEdge(first) or not net.hasEdge(last):
            continue
        ups = sorted(_reach(net, first, forward=False) & srcset)
        dns = sorted(_reach(net, last, forward=True) & snkset)
        if not ups or not dns:
            continue
        for j in range(per_relation):
            a = rnd.choice(ups)
            b = rnd.choice(dns)
            via = first if r["kind"] == "link" else "%s %s" % (first, last)
            via_e = [v for v in via.split() if v not in (a, b)]
            trips.append('<trip id="m%d_%d" depart="0" from=%s to=%s%s/>'
                         % (k, j, quoteattr(a), quoteattr(b), (' via="%s"' % " ".join(via_e)) if via_e else ""))
    tp = os.path.join(work, "candidate_trips.xml")
    with open(tp, "w") as fh:
        fh.write("<routes>\n" + "\n".join(trips) + "\n</routes>\n")
    routes = set()
    for i, rf in enumerate([0.0, 1.5, 3.0]):
        out = os.path.join(work, "cand_%d.rou.xml" % i)
        cmd = [env.binary("duarouter"), "-n", net_path, "--route-files", tp, "-o", out, "--ignore-errors", "true",
               "--no-warnings", "true", "--seed", str(seed + i), "--no-step-log", "true"]
        if rf:
            cmd += ["--weights.random-factor", str(rf)]
        env.run(cmd, log=log)
        if os.path.exists(out):
            for _, el in ET.iterparse(out):
                if el.tag == "route" and el.get("edges"):
                    routes.add(el.get("edges"))
                el.clear()
    if not routes:
        raise RuntimeError("No routes could be built. Check that the network is connected.")
    cp = os.path.join(work, "candidates.rou.xml")
    with open(cp, "w") as fh:
        fh.write("<routes>\n")
        for k, ed in enumerate(sorted(routes)):
            fh.write('  <route id="c%d" edges="%s"/>\n' % (k, ed))
        fh.write("</routes>\n")
    return len(routes)


# --------------------------------------------------------------------------- counts files
def interval_table(tidy, relations, begin_min, end_min, warmup_min=15):
    """Counts per relation, class and interval inside [begin, end), plus the warm-up interval.

    Returns DataFrame: key, kind, from, to, edge, vclass, b, e (seconds), count, warmup(bool)."""
    rel_by_key = {(r["junction"], str(r["movement"])): r for r in relations}
    t = tidy[(tidy.t0 >= begin_min) & (tidy.t0 < end_min)].copy()
    t["movement"] = t["movement"].astype(str)
    rows = []
    for (j, m, cls, t0, t1), cnt in t.groupby(["junction", "movement", "vclass", "t0", "t1"])["count"].sum().items():
        r = rel_by_key.get((j, m))
        if r is None:
            continue
        rows.append(dict(key="%s|%s" % (j, m), kind=r["kind"], frm=r.get("from"), to=r.get("to"), edge=r.get("edge"),
                         vclass=cls, b=int(t0 * 60), e=int(t1 * 60), count=float(cnt), warmup=False))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    if warmup_min > 0:
        first = df[df.b == df.b.min()].copy()
        dur = (first.e - first.b).iloc[0]
        first["count"] = first["count"] * (warmup_min * 60.0 / dur)
        first["e"] = first["b"]
        first["b"] = first["b"] - warmup_min * 60
        first["warmup"] = True
        df = pd.concat([first, df], ignore_index=True)
    return df


def write_counts(df_cls, turn_path, edge_path):
    """Write routeSampler inputs for one class. Returns (has_turns, has_edges)."""
    ht = he = False
    with open(turn_path, "w") as ft, open(edge_path, "w") as fe:
        ft.write("<data>\n")
        fe.write("<data>\n")
        for (b, e), g in df_cls.groupby(["b", "e"]):
            ft.write('  <interval id="i%d" begin="%d" end="%d">\n' % (b, b, e))
            fe.write('  <interval id="i%d" begin="%d" end="%d">\n' % (b, b, e))
            agg_t = g[g.kind == "turn"].groupby(["frm", "to"])["count"].sum()
            for (f, t), c in agg_t.items():
                ft.write('    <edgeRelation from=%s to=%s count="%d"/>\n' % (quoteattr(f), quoteattr(t), round(c)))
                ht = True
            agg_e = g[g.kind == "link"].groupby("edge")["count"].sum()
            for ed, c in agg_e.items():
                fe.write('    <edge id=%s count="%d"/>\n' % (quoteattr(ed), round(c)))
                he = True
            ft.write("  </interval>\n")
            fe.write("  </interval>\n")
        ft.write("</data>\n")
        fe.write("</data>\n")
    return ht, he


def build(net_path, tidy, relations, classes, begin_min, end_min, work, warmup_min=15, seed=42,
          optimize=True, max_gap=5, progress=None, log=None):
    """Full demand build. Returns dict with paths and the fit table."""
    os.makedirs(work, exist_ok=True)
    if progress:
        progress(0.05, "Building candidate routes")
    n_routes = candidate_routes(net_path, relations, work, seed=seed, log=log)
    df = interval_table(tidy, relations, begin_min, end_min, warmup_min)
    if df.empty:
        raise RuntimeError("No mapped counts fall in the simulation period.")
    outs = []
    cls_list = [c for c in classes if c in set(df.vclass)]
    for i, cls in enumerate(cls_list):
        g = df[df.vclass == cls]
        if g["count"].sum() < 0.5:
            continue
        if progress:
            progress(0.1 + 0.8 * i / max(1, len(cls_list)), "Matching counts for %s" % cls)
        tp = os.path.join(work, "turns_%s.xml" % cls)
        ep = os.path.join(work, "edges_%s.xml" % cls)
        ht, he = write_counts(g, tp, ep)
        out = os.path.join(work, "sampled_%s.rou.xml" % cls)
        args = ["-r", os.path.join(work, "candidates.rou.xml"), "-o", out, "--prefix", cls + "_",
                "-a", 'type="%s" departLane="best" departSpeed="max"' % cls, "--seed", str(seed),
                "--turn-max-gap", str(max_gap), "--mismatch-output", os.path.join(work, "mismatch_%s.xml" % cls),
                "--turn-attribute", "count", "--edgedata-attribute", "count", "--min-count", "1"]
        if ht:
            args += ["-t", tp]
        if he:
            args += ["-d", ep]
        if optimize:
            args += ["--optimize", "full"]
        code, outp = env.run_tool("routeSampler.py", args, log=log)
        if code != 0 and optimize:      # LP failed (e.g. scipy missing): plain sampling
            args = [a for a in args if a not in ("--optimize", "full")]
            code, outp = env.run_tool("routeSampler.py", args, log=log)
        if code != 0 or not os.path.exists(out):
            raise RuntimeError("routeSampler failed for class %s:\n%s" % (cls, outp[-1500:]))
        outs.append(out)
    if progress:
        progress(0.92, "Merging classes")
    merged = os.path.join(work, "base.rou.xml")
    n_veh = merge_routes(outs, merged)
    fit = fit_table(df, read_vehicles(merged), max_gap=max_gap)
    fit.to_csv(os.path.join(work, "fit_intervals.csv"), index=False)
    return {"routes": merged, "vehicles": n_veh, "candidates": n_routes, "fit": fit, "counts": df}


def merge_routes(files, out):
    vehs = []
    for f in files:
        for _, el in ET.iterparse(f):
            if el.tag == "vehicle":
                r = el.find("route")
                vehs.append((float(el.get("depart")), el.get("id"), dict(el.attrib), r.get("edges") if r is not None else ""))
                el.clear()
    vehs.sort()
    with open(out, "w") as fh:
        fh.write("<routes>\n")
        for dep, vid, att, edges in vehs:
            a = " ".join("%s=%s" % (k, quoteattr(v)) for k, v in att.items())
            fh.write('  <vehicle %s>\n    <route edges="%s"/>\n  </vehicle>\n' % (a, edges))
        fh.write("</routes>\n")
    return len(vehs)


def read_vehicles(path, exit_times=False):
    """Yield-free reader: list of (id, type, depart, edges list, times list or None)."""
    res = []
    for _, el in ET.iterparse(path):
        if el.tag == "vehicle":
            r = el.find("route")
            if r is None:
                rd = el.find("routeDistribution")
                r = rd.findall("route")[-1] if rd is not None else None
            if r is not None and r.get("edges"):
                edges = r.get("edges").split()
                times = None
                if exit_times and r.get("exitTimes"):
                    times = [float(x) for x in r.get("exitTimes").split()]
                res.append((el.get("id"), el.get("type"), float(el.get("depart", 0) or 0), edges, times))
            el.clear()
    return res


def count_relations(vehicles, rels, intervals, max_gap=5, use_exit=False):
    """Count vehicles per relation key and interval.

    rels: list of (key, kind, from, to, edge); intervals: sorted list of (b, e) seconds.
    use_exit: time = exit time of the from-edge (simulated); else depart time (sampled)."""
    import bisect
    starts = [b for b, _ in intervals]
    turn_idx = defaultdict(list)
    link_idx = defaultdict(list)
    for key, kind, f, t, ed in rels:
        if kind == "turn":
            turn_idx[f].append((key, t))
        else:
            link_idx[ed].append(key)
    counts = defaultdict(float)
    for vid, vtype, dep, edges, times in vehicles:
        for i, e in enumerate(edges):
            if e in link_idx or e in turn_idx:
                tt = times[i] if (use_exit and times) else dep
                k = bisect.bisect_right(starts, tt) - 1
                if k < 0 or tt >= intervals[k][1]:
                    continue
                for key in link_idx.get(e, []):
                    counts[(key, k, vtype)] += 1
                for key, to in turn_idx.get(e, []):
                    if to in edges[i + 1:i + 2 + max_gap]:
                        counts[(key, k, vtype)] += 1
    return counts


def fit_table(df_counts, vehicles, max_gap=5, use_exit=False):
    """Observed vs modelled per relation key and interval (vehicles, all classes)."""
    obs = df_counts[~df_counts.warmup].groupby(["key", "kind", "frm", "to", "edge", "b", "e"], dropna=False)["count"].sum().reset_index()
    intervals = sorted({(int(b), int(e)) for b, e in zip(obs.b, obs.e)})
    rels = obs.drop_duplicates("key")[["key", "kind", "frm", "to", "edge"]]
    rels = [tuple(None if (isinstance(v, float) and math.isnan(v)) else v for v in r) for r in rels.itertuples(index=False)]
    cnt = count_relations(vehicles, rels, intervals, max_gap=max_gap, use_exit=use_exit)
    tot = defaultdict(float)
    for (key, k, vt), v in cnt.items():
        tot[(key, k)] += v
    ix = {iv: k for k, iv in enumerate(intervals)}
    obs["model"] = [tot.get((key, ix[(int(b), int(e))]), 0.0) for key, b, e in zip(obs.key, obs.b, obs.e)]
    obs = obs.rename(columns={"count": "observed"})
    return obs


def geh(m, c):
    if m + c <= 0:
        return 0.0
    return math.sqrt(2 * (m - c) ** 2 / (m + c))


def fit_summary(fit, a0_s=None, a1_s=None):
    """Per movement hourly flows over [a0, a1) (seconds) with GEH; plus overall stats."""
    f = fit.copy()
    if a0_s is not None:
        f = f[(f.b >= a0_s) & (f.b < a1_s)]
    hours = max(1e-9, (f.e.max() - f.b.min()) / 3600.0) if len(f) else 1
    g = f.groupby(["key", "kind"], as_index=False)[["observed", "model"]].sum()
    g["observed_vph"] = g.observed / hours
    g["model_vph"] = g.model / hours
    g["GEH"] = [geh(m, c) for m, c in zip(g.model_vph, g.observed_vph)]
    g["junction"] = g.key.str.split("|").str[0]
    g["movement"] = g.key.str.split("|").str[1]
    g = g[["junction", "movement", "kind", "observed_vph", "model_vph", "GEH"]]
    n = len(g)
    ok = int((g.GEH < 5).sum())
    x, y = f.observed.values, f.model.values
    r2 = None
    if len(x) > 2 and x.std() > 0:
        r = pd.Series(x).corr(pd.Series(y))
        r2 = float(r * r)
    stats = {"movements": n, "geh_lt5": ok, "geh_lt5_pct": round(100.0 * ok / n, 1) if n else 0,
             "r2_15min": round(r2, 3) if r2 is not None else None,
             "observed_total": round(float(x.sum())), "model_total": round(float(y.sum()))}
    return g.round(2), stats
