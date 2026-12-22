"""Police (manual) control of a signalised junction, run through TraCI during the simulation.

What is assumed (shown in the app):
  * The officer serves stages one after another. A stage is a set of approaches (arms) that get
    green together. Between stages there is amber and then all-red.
  * The officer watches the queue on the arm being served and stops it when the queue has cleared
    (below "clear queue"), or when the maximum green is reached; never before the minimum green.
  * Order: fixed order (rotation), or the arm with the longest queue next ("longest queue").
    In "main road priority" the main road keeps the green until a side arm's queue reaches the
    trigger length (and its minimum green is over).
  * An arm that has waited longer than "max wait" is served next whatever the rule (no arm starves).
  * Free left turns (the kerb-side turn in India) can move in every stage, giving way.
  * Queue = halting vehicles on the arm's approach lanes, as metres of queue (vehicles x average
    space per vehicle), checked every second.
The templates are starting points for the usual Bengaluru practice; edit the stages and times to
what you see at the junction.
"""
import csv
import json
import math
import os

TEMPLATES = {
    "rotation": "Arms one by one in a fixed order (split phasing); each arm until its queue clears or max green",
    "main_side": "Main road both directions together, then each side arm on its own",
    "longest_queue": "Arms one by one; the officer serves the arm with the longest queue next",
    "main_priority": "Main road held; a side arm gets green only when its queue reaches the trigger length",
}
TEMPLATE_LABELS = {
    "rotation": "Arms one by one (rotation)",
    "main_side": "Main road together, then side arms",
    "longest_queue": "Longest queue next",
    "main_priority": "Main road priority, side arms on demand",
}
DEFAULTS = {"amber": 3, "all_red": 2, "clear_queue_m": 15, "trigger_m": 60, "max_wait": 180,
            "free_left": True, "space_per_veh_m": 5.5}


def _bearing(net, e, cx, cy):
    shp = e.getShape()
    px, py = shp[0] if e.getLength() > 30 else e.getFromNode().getCoord()
    return math.degrees(math.atan2(px - cx, py - cy)) % 360


def approaches(net, tls_id):
    """Incoming edges of a signal, clockwise from north: [{edge, label, bearing, lanes}]."""
    from . import network, mapping
    links = network.tls_link_edges(net, tls_id)
    ins = sorted({f for f, t, d in links.values()})
    nodes = {net.getEdge(f).getToNode() for f in ins}
    cx = sum(n.getCoord()[0] for n in nodes) / len(nodes)
    cy = sum(n.getCoord()[1] for n in nodes) / len(nodes)
    res = []
    for f in ins:
        e = net.getEdge(f)
        b = _bearing(net, e, cx, cy)
        res.append({"edge": f, "bearing": round(b), "lanes": e.getLaneNumber(), "name": e.getName() or "",
                    "label": "from %s%s [%s]" % (mapping.compass(b), (" " + e.getName()) if e.getName() else "", f)})
    res.sort(key=lambda a: a["bearing"])
    return res


def _main_pair(apps):
    """The two approaches of the main road: most lanes, roughly opposite."""
    best = None
    for i, a in enumerate(apps):
        for b in apps[i + 1:]:
            diff = abs(((a["bearing"] - b["bearing"] + 180) % 360) - 180)
            if diff < 140:
                continue
            score = a["lanes"] + b["lanes"] + (0.5 if a["name"] and a["name"] == b["name"] else 0)
            if best is None or score > best[0]:
                best = (score, [a["edge"], b["edge"]])
    return best[1] if best else [apps[0]["edge"]]


def make_config(net, tls_id, template="rotation"):
    """A police-control setup for one signal from a template."""
    apps = approaches(net, tls_id)
    stages = []
    if template in ("main_side", "main_priority") and len(apps) >= 3:
        main = _main_pair(apps)
        stages.append({"name": "Main road", "edges": main, "min_green": 20, "max_green": 120 if template == "main_priority" else 90})
        for a in apps:
            if a["edge"] not in main:
                stages.append({"name": a["label"].split(" [")[0], "edges": [a["edge"]], "min_green": 10, "max_green": 45})
    else:
        for a in apps:
            stages.append({"name": a["label"].split(" [")[0], "edges": [a["edge"]], "min_green": 10,
                           "max_green": 90 if a["lanes"] >= 3 else 60})
    cfg = dict(DEFAULTS)
    cfg.update({"template": template, "mode": "longest" if template == "longest_queue" else
                ("priority" if template == "main_priority" else "order"), "stages": stages})
    return cfg


def compile_states(net, tls_id, cfg, lefthand=True):
    """Signal state string of each stage, plus the free-left mask, for the given network."""
    from . import network
    links = network.tls_link_edges(net, tls_id)
    n = max(links) + 1 if links else 0
    kerb = "l" if lefthand else "r"
    median = "r" if lefthand else "l"
    free = set()
    if cfg.get("free_left", True):
        free = {i for i, (f, t, d) in links.items() if d == kerb}
    out = []
    for stg in cfg.get("stages", []):
        es = set(stg.get("edges", []))
        st = []
        many = len(es) > 1
        for i in range(n):
            f, t, d = links.get(i, ("", "", ""))
            if f in es:
                # with two opposite arms together the median-side turns and U-turns give way
                st.append("g" if many and d in (median, "t", "L" if lefthand else "R") else "G")
            elif i in free:
                st.append("g")
            else:
                st.append("r")
        lanes = sorted({l.getID() for e in es if net.hasEdge(e) for l in net.getEdge(e).getLanes()})
        out.append({"name": stg.get("name", ""), "state": "".join(st), "lanes": lanes,
                    "min_green": float(stg.get("min_green", 10)), "max_green": float(stg.get("max_green", 60))})
    return {"stages": out, "free": sorted(free), "n": n}


def write_runtime(net, police_cfgs, path, lefthand=True):
    """police_cfgs: {tls id: cfg}. Writes police.json for the run. Returns problems."""
    progs = {t.getID() for t in net.getTrafficLights()}
    rt, probs = {}, []
    for tid, cfg in (police_cfgs or {}).items():
        if not cfg or not cfg.get("enabled", True):
            continue
        if tid not in progs:
            probs.append("Police control: signal %s is not in this network; skipped." % tid)
            continue
        comp = compile_states(net, tid, cfg, lefthand)
        if not comp["stages"]:
            probs.append("Police control at %s has no stages; skipped." % tid)
            continue
        missing = [e for s in cfg["stages"] for e in s.get("edges", []) if not net.hasEdge(e)]
        if missing:
            probs.append("Police control at %s: arms %s are not in this network." % (tid, ", ".join(missing)))
        r = {k: cfg.get(k, v) for k, v in DEFAULTS.items()}
        r.update({"mode": cfg.get("mode", "order"), **comp})
        rt[tid] = r
    if rt:
        with open(path, "w") as fh:
            json.dump(rt, fh)
    elif os.path.exists(path):
        os.remove(path)
    return probs


class Officer:
    """One police-controlled junction."""

    def __init__(self, tid, cfg, traci):
        self.tid, self.c, self.traci = tid, cfg, traci
        self.stages = cfg["stages"]
        self.free = set(cfg.get("free", []))
        self.cur = 0
        self.phase = "green"
        self.t_phase = 0.0
        self.waiting_since = [0.0] * len(self.stages)
        self.log = []
        self.green_start = None
        self._set(self.stages[0]["state"])

    def _set(self, state):
        try:
            self.traci.trafficlight.setRedYellowGreenState(self.tid, state)
        except Exception:
            pass

    def queue_m(self, k):
        q = 0.0
        for lane in self.stages[k]["lanes"]:
            try:
                q = max(q, self.traci.lane.getLastStepHaltingNumber(lane) * self.c["space_per_veh_m"])
            except Exception:
                pass
        return q

    def _amber_state(self, frm, to):
        a, b = self.stages[frm]["state"], self.stages[to]["state"]
        return "".join("y" if a[i] in "Gg" and b[i] == "r" and i not in self.free else a[i] for i in range(len(a)))

    def _red_state(self, to):
        b = self.stages[to]["state"]
        return "".join("g" if i in self.free else "r" for i in range(len(b)))

    def _choose_next(self, now):
        n = len(self.stages)
        others = [k for k in range(n) if k != self.cur]
        if not others:
            return self.cur
        starving = [k for k in others if now - self.waiting_since[k] > self.c["max_wait"]]
        if starving:
            return max(starving, key=lambda k: now - self.waiting_since[k])
        if self.c["mode"] == "longest":
            return max(others, key=lambda k: self.queue_m(k))
        if self.c["mode"] == "priority":
            # back to the main road (stage 0) unless a side arm has reached the trigger
            if self.cur != 0:
                side = [k for k in others if k != 0 and self.queue_m(k) >= self.c["trigger_m"]]
                return side[0] if side else 0
            side = [k for k in others if self.queue_m(k) >= self.c["trigger_m"]]
            if not side and self.t_phase >= self.stages[0]["max_green"]:
                side = [k for k in others if self.queue_m(k) > 0]   # main road at its maximum
            return max(side, key=lambda k: self.queue_m(k)) if side else 0
        # fixed order, skipping arms with nobody waiting
        for j in range(1, n + 1):
            k = (self.cur + j) % n
            if k != self.cur and self.queue_m(k) > 0:
                return k
        return (self.cur + 1) % n

    def step(self, now, dt):
        self.t_phase += dt
        s = self.stages[self.cur]
        if self.phase == "green":
            if self.green_start is None:
                self.green_start = now
            if self.t_phase < s["min_green"]:
                return
            q = self.queue_m(self.cur)
            done = q < self.c["clear_queue_m"] or self.t_phase >= s["max_green"]
            if self.c["mode"] == "priority" and self.cur == 0 and self.t_phase < s["max_green"]:
                done = any(self.queue_m(k) >= self.c["trigger_m"] for k in range(1, len(self.stages)))
            if not done:
                return
            nxt = self._choose_next(now)
            if nxt == self.cur:
                return
            self.log.append((round(self.green_start, 1), self.tid, s["name"], round(self.t_phase, 1),
                             "max green" if self.t_phase >= s["max_green"] else "queue cleared"))
            self.waiting_since[self.cur] = now
            self.next = nxt
            self.phase = "amber"
            self.t_phase = 0.0
            self._set(self._amber_state(self.cur, nxt))
        elif self.phase == "amber" and self.t_phase >= self.c["amber"]:
            self.phase = "red"
            self.t_phase = 0.0
            self._set(self._red_state(self.next))
        elif self.phase == "red" and self.t_phase >= self.c["all_red"]:
            self.cur = self.next
            self.phase = "green"
            self.t_phase = 0.0
            self.green_start = now
            self._set(self.stages[self.cur]["state"])


def run_with_police(cmd, run_dir, police_path, step_length, end, status=None):
    """Run SUMO through TraCI with the officers of police.json. Returns the SUMO return code."""
    from . import env
    import sys
    sys.path.insert(0, env.tool())
    import traci
    cfg = json.load(open(police_path))
    cmd = list(cmd) + ([] if "--no-step-log" in cmd else ["--no-step-log", "true"])
    traci.start(cmd, label="run_%d" % os.getpid())
    officers = [Officer(t, c, traci) for t, c in cfg.items()]
    t_check = 0.0
    last_status = 0.0
    code = 0
    try:
        while traci.simulation.getMinExpectedNumber() > 0 or traci.simulation.getTime() < end:
            traci.simulationStep()
            now = traci.simulation.getTime()
            if now >= end:
                break
            if now - t_check >= 1.0 - 1e-6:
                for o in officers:
                    o.step(now, now - t_check)
                t_check = now
            if status and now - last_status >= 60:
                status(now)
                last_status = now
    except traci.exceptions.FatalTraCIError:
        code = 1
    finally:
        try:
            traci.close()
        except Exception:
            pass
    with open(os.path.join(run_dir, "police_log.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["green_start_s", "signal", "stage", "green_s", "ended_by"])
        for o in officers:
            w.writerows(o.log)
    return code


def summarise_log(path, a0, a1):
    """Mean green per stage and mean cycle per signal over [a0, a1)."""
    import pandas as pd
    if not os.path.exists(path):
        return pd.DataFrame()
    df = pd.read_csv(path)
    df = df[(df.green_start_s >= a0) & (df.green_start_s < a1)]
    if not len(df):
        return pd.DataFrame()
    g = df.groupby(["signal", "stage"], as_index=False).agg(times_served=("green_s", "count"),
                                                             mean_green_s=("green_s", "mean"),
                                                             max_green_s=("green_s", "max"),
                                                             ended_by_max=("ended_by", lambda s: int((s == "max green").sum())))
    hours = (a1 - a0) / 3600.0
    cyc = df.groupby("signal").apply(lambda d: (a1 - a0) / max(1, d.stage.value_counts().max()), include_groups=False)
    g["mean_cycle_s"] = g.signal.map(cyc)
    g["served_per_hour"] = g.times_served / hours
    return g
