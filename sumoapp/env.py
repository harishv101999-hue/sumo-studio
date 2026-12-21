"""Find the SUMO installation (pip package eclipse-sumo or SUMO_HOME) and run its programs."""
import os
import subprocess
import sys


def sumo_home():
    if os.environ.get("SUMO_HOME") and os.path.isdir(os.environ["SUMO_HOME"]):
        return os.environ["SUMO_HOME"]
    try:
        import sumo  # pip package eclipse-sumo
        os.environ["SUMO_HOME"] = sumo.SUMO_HOME
        return sumo.SUMO_HOME
    except ImportError as exc:
        raise RuntimeError("SUMO is not installed. Add eclipse-sumo to requirements.txt.") from exc


def binary(name):
    exe = name + (".exe" if os.name == "nt" else "")
    return os.path.join(sumo_home(), "bin", exe)


def tool(*parts):
    return os.path.join(sumo_home(), "tools", *parts)


def child_env():
    """Environment for SUMO programs: SUMO_HOME and the PROJ database of pyproj."""
    e = dict(os.environ)
    e["SUMO_HOME"] = sumo_home()
    try:
        import pyproj
        e.setdefault("PROJ_DATA", pyproj.datadir.get_data_dir())
        e.setdefault("PROJ_LIB", pyproj.datadir.get_data_dir())
    except Exception:
        pass
    return e


def run(cmd, cwd=None, timeout=None, log=None):
    """Run a command, return (returncode, combined output). Raise on missing program."""
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=child_env())
    out = (p.stdout or "") + (p.stderr or "")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("$ " + " ".join(map(str, cmd)) + "\n" + out + "\n")
    return p.returncode, out


def run_tool(script, args, cwd=None, timeout=None, log=None):
    return run([sys.executable, tool(script)] + list(map(str, args)), cwd=cwd, timeout=timeout, log=log)


def version():
    try:
        code, out = run([binary("sumo"), "--version"])
        return out.splitlines()[0] if out else "unknown"
    except Exception as exc:  # pragma: no cover
        return "not available (%s)" % exc
