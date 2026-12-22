"""Read SUMO outputs of a run and build the result tables; compare scenarios with the base.

Measures (analysis period = the hour or window chosen in the project):
  network     trips, completed, VKT, VHT, mean speed, total delay (veh-h), mean delay, travel time,
              vehicles still in the network / waiting to enter at the end, teleports
  junctions   per counted junction and approach: volume (veh/h, PCU/h), delay (s/veh, over the
              last `approach_m` metres), queue (mean and max, m), LOS, V/C
  links       per edge: volume, PCU/h, speed, travel time, delay, V/C, LOS (V/C bands)
  movements   simulated against counted flows per movement, GEH
  fixed routes / extra demand  trips, travel time and delay per route or block
Notes on method (also printed in the Excel):
  * LOS by delay uses the HCM thresholds (signalised or unsignalised by the junction type);
  * V/C at an approach = PCU/h / (525 x approach width x g/C) (IRC:SP:41 saturation flow);
  * link V/C = PCU/h / (lanes x capacity per lane for the road type; editable);
  * queue = length of stopped vehicles from the stop line, extended upstream while the
    downstream edge is at least 90 % full, sampled every 10 s.
"""
import math
import os
import xml.etree.ElementTree as ET
from collections import defaultdict

import pandas as pd

from . import demand, mapping, network

LOS_SIGNAL = [(10, "A"), (20, "B"), (35, "C"), (55, "D"), (80, "E")]
LOS_UNSIG = [(10, "A"), (15, "B"), (25, "C"), (35, "D"), (50, "E")]
LOS_VC = [(0.6, "A"), (0.7, "B"), (0.8, "C"), (0.9, "D"), (1.0, "E")]
DEFAULT_CAP = {"motorway": 2000, "trunk": 1800, "primary": 1800, "secondary": 1500, "tertiary": 1200,
               "other": 900}


def los(value, bands):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    for lim, l in bands:
        if value <= lim:
            return l
    return "F"


def _float(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


# --------------------------------------------------------------------------- readers
def read_tripinfo(path):
    rows = []
    for _, el in ET.iterparse(path):
        if el.tag == "tripinfo":
            g = el.get
            rows.append((g("id"), g("vType"), _float(g("depart")), _float(g("arrival"), -1), _float(g("duration")),
                         _float(g("routeLength")), _float(g("timeLoss")), _float(g("waitingTime")),
                         _float(g("departDelay")), g("arrival") in (None, "-1", "-1.00")))
            el.clear()
    return pd.DataFrame(rows, columns=["id", "vtype", "depart", "arrival", "duration", "length_m", "timeloss",
                                       "waiting", "depart_delay", "unfinished"])


def read_edgedata(path):
    rows = []
    b = e = None
    for ev, el in ET.iterparse(path, events=("start", "end")):
        if ev == "start" and el.tag == "interval":
            b, e = _float(el.get("begin")), _float(el.get("end"))
        elif ev == "end" and el.tag == "edge":
            d = {k: _float(v) if k != "id" else v for k, v in el.attrib.items()}
            d["begin"], d["end"] = b, e
            rows.append(d)
            el.clear()
    return pd.DataFrame(rows)


def read_queues(path, a0, a1):
    """{lane: list of queue lengths per sample} inside [a0, a1), and the number of samples."""
    q = defaultdict(list)
    n = 0
    t = None
    for ev, el in ET.iterparse(path, events=("start", "end")):
        if ev == "start" and el.tag == "data":
            t = _float(el.get("timestep"))
            if a0 <= t < a1:
                n += 1
        elif ev == "end" and el.tag == "lane":
            if t is not None and a0 <= t < a1:
                q[el.get("id")].append((n, _float(el.get("queueing_length"))))
            el.clear()
        elif ev == "end" and el.tag == "data":
            el.clear()
    return q, n


def read_stats(path):
    out = {}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, FileNotFoundError):
        return out
    for tag in ("vehicles", "teleports", "vehicleTripStatistics", "safety"):
        el = root.find(tag)
        if el is not None:
            for k, v in el.attrib.items():
                out["%s_%s" % (tag, k)] = _float(v)
    return out


def read_summary(path):
    rows = []
    for _, el in ET.iterparse(path):
        if el.tag == "step":
            t = _float(el.get("time"))
            if int(t) % 60 == 0 and abs(t - int(t)) < 1e-6:
                rows.append({"time": t, "running": _float(el.get("running")), "waiting": _float(el.get("waiting")),
                             "halting": _float(el.get("halting")), "mean_speed_kmh": _float(el.get("meanSpeed")) * 3.6,
                             "arrived": _float(el.get("arrived")), "teleports": _float(el.get("teleports"))})
            el.clear()
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- helpers
def _cap_per_lane(edge, caps):
    t = (edge.getType() or "").split(".")[-1].replace("_link", "")
    return float(caps.get(t, caps.get("other", 900)))


def approach_chain(net, edge_id, max_m=250):
    """The approach edge and the edges upstream of it (main line) up to max_m metres."""
    e = net.getEdge(edge_id)
    chain = [e]
    tot = e.getLength()
    while tot < max_m:
        inc = [i for i in e.getIncoming() if i.getFromNode() != e.getToNode() and i not in chain]
        if len(inc) == 0:
            break
        same = [i for i in inc if (i.getName() or "") == (e.getName() or "")] or inc
        nxt = max(same, key=lambda i: i.getLaneNumber() * 1000 + i.getLength())
        if len(nxt.getToNode().getIncoming()) > 2 and len(chain) > 0 and nxt.getToNode() != e.getFromNode():
            break
        chain.append(nxt)
        tot += nxt.getLength()
        e = nxt
    return chain


def green_ratio(net, tls_prog, edge_id):
    """g/C for links leaving edge_id at a signal; None if not signalised."""
    node = net.getEdge(edge_id).getToNode()
    if not tls_prog:
        return None
    for tid, prog in tls_prog.items():
        try:
            links = network.tls_link_edges(net, tid)
        except KeyError:
            continue
        idx = [i for i, (f, t, d) in links.items() if f == edge_id]
        if not idx:
            continue
        cyc = sum(d for d, s, *_ in prog["phases"])
        if cyc <= 0:
            return None
        g = sum(d for d, s, *_ in prog["phases"] if any(i < len(s) and s[i] in "Gg" for i in idx))
        return g / cyc
    return None


def effective_programs(net, scen_dir):
    progs = network.tls_programs(net)
    p = os.path.join(scen_dir, "tls.add.xml")
    if os.path.exists(p):
        try:
            for tl in ET.parse(p).getroot().iter("tlLogic"):
                ph = [(float(x.get("duration")), x.get("state"), "") for x in tl.iter("phase")]
                if tl.get("id") in progs and ph:
                    progs[tl.get("id")]["phases"] = ph
        except ET.ParseError:
            pass
    return progs


def edge_type_counts(vehicles, a0, a1):
    """{(edge, vtype): vehicles leaving the edge in [a0, a1)} from vehroutes with exit times."""
    c = defaultdict(float)
    for vid, vt, dep, edges, times in vehicles:
        if not times:
            continue
        for e, t in zip(edges, times):
            if a0 <= t < a1:
                c[(e, vt)] += 1
    return c


# --------------------------------------------------------------------------- one run
def analyse_run(run_dir, scen_dir, net, junctions, relations, counts_df, pcu, a0, a1, caps=None,
                approach_m=250, max_gap=5):
    caps = caps or DEFAULT_CAP
    hours = (a1 - a0) / 3600.0
    res = {}
    ti = read_tripinfo(os.path.join(run_dir, "tripinfo.xml"))
    tp = ti[(ti.depart >= a0) & (ti.depart < a1)]
    st = read_stats(os.path.join(run_dir, "stats.xml"))
    sm = read_summary(os.path.join(run_dir, "summary.xml"))
    end_row = sm.iloc[-1] if len(sm) else None
    vkt = tp.length_m.sum() / 1000.0
    vht = tp.duration.sum() / 3600.0
    res["network"] = pd.DataFrame([
        ("Trips starting in the analysis period", len(tp), "veh"),
        ("Trips completed", int((~tp.unfinished).sum()), "veh"),
        ("Trips not completed by the end", int(tp.unfinished.sum()), "veh"),
        ("Vehicle-km travelled (VKT)", vkt, "veh-km"),
        ("Vehicle-hours travelled (VHT)", vht, "veh-h"),
        ("Mean speed", vkt / vht if vht > 0 else 0, "km/h"),
        ("Total delay (time lost)", tp.timeloss.sum() / 3600.0, "veh-h"),
        ("Mean delay per vehicle", tp.timeloss.mean() if len(tp) else 0, "s/veh"),
        ("Mean travel time", tp.duration.mean() if len(tp) else 0, "s"),
        ("Mean wait to enter the network", tp.depart_delay.mean() if len(tp) else 0, "s/veh"),
        ("Vehicles in the network at the end", float(end_row["running"]) if end_row is not None else 0, "veh"),
        ("Vehicles waiting to enter at the end", float(end_row["waiting"]) if end_row is not None else 0, "veh"),
        ("Teleports (whole run)", st.get("teleports_total", 0), "veh"),
    ], columns=["measure", "value", "unit"])
    res["timeline"] = sm

    vehs = demand.read_vehicles(os.path.join(run_dir, "vehroutes.xml"), exit_times=True)
    etc = edge_type_counts(vehs, a0, a1)
    pcu_edge = defaultdict(float)
    veh_edge = defaultdict(float)
    for (e, vt), n in etc.items():
        pcu_edge[e] += n * pcu.get(vt, 1.0)
        veh_edge[e] += n
    ed = read_edgedata(os.path.join(run_dir, "edges_pk.xml"))
    edd = {r["id"]: r for r in ed.to_dict("records")} if len(ed) else {}

    # links
    rows = []
    for e in net.getEdges():
        if e.getFunction() == "internal":
            continue
        d = edd.get(e.getID(), {})
        v = veh_edge.get(e.getID(), 0.0) / hours
        p = pcu_edge.get(e.getID(), 0.0) / hours
        cap = e.getLaneNumber() * _cap_per_lane(e, caps)
        left = d.get("left", 0.0)
        vc = p / cap if cap > 0 else None
        rows.append({"edge": e.getID(), "name": e.getName() or "", "lanes": e.getLaneNumber(),
                     "length_m": round(e.getLength(), 1), "volume_vph": v, "pcu_ph": p,
                     "speed_kmh": d.get("speed", float("nan")) * 3.6 if d else float("nan"),
                     "travel_time_s": d.get("traveltime", float("nan")) if d else float("nan"),
                     "delay_s_per_veh": d.get("timeLoss", 0.0) / left if left > 0 else float("nan"),
                     "capacity_pcu_ph": cap, "v_c": vc, "LOS_vc": los(vc, LOS_VC)})
    res["links"] = pd.DataFrame(rows)

    # queues per lane -> per edge (max over lanes) per sample
    q, nsamp = read_queues(os.path.join(run_dir, "queues.xml"), a0, a1)
    edge_q = defaultdict(lambda: defaultdict(float))
    for lane, lst in q.items():
        eid = lane.rsplit("_", 1)[0]
        for k, L in lst:
            edge_q[eid][k] = max(edge_q[eid][k], L)

    progs = effective_programs(net, scen_dir)
    aprs, jrows = [], []
    for jname, jd in (junctions or {}).items():
        ids = [n for n in jd.get("nodes", []) if net.hasNode(n)]
        if not ids:
            continue
        ins, _ = mapping.arms(net, ids)
        signal = any(net.getNode(n).getType().startswith("traffic_light") for n in ids)
        bands = LOS_SIGNAL if signal else LOS_UNSIG
        jv = jp = jdel = 0.0
        jq = 0.0
        for a in ins:
            eid = a["edge"]
            chain = approach_chain(net, eid, approach_m)
            left = edd.get(eid, {}).get("left", 0.0)
            tl = sum(edd.get(c.getID(), {}).get("timeLoss", 0.0) for c in chain)
            delay = tl / left if left > 0 else float("nan")
            # queue: grow upstream while the downstream edge is >= 90 % full
            samples = []
            for k in range(1, nsamp + 1):
                tot = 0.0
                for c in chain:
                    L = edge_q.get(c.getID(), {}).get(k, 0.0)
                    tot += L
                    if L < 0.9 * c.getLength():
                        break
                samples.append(tot)
            qmean = sum(samples) / len(samples) if samples else 0.0
            qmax = max(samples) if samples else 0.0
            v = veh_edge.get(eid, 0.0) / hours
            p = pcu_edge.get(eid, 0.0) / hours
            e = net.getEdge(eid)
            width = sum(l.getWidth() for l in e.getLanes())
            gc = green_ratio(net, progs, eid) if signal else None
            cap = 525.0 * width * (gc if gc else 1.0)
            vc = p / cap if cap > 0 else None
            aprs.append({"junction": jname, "approach": a["label"], "edge": eid, "volume_vph": v, "pcu_ph": p,
                         "delay_s_per_veh": delay, "LOS": los(delay, bands), "queue_mean_m": qmean,
                         "queue_max_m": qmax, "g_C": gc, "capacity_pcu_ph": cap, "v_c": vc})
            jv += v
            jp += p
            if not math.isnan(delay):
                jdel += delay * v
            jq = max(jq, qmax)
        jd_ = jdel / jv if jv > 0 else float("nan")
        jrows.append({"junction": jname, "control": "signal" if signal else "priority/give way",
                      "entering_vph": jv, "entering_pcu_ph": jp, "delay_s_per_veh": jd_, "LOS": los(jd_, bands),
                      "max_queue_m": jq})
    res["junctions"] = pd.DataFrame(jrows)
    res["approaches"] = pd.DataFrame(aprs)

    # movements: simulated vs counted
    if counts_df is not None and len(counts_df) and relations:
        fit = demand.fit_table(counts_df, vehs, max_gap=max_gap, use_exit=True)
        g, stt = demand.fit_summary(fit, a0, a1)
        res["movements"] = g
        res["fit_stats"] = stt
    else:
        res["movements"] = pd.DataFrame()
        res["fit_stats"] = {}

    from . import police
    res["police"] = police.summarise_log(os.path.join(run_dir, "police_log.csv"), a0, a1)

    # fixed routes and extra demand
    fr = ti[ti.id.str.startswith("fixed_")].copy()
    if len(fr):
        fr["route"] = fr.id.str.rsplit(".", n=1).str[0]
        res["fixed_routes"] = fr.groupby("route").agg(trips=("id", "count"),
                                                      completed=("unfinished", lambda s: int((~s).sum())),
                                                      mean_travel_time_s=("duration", "mean"),
                                                      mean_delay_s=("timeloss", "mean")).reset_index()
    else:
        res["fixed_routes"] = pd.DataFrame()
    ex = tp[tp.id.str.startswith("x")].copy()
    if len(ex):
        ex["block"] = ex.id.str.split("_").str[:2].str.join("_")
        res["extra_demand"] = ex.groupby("block").agg(trips=("id", "count"),
                                                      completed=("unfinished", lambda s: int((~s).sum())),
                                                      mean_travel_time_s=("duration", "mean"),
                                                      mean_delay_s=("timeloss", "mean")).reset_index()
    else:
        res["extra_demand"] = pd.DataFrame()
    return res


KEYS = {"network": ["measure", "unit"], "junctions": ["junction", "control", "LOS"],
        "approaches": ["junction", "approach", "edge", "LOS"], "links": ["edge", "name", "LOS_vc"],
        "movements": ["junction", "movement", "kind"], "fixed_routes": ["route"], "extra_demand": ["block"],
        "police": ["signal", "stage"]}
TEXT_RECALC = {"junctions": ("LOS", "delay_s_per_veh"), "approaches": ("LOS", "delay_s_per_veh"),
               "links": ("LOS_vc", "v_c")}


def mean_over_seeds(list_of_res):
    """Average the tables of several seeds. Text columns (LOS) are recalculated from the means."""
    out = {}
    if not list_of_res:
        return out
    for name in list_of_res[0]:
        if name in ("timeline", "fit_stats"):
            out[name] = list_of_res[0][name]
            continue
        dfs = [r[name] for r in list_of_res if isinstance(r.get(name), pd.DataFrame) and len(r[name])]
        if not dfs:
            out[name] = pd.DataFrame()
            continue
        keys = [k for k in KEYS.get(name, []) if k in dfs[0].columns]
        txt = TEXT_RECALC.get(name)
        group = [k for k in keys if not txt or k != txt[0]]
        cat = pd.concat(dfs, ignore_index=True)
        num = [c for c in cat.columns if c not in keys and pd.api.types.is_numeric_dtype(cat[c])]
        other = [c for c in cat.columns if c not in keys and c not in num and c not in group]
        m = cat.groupby(group, dropna=False, sort=False)[num].mean().reset_index()
        for c in other:
            m[c] = cat.groupby(group, dropna=False, sort=False)[c].first().values
        if txt:
            if name == "links":
                m["LOS_vc"] = [los(v, LOS_VC) for v in m["v_c"]]
            else:
                bands = [LOS_SIGNAL if str(c).startswith("signal") else LOS_UNSIG for c in
                         (m["control"] if "control" in m else ["signal"] * len(m))]
                if name == "approaches":
                    ctrl = dict(zip(list_of_res[0]["junctions"]["junction"], list_of_res[0]["junctions"]["control"]))
                    bands = [LOS_SIGNAL if ctrl.get(j, "signal") == "signal" else LOS_UNSIG for j in m["junction"]]
                m["LOS"] = [los(v, b) for v, b in zip(m["delay_s_per_veh"], bands)]
        out[name] = m[[c for c in dfs[0].columns if c in m.columns]]
    if "movements" in out and len(out["movements"]):
        mv = out["movements"]
        mv["GEH"] = [demand.geh(a, b) for a, b in zip(mv.model_vph, mv.observed_vph)]
        n = len(mv)
        out["fit_stats"] = dict(out.get("fit_stats") or {})
        out["fit_stats"].update({"movements": n, "geh_lt5": int((mv.GEH < 5).sum()),
                                 "geh_lt5_pct": round(100.0 * (mv.GEH < 5).sum() / n, 1) if n else 0})
    out["seeds"] = len(list_of_res)
    return out


def compare(base, scen, name):
    """Join a table of a scenario with the base and add differences."""
    b, s = base.get(name), scen.get(name)
    if b is None or s is None or not len(b) or not len(s):
        return pd.DataFrame()
    keys = [k for k in KEYS.get(name, []) if k in b.columns and k in s.columns and not k.startswith("LOS")]
    num = [c for c in s.columns if c not in keys and pd.api.types.is_numeric_dtype(s[c])]
    los_cols = [c for c in s.columns if c.startswith("LOS")]
    m = b[keys + num + los_cols].merge(s[keys + num + los_cols], on=keys, how="outer", suffixes=(" base", " scenario"))
    for c in num:
        m["%s change" % c] = m["%s scenario" % c] - m["%s base" % c]
        m["%s change %%" % c] = 100.0 * m["%s change" % c] / m["%s base" % c].where(m["%s base" % c].abs() > 1e-9)
    order = keys[:]
    for c in num:
        order += ["%s base" % c, "%s scenario" % c, "%s change" % c, "%s change %%" % c]
    for c in los_cols:
        order += ["%s base" % c, "%s scenario" % c]
    return m[order]


def round_df(df, nd=1):
    d = df.copy()
    for c in d.columns:
        if pd.api.types.is_float_dtype(d[c]):
            d[c] = d[c].round(3 if c in ("v_c", "g_C") or c.startswith(("v_c", "g_C")) else nd)
    return d


METHOD_NOTES = [
    "Analysis period: vehicles leaving each edge in the analysis period (volumes); trips departing in it (network).",
    "Delay at an approach: SUMO time loss on the approach and its upstream edges (up to the approach length set), per vehicle leaving the approach.",
    "LOS by delay: HCM thresholds, signalised (10/20/35/55/80 s) or unsignalised (10/15/25/35/50 s) by junction control.",
    "Approach V/C: PCU/h divided by 525 x approach width (m) x g/C (IRC:SP:41 saturation flow; g/C from the signal program).",
    "Link V/C: PCU/h divided by lanes x capacity per lane for the road type; LOS bands A<=0.6, B<=0.7, C<=0.8, D<=0.9, E<=1.0, F>1.0.",
    "Queue: stopped vehicles from the stop line, continued upstream while the downstream edge is at least 90 % full, every 10 s.",
    "PCU factors (from the Project step) are used for reporting only; SUMO simulates each vehicle class with its own size and behaviour.",
    "Values are means over the seeds run. GEH < 5 for at least 85 % of movements is the usual calibration target.",
]


def to_excel(path, scen_results, base_name, meta):
    """scen_results: {scenario name: averaged result dict}. Writes base + every scenario and differences."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        info = pd.DataFrame(list(meta.items()), columns=["item", "value"])
        info.to_excel(xw, sheet_name="About", index=False)
        pd.DataFrame({"method notes": METHOD_NOTES}).to_excel(xw, sheet_name="About", index=False,
                                                                 startrow=len(info) + 2)
        base = scen_results.get(base_name, {})
        # network side by side
        if base.get("network") is not None and len(base["network"]):
            nt = base["network"][["measure", "unit"]].copy()
            for sn, r in scen_results.items():
                nt[sn] = r["network"]["value"].values if len(r.get("network", [])) == len(nt) else None
            for sn in scen_results:
                if sn != base_name:
                    nt["%s change" % sn] = nt[sn] - nt[base_name]
                    nt["%s change %%" % sn] = 100.0 * nt["%s change" % sn] / nt[base_name].where(nt[base_name].abs() > 1e-9)
            round_df(nt, 2).to_excel(xw, sheet_name="Network", index=False)
        for name, sheet in (("junctions", "Junctions"), ("approaches", "Approaches"), ("links", "Links"),
                            ("movements", "Movements GEH"), ("fixed_routes", "Fixed routes"),
                            ("extra_demand", "Extra demand"), ("police", "Police control")):
            row = 0
            wrote = False
            for sn, r in scen_results.items():
                if sn == base_name:
                    t = r.get(name)
                    if t is None or not len(t):
                        continue
                    pd.DataFrame({"": ["%s: %s" % (sheet, sn)]}).to_excel(xw, sheet_name=sheet, index=False,
                                                                          header=False, startrow=row)
                    round_df(t).to_excel(xw, sheet_name=sheet, index=False, startrow=row + 1)
                    row += len(t) + 4
                    wrote = True
            for sn, r in scen_results.items():
                if sn == base_name:
                    continue
                t = compare(base, r, name) if name != "movements" else r.get(name)
                if t is None or not len(t):
                    continue
                pd.DataFrame({"": ["%s: %s compared with %s" % (sheet, sn, base_name)]}).to_excel(
                    xw, sheet_name=sheet, index=False, header=False, startrow=row)
                round_df(t).to_excel(xw, sheet_name=sheet, index=False, startrow=row + 1)
                row += len(t) + 4
                wrote = True
        wb = xw.book
        head = PatternFill("solid", fgColor="DCE6F1")
        for ws in wb.worksheets:
            for col in ws.columns:
                w = max((len(str(c.value)) for c in col[:200] if c.value is not None), default=8)
                ws.column_dimensions[get_column_letter(col[0].column)].width = min(45, max(9, w + 2))
            # bold header rows (rows following a title row, and row 1)
            for r in range(1, ws.max_row + 1):
                v = ws.cell(r, 1).value
                if r == 1 or (isinstance(v, str) and (" compared with " in v or v.endswith(tuple(scen_results)))):
                    for c in ws[r + (0 if r == 1 else 1)]:
                        if c.value is not None:
                            c.font = Font(bold=True)
                            c.fill = head
                            c.alignment = Alignment(wrap_text=True, vertical="top")
                    if r != 1:
                        ws.cell(r, 1).font = Font(bold=True, size=12)
            ws.freeze_panes = "B2" if ws.title == "Network" else None
    return path
