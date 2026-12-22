"""A project = one folder with project.json and its files. Saved and reopened as a zip,
because the free Streamlit Cloud disk is wiped when the app sleeps or restarts."""
import copy
import io
import json
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile

import pandas as pd

from . import network, vtypes

ROOT = os.environ.get("SUMO_STUDIO_DIR", os.path.join(tempfile.gettempdir(), "sumo_studio"))

DEFAULT = {
    "name": "New project",
    "app_version": "1.0.0",
    "lefthand": True,
    "net_source": None,
    "area": None,
    "classes": None,
    "caps": {"motorway": 2000, "trunk": 1800, "primary": 1800, "secondary": 1500, "tertiary": 1200, "other": 900},
    "period": {"begin_min": 480, "end_min": 600, "a0_min": 540, "a1_min": 600, "warmup_min": 15},
    "run": {"seeds": 2, "workers": 2, "step_length": 0.5, "lateral_resolution": 0.8, "time_to_teleport": 300,
            "rerouting": 0.0, "approach_m": 250},
    "base_edits": [],
    "base_tls": {},
    "base_police": {},
    "base_fixed_routes": [],
    "junctions": {},
    "mapping": [],
    "count_files": [],
    "demand": {},
    "scenarios": [],
}


def safe(name):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(name)).strip("_")[:40] or "x"


class Project:
    def __init__(self, folder):
        self.dir = folder
        self.cfg = copy.deepcopy(DEFAULT)
        p = self.path("project.json")
        if os.path.exists(p):
            with open(p) as fh:
                self.cfg.update(json.load(fh))
        for k, v in DEFAULT.items():
            if isinstance(v, dict) and isinstance(self.cfg.get(k), dict):
                for kk, vv in v.items():
                    self.cfg[k].setdefault(kk, vv)

    # ---------------------------------------------------------------- basics
    @classmethod
    def create(cls, name):
        folder = os.path.join(ROOT, uuid.uuid4().hex[:12])
        os.makedirs(folder, exist_ok=True)
        p = cls(folder)
        p.cfg["name"] = name
        p.cfg["created"] = time.strftime("%Y-%m-%d %H:%M")
        p.save()
        return p

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def save(self):
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.path("project.json.tmp")
        with open(tmp, "w") as fh:
            json.dump(self.cfg, fh, indent=1, default=str)
        os.replace(tmp, self.path("project.json"))

    def reload(self):
        self.__init__(self.dir)

    # ---------------------------------------------------------------- classes
    def class_table(self):
        return vtypes.table_from_config(self.cfg.get("classes"))

    def set_class_table(self, df):
        self.cfg["classes"] = df.to_dict("records")
        self.save()

    def pcu(self):
        return vtypes.pcu_map(self.class_table())

    # ---------------------------------------------------------------- network
    @property
    def source_net(self):
        return self.path("net", "source.net.xml")

    @property
    def base_net(self):
        return self.path("net", "base.net.xml")

    def has_net(self):
        return os.path.exists(self.base_net)

    def rebuild_base(self):
        os.makedirs(self.path("net"), exist_ok=True)
        w = network.apply_edits(self.source_net, self.cfg.get("base_edits", []), self.base_net,
                                lefthand=self.cfg.get("lefthand", True), log=self.path("net", "netconvert.log"))
        self._net = None
        # node ids can change (joined or split junctions): find each counted junction's nodes again
        from . import mapping
        net = self.net()
        changed = []
        for name, jd in (self.cfg.get("junctions") or {}).items():
            if "lat" in jd:
                nodes = mapping.cluster_nodes(net, jd["lat"], jd["lon"], jd.get("radius", 30))
                if nodes != jd.get("nodes"):
                    changed.append(name)
                jd["nodes"] = nodes
        if changed:
            self.save()
            w = ["Note: junction nodes changed at %s; check the movement mapping (step 3)." % ", ".join(changed)] + list(w)
        return w

    def net(self):
        if not self.has_net():
            return None
        mt = os.path.getmtime(self.base_net)
        if getattr(self, "_net", None) is None or getattr(self, "_net_mt", None) != mt:
            self._net = network.read(self.base_net)
            self._net_mt = mt
        return self._net

    def invalidate_demand(self):
        self.cfg["demand"] = {}
        self.save()

    # ---------------------------------------------------------------- counts
    def counts(self):
        p = self.path("counts", "tidy.csv")
        if not os.path.exists(p):
            return pd.DataFrame(columns=["junction", "movement", "kind", "t0", "t1", "vclass", "count"])
        df = pd.read_csv(p, dtype={"movement": str, "junction": str})
        return df

    def set_counts(self, df):
        os.makedirs(self.path("counts"), exist_ok=True)
        df.to_csv(self.path("counts", "tidy.csv"), index=False)

    def mapping(self):
        from . import mapping as mp
        m = pd.DataFrame(self.cfg.get("mapping") or [])
        tidy = self.counts()
        if not len(tidy):
            return m
        base = mp.empty_mapping(tidy)
        if len(m):
            m["movement"] = m["movement"].astype(str)
            keep = m.set_index(["junction", "movement"])
            for i, r in base.iterrows():
                k = (r["junction"], str(r["movement"]))
                if k in keep.index:
                    row = keep.loc[k]
                    if isinstance(row, pd.DataFrame):
                        row = row.iloc[0]
                    for c in ("from_arm", "to_arm", "edge", "include"):
                        if c in row.index and pd.notna(row[c]):
                            base.at[i, c] = row[c]
        base["include"] = base["include"].astype(bool)
        for c in ("from_arm", "to_arm", "edge"):
            base[c] = base[c].fillna("").astype(str)
        return base

    def set_mapping(self, df):
        self.cfg["mapping"] = df.to_dict("records")
        self.save()

    # ---------------------------------------------------------------- scenarios
    def scenario_names(self):
        return ["Base"] + [s["name"] for s in self.cfg.get("scenarios", [])]

    def scenario(self, name):
        from . import scenarios
        if name == "Base":
            return scenarios.new_scenario("Base")
        for s in self.cfg.get("scenarios", []):
            if s["name"] == name:
                return s
        return None

    def scen_dir(self, name):
        return self.path("scen", safe(name))

    def run_dir(self, name, seed):
        return self.path("runs", safe(name), "seed%d" % seed)

    def result_path(self, name):
        return self.path("results", safe(name) + ".pkl")

    def load_result(self, name):
        p = self.result_path(name)
        if os.path.exists(p):
            return pd.read_pickle(p)
        return None

    # ---------------------------------------------------------------- zip
    def to_zip(self, include_runs=False):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for root, dirs, files in os.walk(self.dir):
                rel = os.path.relpath(root, self.dir)
                if not include_runs and rel.split(os.sep)[0] in ("runs", "scen", "recordings"):
                    continue
                for f in files:
                    if f.endswith(".tmp"):
                        continue
                    full = os.path.join(root, f)
                    z.write(full, os.path.join("project", os.path.relpath(full, self.dir)))
        return buf.getvalue()

    @classmethod
    def from_zip(cls, data):
        folder = os.path.join(ROOT, uuid.uuid4().hex[:12])
        os.makedirs(folder, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            if "project/project.json" not in names:
                raise ValueError("This zip is not a SUMO Studio project (project/project.json is missing).")
            for m in z.infolist():
                n = m.filename
                if m.is_dir() or not n.startswith("project/") or ".." in n or n.startswith("/"):
                    continue
                dst = os.path.join(folder, n[len("project/"):])
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(m) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
        p = cls(folder)
        if os.path.exists(p.source_net) and not os.path.exists(p.base_net):
            p.rebuild_base()
        return p
