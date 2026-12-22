"""Write the SUMO configuration of a scenario run and run it (also from a background process).

Background use:  python -m sumoapp.run <scenario dir> <seed> <begin s> <end s> <a0 s> <a1 s> [options json]
The process writes progress to <run dir>/status.json, so the app can show it while you wait
and the run survives a page reload.
"""
import json
import os
import subprocess
import sys
import time

from . import env

DEFAULT_OPTIONS = {"step_length": 0.5, "lateral_resolution": 0.8, "time_to_teleport": 300,
                   "rerouting": 0.0, "queue_period": 10, "state_times": None}


def saved_states(run_dir):
    """{time s: path} of the simulation states saved during a run (start points for recordings)."""
    import glob
    res = {}
    for f in glob.glob(os.path.join(run_dir, "state_*.xml.gz")):
        try:
            res[float(os.path.basename(f)[6:-7])] = f
        except ValueError:
            pass
    return dict(sorted(res.items()))


def record(scen_dir, run_dir, rec_dir, state_time, duration_s, period_s, opts=None, bbox_latlon=None):
    """Re-simulate [state_time, state_time + duration] from a saved state, writing positions (FCD)."""
    o = dict(DEFAULT_OPTIONS)
    o.update(opts or {})
    states = saved_states(run_dir)
    if state_time not in states:
        raise RuntimeError("No saved state at that time. Run the scenario again to save states.")
    os.makedirs(rec_dir, exist_ok=True)
    rel = lambda f: os.path.abspath(os.path.join(scen_dir, f))
    adds = [rel("vtypes.add.xml")] + ([rel("tls.add.xml")] if os.path.exists(os.path.join(scen_dir, "tls.add.xml")) else [])
    routes = [rel(f) for f in ("fixed.rou.xml", "demand.rou.xml", "extra.rou.xml") if os.path.exists(os.path.join(scen_dir, f))]
    end = state_time + duration_s
    from . import network, recording
    tls_add = os.path.join(os.path.abspath(rec_dir), "tls_events.add.xml")
    recording.tls_events_xml(network.read(rel("net.net.xml"), programs=True), tls_add,
                             out_name=os.path.join(os.path.abspath(rec_dir), "tls_states.xml"))
    adds.append(tls_add)
    sel_opts = []
    if bbox_latlon:   # only vehicles inside the recorded area are written
        netr = network.read(rel("net.net.xml"), programs=False)
        s_, w_, n_, e_ = bbox_latlon
        xa, ya = netr.convertLonLat2XY(w_, s_)
        xb, yb = netr.convertLonLat2XY(e_, n_)
        pad = 60
        keep = [e.getID() for e in netr.getEdges() if any(xa - pad <= x <= xb + pad and ya - pad <= y <= yb + pad
                                                           for x, y in e.getShape())]
        selp = os.path.join(os.path.abspath(rec_dir), "area_edges.txt")
        with open(selp, "w") as fh:
            fh.write("\n".join("edge:" + k for k in keep) + "\n")
        if keep:
            sel_opts = ["--fcd-output.filter-edges.input-file", selp]
    cmd = [env.binary("sumo"), "-n", rel("net.net.xml"), "-r", ",".join(routes), "-a", ",".join(adds),
           "--load-state", os.path.abspath(states[state_time]), "--begin", str(state_time), "--end", str(end),
           "--step-length", str(o["step_length"]), "--lateral-resolution", str(o["lateral_resolution"]),
           "--time-to-teleport", str(int(o["time_to_teleport"])), "--ignore-route-errors", "true",
           "--collision.action", "warn", "--no-warnings", "true", "--no-step-log", "true",
           "--fcd-output", os.path.join(os.path.abspath(rec_dir), "fcd.xml"), "--fcd-output.geo", "true", "--device.fcd.period", str(period_s),
           "--fcd-output.attributes", "x,y,angle,type,speed",
           "--device.rerouting.probability", str(float(o.get("rerouting") or 0.0))] + sel_opts
    police_path = os.path.join(scen_dir, "police.json")
    if os.path.exists(police_path):
        from . import police
        police.run_with_police(cmd, rec_dir, police_path, float(o["step_length"]), end)
    else:
        code, out = env.run(cmd, cwd=rec_dir)
        if code != 0:
            raise RuntimeError("The recording run failed:\n" + out[-1500:])
    return os.path.join(rec_dir, "fcd.xml")


def outputs_additional(path, begin, end, a0, a1):
    with open(path, "w") as fh:
        fh.write("<additional>\n")
        fh.write('  <edgeData id="e15" file="edges15.xml" period="900" begin="%d" excludeEmpty="true" withInternal="false"/>\n' % begin)
        fh.write('  <edgeData id="epk" file="edges_pk.xml" begin="%d" end="%d" excludeEmpty="true"/>\n' % (a0, a1))
        fh.write('  <laneData id="lpk" file="lanes_pk.xml" begin="%d" end="%d" excludeEmpty="true"/>\n' % (a0, a1))
        fh.write("</additional>\n")


def _states_xml(times):
    if not times:
        return ""
    return ('\n    <save-state.times value="%s"/>\n    <save-state.prefix value="state"/>'
            '\n    <save-state.suffix value=".xml.gz"/>\n    <save-state.rng value="true"/>'
            % ",".join(str(int(t)) for t in times))


def write_config(scen_dir, run_dir, seed, begin, end, a0, a1, opts=None):
    o = dict(DEFAULT_OPTIONS)
    o.update(opts or {})
    os.makedirs(run_dir, exist_ok=True)
    rel = lambda f: os.path.relpath(os.path.join(scen_dir, f), run_dir)
    outputs_additional(os.path.join(run_dir, "outputs.add.xml"), begin, end, a0, a1)
    adds = [rel("vtypes.add.xml"), "outputs.add.xml"]
    if os.path.exists(os.path.join(scen_dir, "tls.add.xml")):
        adds.insert(1, rel("tls.add.xml"))
    routes = [rel(f) for f in ("fixed.rou.xml", "demand.rou.xml", "extra.rou.xml") if os.path.exists(os.path.join(scen_dir, f))]
    cfg = """<configuration>
  <input>
    <net-file value="{net}"/>
    <route-files value="{routes}"/>
    <additional-files value="{adds}"/>
  </input>
  <time><begin value="{begin}"/><end value="{end}"/><step-length value="{step}"/></time>
  <processing>
    <lateral-resolution value="{lat}"/>
    <time-to-teleport value="{ttt}"/>
    <ignore-route-errors value="true"/>
    <collision.action value="warn"/>
    <collision.check-junctions value="false"/>
    <default.speeddev value="0.1"/>
  </processing>
  <routing>
    <device.rerouting.probability value="{rr}"/>
    <device.rerouting.period value="120"/>
  </routing>
  <random_number><seed value="{seed}"/></random_number>
  <output>
    <tripinfo-output value="tripinfo.xml"/>
    <tripinfo-output.write-unfinished value="true"/>
    <vehroute-output value="vehroutes.xml"/>
    <vehroute-output.exit-times value="true"/>
    <vehroute-output.write-unfinished value="true"/>
    <summary-output value="summary.xml"/>
    <statistic-output value="stats.xml"/>
    <queue-output value="queues.xml"/>
    <queue-output.period value="{qp}"/>{states}
  </output>
  <report>
    <no-warnings value="true"/>
    <step-log.period value="{slp}"/>
    <log value="sumo.log"/>
  </report>
</configuration>
""".format(net=rel("net.net.xml"), routes=",".join(routes), adds=",".join(adds), begin=int(begin), end=int(end),
           step=o["step_length"], lat=o["lateral_resolution"], ttt=int(o["time_to_teleport"]),
           rr=float(o.get("rerouting") or 0.0), seed=int(seed), qp=int(o["queue_period"]),
           slp=int(60 / float(o["step_length"])),
           states=_states_xml(o.get("state_times")))
    p = os.path.join(run_dir, "run.sumocfg")
    with open(p, "w") as fh:
        fh.write(cfg)
    return p


def _status(run_dir, **kw):
    p = os.path.join(run_dir, "status.json")
    st = {}
    if os.path.exists(p):
        try:
            st = json.load(open(p))
        except ValueError:
            st = {}
    st.update(kw)
    tmp = p + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(st, fh)
    os.replace(tmp, p)


def read_status(run_dir):
    p = os.path.join(run_dir, "status.json")
    if not os.path.exists(p):
        return {}
    try:
        return json.load(open(p))
    except ValueError:
        return {}


def _last_time(path):
    """Simulation time of the last step written to summary.xml."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            n = fh.tell()
            fh.seek(max(0, n - 2000))
            txt = fh.read().decode("utf-8", "replace")
        i = txt.rfind('<step time="')
        if i < 0:
            return None
        return float(txt[i + 12:txt.index('"', i + 12)])
    except (OSError, ValueError):
        return None


def _tail_lines(path, n=15):
    try:
        with open(path, "rb") as fh:
            txt = fh.read()[-20000:].decode("utf-8", "replace")
        lines = [l.strip() for l in txt.replace("\r", "\n").split("\n") if l.strip()]
        return lines[-n:]
    except OSError:
        return []


def run_blocking(scen_dir, run_dir, seed, begin, end, a0, a1, opts=None):
    cfg = write_config(scen_dir, run_dir, seed, begin, end, a0, a1, opts)
    _status(run_dir, state="running", started=time.time(), sim_time=begin, begin=begin, end=end, pid=os.getpid())
    cmd = [env.binary("sumo"), "-c", cfg]
    police_path = os.path.join(scen_dir, "police.json")
    if os.path.exists(police_path):
        from . import police
        o = dict(DEFAULT_OPTIONS)
        o.update(opts or {})
        code = police.run_with_police(cmd, run_dir, police_path, float(o["step_length"]), end,
                                      status=lambda t: _status(run_dir, sim_time=t))
        ti = os.path.join(run_dir, "tripinfo.xml")
        ok = code == 0 and os.path.exists(ti) and os.path.getsize(ti) > 0
        _status(run_dir, state="done" if ok else "failed", finished=time.time(), returncode=code,
                tail="\n".join(_tail_lines(os.path.join(run_dir, "sumo.log"))), sim_time=end)
        return ok
    con = open(os.path.join(run_dir, "console.log"), "wb")
    p = subprocess.Popen(cmd, cwd=run_dir, stdout=con, stderr=subprocess.STDOUT, env=env.child_env())
    summ = os.path.join(run_dir, "summary.xml")
    while p.poll() is None:
        time.sleep(3)
        t = _last_time(summ)
        if t is not None:
            _status(run_dir, sim_time=t)
    code = p.wait()
    con.close()
    tail = _tail_lines(os.path.join(run_dir, "console.log"))
    ti = os.path.join(run_dir, "tripinfo.xml")
    ok = code == 0 and os.path.exists(ti) and os.path.getsize(ti) > 0
    _status(run_dir, state="done" if ok else "failed", finished=time.time(), returncode=code,
            tail="\n".join(tail[-15:]), sim_time=end)
    return ok


def start_background(scen_dir, run_dir, seed, begin, end, a0, a1, opts=None):
    """Start a run in its own process. Returns the Popen object."""
    os.makedirs(run_dir, exist_ok=True)
    if os.path.exists(os.path.join(run_dir, "status.json")):
        os.remove(os.path.join(run_dir, "status.json"))   # start a fresh status for this run
    _status(run_dir, state="queued", queued=time.time(), begin=begin, end=end, sim_time=begin)
    args = [sys.executable, "-m", "sumoapp.run", scen_dir, run_dir, str(seed), str(begin), str(end), str(a0),
            str(a1), json.dumps(opts or {})]
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    log = open(os.path.join(run_dir, "runner.log"), "w")
    return subprocess.Popen(args, cwd=here, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


if __name__ == "__main__":
    sd, rd, seed, b, e, a0, a1 = sys.argv[1:8]
    opts = json.loads(sys.argv[8]) if len(sys.argv) > 8 else {}
    try:
        run_blocking(sd, rd, int(seed), float(b), float(e), float(a0), float(a1), opts)
    except Exception as exc:  # keep the error visible in the app
        _status(rd, state="failed", tail=repr(exc))
        raise
