"""Background job runner: build scenario inputs, run seeds (N at a time), analyse and average.

Started by the app as:  python -m sumoapp.jobs <project dir> <json list of scenario names>
Status of the whole job: <project>/runs/job.json ; per run: <run dir>/status.json
"""
import json
import os
import sys
import time
import traceback

import pandas as pd

from . import demand, mapping, project, results, run, scenarios


def _write(path, d):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(d, fh)
    os.replace(tmp, path)


def job_status(p):
    f = p.path("runs", "job.json")
    if not os.path.exists(f):
        return {}
    try:
        return json.load(open(f))
    except ValueError:
        return {}


def is_running(p):
    st = job_status(p)
    if st.get("state") != "running":
        return False
    pid = st.get("pid")
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def start(p, names):
    import subprocess
    os.makedirs(p.path("runs"), exist_ok=True)
    _write(p.path("runs", "job.json"), {"state": "starting", "scenarios": names, "t": time.time()})
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    log = open(p.path("runs", "job.log"), "w")
    return subprocess.Popen([sys.executable, "-m", "sumoapp.jobs", p.dir, json.dumps(names)], cwd=here,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


def stop(p):
    import signal
    st = job_status(p)
    for pid in [st.get("pid")] + st.get("children", []):
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except (OSError, TypeError, ValueError):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except (OSError, TypeError, ValueError):
                pass
    # also every run that still says it is running (its runner leads its own process group)
    import glob
    for f in glob.glob(p.path("runs", "*", "seed*", "status.json")):
        rs = run.read_status(os.path.dirname(f))
        if rs.get("state") in ("running", "queued") and rs.get("pid"):
            try:
                os.killpg(int(rs["pid"]), signal.SIGTERM)
            except (OSError, TypeError, ValueError):
                pass
            run._status(os.path.dirname(f), state="stopped")
    st["state"] = "stopped"
    _write(p.path("runs", "job.json"), st)


def analyse_scenario(p, name, seeds):
    net_scen = None
    from . import network
    sd = p.scen_dir(name)
    net_scen = network.read(os.path.join(sd, "net.net.xml"))
    per = p.cfg["period"]
    a0, a1 = per["a0_min"] * 60, per["a1_min"] * 60
    rel = mapping.relations(p.mapping()) if len(p.counts()) else []
    counts = demand.interval_table(p.counts(), rel, per["begin_min"], per["end_min"], 0) if rel else None
    res = []
    for s in seeds:
        rd = p.run_dir(name, s)
        if run.read_status(rd).get("state") == "done":
            res.append(results.analyse_run(rd, sd, net_scen, p.cfg.get("junctions", {}), rel, counts, p.pcu(), a0, a1,
                                           caps=p.cfg.get("caps"), approach_m=p.cfg["run"].get("approach_m", 250)))
    if not res:
        return None
    avg = results.mean_over_seeds(res)
    avg["scenario"] = name
    avg["built"] = time.strftime("%Y-%m-%d %H:%M")
    avg["description"] = scenarios.describe(p.scenario(name))
    os.makedirs(p.path("results"), exist_ok=True)
    pd.to_pickle(avg, p.result_path(name))
    return avg


def main(pdir, names):
    p = project.Project(pdir)
    jf = p.path("runs", "job.json")
    st = {"state": "running", "pid": os.getpid(), "scenarios": names, "started": time.time(), "step": "", "log": [],
          "children": []}
    _write(jf, st)

    def log(msg):
        st["log"].append(time.strftime("%H:%M:%S ") + msg)
        st["step"] = msg
        _write(jf, st)

    try:
        per = p.cfg["period"]
        ro = p.cfg["run"]
        seeds = list(range(1, int(ro.get("seeds", 1)) + 1))
        workers = max(1, int(ro.get("workers", 2)))
        begin = (per["begin_min"] - per.get("warmup_min", 0)) * 60
        end = per["end_min"] * 60
        a0, a1 = per["a0_min"] * 60, per["a1_min"] * 60
        mix = scenarios.class_mix_from_counts(p.counts(), per["begin_min"], per["end_min"]) if len(p.counts()) else {"car": 1}
        routes = p.path("demand", "base.rou.xml")
        if not os.path.exists(routes):
            raise RuntimeError("Build the demand first (Demand step).")
        queue = []
        for name in names:
            scen = p.scenario(name)
            if scen is None:
                log("Scenario %s not found, skipped" % name)
                continue
            log("Preparing %s" % name)
            rep = scenarios.build(scen, p.base_net, routes, p.scen_dir(name), p.class_table(), mix,
                                  base_tls=p.cfg.get("base_tls"), base_fixed=p.cfg.get("base_fixed_routes"),
                                  lefthand=p.cfg.get("lefthand", True), seed=1, log=p.path("runs", "netconvert.log"),
                                  base_police=p.cfg.get("base_police"))
            st.setdefault("reports", {})[name] = rep
            dmd = rep.get("demand", {})
            msg = "%s: %d vehicles" % (name, dmd.get("vehicles", 0))
            if dmd.get("added") or dmd.get("removed"):
                msg += ", growth %+d" % (dmd.get("added", 0) - dmd.get("removed", 0))
            if rep.get("police"):
                msg += ", police control at %s" % ", ".join(rep["police"])
            if dmd.get("rerouted"):
                msg += ", %d re-routed around closed roads" % dmd["rerouted"]
            if dmd.get("dropped"):
                msg += ", %d dropped (their trip starts or ends on a closed road)" % dmd["dropped"]
            ex = rep.get("extra", {})
            if ex.get("in") or ex.get("out"):
                msg += ", extra trips %d in / %d out" % (ex.get("in", 0), ex.get("out", 0))
            log(msg)
            for w in [x for x in rep.get("warnings", []) if not x.startswith("Warning: Intersecting")][:5]:
                log("%s: %s" % (name, w))
            opts = {k: ro[k] for k in ("step_length", "lateral_resolution", "time_to_teleport") if k in ro}
            # saved states every 15 min from the simulation start: start points for recordings
            opts["state_times"] = list(range(int(per["begin_min"] * 60), int(end), 900))
            rr = scen.get("rerouting")
            opts["rerouting"] = ro.get("rerouting", 0.0) if rr in (None, "") else rr
            for s in seeds:
                queue.append((name, s, opts))
        running = []
        done_by_scen = {}
        while queue or running:
            while queue and len(running) < workers:
                name, s, opts = queue.pop(0)
                rd = p.run_dir(name, s)
                log("Running %s, seed %d" % (name, s))
                pr = run.start_background(p.scen_dir(name), rd, s, begin, end, a0, a1, opts)
                st["children"].append(pr.pid)
                _write(jf, st)
                running.append((name, s, pr))
            time.sleep(2)
            still = []
            for name, s, pr in running:
                if pr.poll() is None:
                    still.append((name, s, pr))
                    continue
                stt = run.read_status(p.run_dir(name, s)).get("state")
                log("%s seed %d %s" % (name, s, "finished" if stt == "done" else "FAILED"))
                done_by_scen.setdefault(name, []).append(s)
                if len(done_by_scen[name]) == len(seeds):
                    log("Analysing %s" % name)
                    analyse_scenario(p, name, seeds)
            running = still
        st["state"] = "done"
        log("All runs finished")
    except Exception as exc:
        st["state"] = "failed"
        st["error"] = "%s\n%s" % (exc, traceback.format_exc()[-1500:])
        _write(jf, st)
        raise
    _write(jf, st)


if __name__ == "__main__":
    main(sys.argv[1], json.loads(sys.argv[2]))
