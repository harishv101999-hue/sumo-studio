"""Frame-by-frame recording of a simulation, drawn without sumo-gui (which cannot run on the cloud).

1. run.record() re-simulates a short window from a state saved during the main run and writes the
   position of every vehicle (FCD) every frame step, plus the signal states.
2. render() draws one PNG per frame: roads (by lane count), optional satellite or street map
   background, vehicles as rectangles at their real size and heading, coloured by class or speed,
   signal lights at the stop lines, the clock and a legend.
3. The frames are zipped; an MP4 is also made when ffmpeg is available (imageio-ffmpeg).
"""
import io
import math
import os
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict

R_EARTH = 6378137.0
CLASS_COLOURS = {"car": "#3b82f6", "tw": "#f59e0b", "auto": "#22c55e", "minibus": "#ec4899", "bus": "#ef4444",
                 "lcv": "#8b5cf6", "truck2": "#92400e", "mav": "#451a03", "cycle": "#06b6d4"}
EXTRA = ["#14b8a6", "#e11d48", "#65a30d", "#0ea5e9", "#a855f7"]
SIGNAL_COLOURS = {"G": "#00c800", "g": "#00c800", "y": "#ffd400", "Y": "#ffd400", "r": "#e00000", "R": "#e00000",
                  "u": "#ff8800", "o": "#888888", "O": "#888888", "s": "#e00000"}


def merc(lon, lat):
    x = math.radians(lon) * R_EARTH
    y = math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * R_EARTH
    return x, y


def tls_events_xml(net, path, out_name="tls_states.xml"):
    """Additional file that makes SUMO write every signal state change."""
    lines = ["<additional>"]
    for t in net.getTrafficLights():
        lines.append('    <timedEvent type="SaveTLSStates" source="%s" dest="%s"/>' % (t.getID(), out_name))
    lines.append("</additional>")
    with open(path, "w") as fh:
        fh.write("\n".join(lines) + "\n")


def read_fcd(path):
    """{time: [(lon, lat, angle, type, speed), ...]}"""
    frames = {}
    cur = None
    for ev, el in ET.iterparse(path, events=("start", "end")):
        if ev == "start" and el.tag == "timestep":
            cur = float(el.get("time"))
            frames[cur] = []
        elif ev == "end" and el.tag == "vehicle":
            frames[cur].append((float(el.get("x")), float(el.get("y")), float(el.get("angle", 0)),
                                el.get("type", ""), float(el.get("speed", 0))))
            el.clear()
        elif ev == "end" and el.tag == "timestep":
            el.clear()
    return frames


def read_tls_states(path):
    """{tls id: [(time, state), ...]} sorted by time."""
    res = defaultdict(list)
    if not os.path.exists(path):
        return res
    for _, el in ET.iterparse(path):
        if el.tag == "tlsState":
            res[el.get("id")].append((float(el.get("time")), el.get("state")))
            el.clear()
    for k in res:
        res[k].sort()
    return res


def state_at(lst, t):
    s = None
    for tt, st in lst:
        if tt <= t + 1e-6:
            s = st
        else:
            break
    return s


def fetch_background(bbox_m, width_px, kind="satellite"):
    """Stitch web-map tiles for the bbox (mercator metres). Returns (image array, extent) or None."""
    import numpy as np
    import requests
    from PIL import Image
    x0, y0, x1, y1 = bbox_m
    world = 2 * math.pi * R_EARTH
    z = int(max(1, min(19, math.log2(world * width_px / 256.0 / max(1.0, x1 - x0)) + 0.5)))
    n = 2 ** z
    tx = lambda x: (x + world / 2) / world * n
    ty = lambda y: (world / 2 - y) / world * n
    ax0, ax1 = int(math.floor(tx(x0))), int(math.floor(tx(x1)))
    ay0, ay1 = int(math.floor(ty(y1))), int(math.floor(ty(y0)))
    if (ax1 - ax0 + 1) * (ay1 - ay0 + 1) > 120:
        return None
    url = {"satellite": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
           "map": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"}[kind]
    img = Image.new("RGB", ((ax1 - ax0 + 1) * 256, (ay1 - ay0 + 1) * 256), (230, 230, 230))
    s = requests.Session()
    s.headers["User-Agent"] = "sumo-studio/1.2"
    got = 0
    for i in range(ax0, ax1 + 1):
        for j in range(ay0, ay1 + 1):
            try:
                r = s.get(url.format(z=z, x=i, y=j), timeout=15)
                if r.status_code == 200:
                    img.paste(Image.open(io.BytesIO(r.content)).convert("RGB"), ((i - ax0) * 256, (j - ay0) * 256))
                    got += 1
            except Exception:
                pass
    if not got:
        return None
    ext_x0 = ax0 / n * world - world / 2
    ext_x1 = (ax1 + 1) / n * world - world / 2
    ext_y1 = world / 2 - ay0 / n * world
    ext_y0 = world / 2 - (ay1 + 1) / n * world
    return np.asarray(img), (ext_x0, ext_x1, ext_y0, ext_y1)


def render(fcd_path, net, out_dir, class_table=None, bbox_latlon=None, size=(1280, 720), colour_by="class",
           background="network", title="", tls_path=None, progress=None, max_frames=2000):
    """Draw one PNG per FCD time step into out_dir. Returns the list of PNG paths."""
    import numpy as np
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import LineCollection, PolyCollection
    from matplotlib.figure import Figure
    from matplotlib.patches import Patch
    from matplotlib import cm, colors as mcolors

    os.makedirs(out_dir, exist_ok=True)
    frames = read_fcd(fcd_path)
    times = sorted(frames)[:max_frames]
    if not times:
        raise RuntimeError("The recording run wrote no vehicle positions.")
    dims = {}
    if class_table is not None:
        for _, r in class_table.iterrows():
            dims[r["key"]] = (float(r["length"]), float(r["width"]), str(r.get("label", r["key"])))
    # area
    if bbox_latlon:
        s_, w_, n_, e_ = bbox_latlon
    else:
        xmin, ymin, xmax, ymax = net.getBoundary()
        w_, s_ = net.convertXY2LonLat(xmin, ymin)
        e_, n_ = net.convertXY2LonLat(xmax, ymax)
    x0, y0 = merc(w_, s_)
    x1, y1 = merc(e_, n_)
    W, H = size
    # keep the aspect of the frame
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    span_x, span_y = x1 - x0, y1 - y0
    if span_x / max(span_y, 1) < W / H:
        span_x = span_y * W / H
    else:
        span_y = span_x * H / W
    x0, x1, y0, y1 = cx - span_x / 2, cx + span_x / 2, cy - span_y / 2, cy + span_y / 2
    lat_c = math.degrees(2 * math.atan(math.exp(cy / R_EARTH)) - math.pi / 2)
    k = 1.0 / math.cos(math.radians(lat_c))          # mercator metres per real metre
    dpi = 100
    m_per_px = span_x / W
    fig = Figure(figsize=(W / dpi, H / dpi), dpi=dpi)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_axis_off()
    bg = None
    if background in ("satellite", "map"):
        try:
            bg = fetch_background((x0, y0, x1, y1), W, background)
        except Exception:
            bg = None
    dark = background == "satellite" and bg is not None
    if bg is not None:
        ax.imshow(bg[0], extent=bg[1], origin="upper", zorder=0, interpolation="bilinear")
        if dark:
            ax.add_patch(__import__("matplotlib.patches", fromlist=["Rectangle"]).Rectangle(
                (x0, y0), span_x, span_y, color="black", alpha=0.25, zorder=0.5))
    else:
        ax.set_facecolor("#f4f4f2")
        fig.patch.set_facecolor("#f4f4f2")
    # roads
    segs, widths = [], []
    for e in net.getEdges():
        if e.getFunction() == "internal":
            continue
        pts = [merc(*net.convertXY2LonLat(x, y)) for x, y in e.getShape()]
        segs.append(pts)
        wpx = sum(l.getWidth() for l in e.getLanes()) * k / m_per_px
        widths.append(max(0.6, wpx * 72.0 / dpi))
    road_col = "#9a9a9a" if bg is None else ("#ffffff" if dark else "#666666")
    ax.add_collection(LineCollection(segs, linewidths=widths, colors=road_col, alpha=0.35 if bg is not None else 1.0,
                                     zorder=1, capstyle="round"))
    # signal positions: end of each controlled lane
    sig_pts = {}
    tls_states = read_tls_states(tls_path) if tls_path else {}
    for t in net.getTrafficLights():
        lst = []
        for idx, lk in sorted(t.getLinks().items()):
            lane = lk[0][0]
            shp = lane.getShape()
            (ax_, ay_), (bx, by) = shp[-2], shp[-1]
            L = math.hypot(bx - ax_, by - ay_) or 1
            px, py = bx - (bx - ax_) / L * 1.0, by - (by - ay_) / L * 1.0
            lst.append((idx, merc(*net.convertXY2LonLat(px, py))))
        sig_pts[t.getID()] = lst
    sig_sc = ax.scatter([], [], s=18, zorder=4, edgecolors="black", linewidths=0.3)
    vcoll = PolyCollection([], zorder=3, edgecolors="black", linewidths=0.2)
    ax.add_collection(vcoll)
    clock = ax.text(0.01, 0.985, "", transform=ax.transAxes, va="top", ha="left", fontsize=13, family="monospace",
                    color="white" if dark else "black",
                    bbox=dict(facecolor="black" if dark else "white", alpha=0.6, edgecolor="none", pad=4))
    if title:
        ax.text(0.99, 0.985, title, transform=ax.transAxes, va="top", ha="right", fontsize=12,
                color="white" if dark else "black",
                bbox=dict(facecolor="black" if dark else "white", alpha=0.6, edgecolor="none", pad=4))
    # scale bar (100 m or 500 m)
    bar_m = 100 if span_x / k < 1500 else 500
    bx0, by0 = x0 + span_x * 0.02, y0 + span_y * 0.04
    ax.plot([bx0, bx0 + bar_m * k], [by0, by0], color="white" if dark else "black", lw=3, zorder=5)
    ax.text(bx0, by0 + span_y * 0.012, "%d m" % bar_m, color="white" if dark else "black", fontsize=10, zorder=5)
    cmap = cm.get_cmap("RdYlGn") if hasattr(cm, "get_cmap") else __import__("matplotlib").colormaps["RdYlGn"]
    norm = mcolors.Normalize(vmin=0, vmax=15)
    types_seen = sorted({v[3] for t in times[:50] for v in frames[t]})
    colour_of = {}
    for i, ty in enumerate(types_seen):
        colour_of[ty] = CLASS_COLOURS.get(ty, EXTRA[i % len(EXTRA)])
    if colour_by == "class":
        handles = [Patch(color=colour_of[ty], label=dims.get(ty, (0, 0, ty))[2]) for ty in types_seen]
    else:
        handles = [Patch(color=cmap(norm(v)), label="%d km/h" % round(v * 3.6)) for v in (0, 5, 10, 15)]
    leg = ax.legend(handles=handles, loc="lower right", fontsize=9, framealpha=0.75, ncol=1)
    leg.set_zorder(6)
    paths = []
    for fi, t in enumerate(times):
        polys, cols = [], []
        for lon, lat, ang, ty, spd in frames[t]:
            L, Wd, _ = dims.get(ty, (4.5, 1.8, ty))
            fx, fy = merc(lon, lat)
            if not (x0 - 50 <= fx <= x1 + 50 and y0 - 50 <= fy <= y1 + 50):
                continue
            a = math.radians(ang)
            hx, hy = math.sin(a), math.cos(a)
            pxv, pyv = math.cos(a), -math.sin(a)
            Lm, Wm = L * k, max(Wd * k, 1.2 * m_per_px)
            Lm = max(Lm, 2.5 * m_per_px)
            rx, ry = fx - hx * Lm, fy - hy * Lm
            polys.append([(fx + pxv * Wm / 2, fy + pyv * Wm / 2), (fx - pxv * Wm / 2, fy - pyv * Wm / 2),
                          (rx - pxv * Wm / 2, ry - pyv * Wm / 2), (rx + pxv * Wm / 2, ry + pyv * Wm / 2)])
            cols.append(colour_of.get(ty, "#3b82f6") if colour_by == "class" else cmap(norm(spd)))
        vcoll.set_verts(polys)
        vcoll.set_facecolor(cols)
        if tls_states:
            xy, cs = [], []
            for tid, lst in sig_pts.items():
                stt = state_at(tls_states.get(tid, []), t)
                if not stt:
                    continue
                for idx, (px, py) in lst:
                    if idx < len(stt):
                        xy.append((px, py))
                        cs.append(SIGNAL_COLOURS.get(stt[idx], "#888888"))
            sig_sc.set_offsets(np.array(xy) if xy else np.empty((0, 2)))
            sig_sc.set_facecolor(cs if cs else "none")
        hh, mm, ss = int(t // 3600) % 24, int(t % 3600 // 60), t % 60
        clock.set_text("%02d:%02d:%04.1f   %d vehicles in view" % (hh, mm, ss, len(polys)))
        p = os.path.join(out_dir, "frame_%05d.png" % fi)
        canvas.print_png(p)
        paths.append(p)
        if progress and fi % 10 == 0:
            progress((fi + 1) / len(times))
    return paths


def zip_frames(paths, zip_path, readme=""):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as z:
        for p in paths:
            z.write(p, os.path.join("frames", os.path.basename(p)))
        if readme:
            z.writestr("README.txt", readme)
    return zip_path


def make_mp4(frame_dir, mp4_path, fps=10):
    """MP4 (H.264) from the PNG frames, if imageio-ffmpeg is installed. Returns the path or None."""
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    import subprocess
    cmd = [exe, "-y", "-framerate", str(fps), "-i", os.path.join(frame_dir, "frame_%05d.png"),
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", mp4_path]
    r = subprocess.run(cmd, capture_output=True)
    return mp4_path if r.returncode == 0 and os.path.exists(mp4_path) else None
