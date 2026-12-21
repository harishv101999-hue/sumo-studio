"""Read 15-minute classified counts (turning movements and link/tube counts) from Excel or CSV.

All readers return one tidy table with the columns of TIDY_COLUMNS:
    junction    survey location name (e.g. "Kogil Cross")
    movement    movement or tube number as written in the sheet (e.g. "2.3", "Tube 6.1")
    kind        "turn" (turning movement) or "link" (link / tube count)
    t0, t1      interval start and end, minutes after midnight
    vclass      vehicle class key of the app (see vtypes.py)
    count       vehicles in the interval
Supported layouts:
  1. survey blocks: a 'TMC Data' style sheet with a header row TIME | classes ... | TOTAL and
     one block per movement whose title row starts with 'Direction' (the airshow files);
  2. long table (the app template): Junction, Movement, Kind, From, To, one column per class;
  3. any other table, by telling the app which column is which (column mapping).
"""
import datetime as dt
import io
import re

import openpyxl
import pandas as pd

from . import vtypes

TIDY_COLUMNS = ["junction", "movement", "kind", "t0", "t1", "vclass", "count"]
TIME_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*(?:-|–|to)\s*(\d{1,2})[:.](\d{2})\s*$")


def parse_time_range(v):
    """'08:00 - 08:15' -> (480, 495). Returns None if v is not a time range."""
    if v is None:
        return None
    m = TIME_RE.match(str(v))
    if not m:
        return None
    a = int(m.group(1)) * 60 + int(m.group(2))
    b = int(m.group(3)) * 60 + int(m.group(4))
    if b <= a:
        b += 24 * 60
    return a, b


def parse_time(v):
    """A single time (cell value) -> minutes after midnight, or None."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, dt.datetime):
        return v.hour * 60 + v.minute
    if isinstance(v, dt.time):
        return v.hour * 60 + v.minute
    if isinstance(v, (int, float)) and 0 <= v < 1:      # Excel fraction of a day
        return int(round(v * 24 * 60))
    s = str(v).strip()
    m = re.match(r"^(\d{1,2})[:.](\d{2})", s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def fmt_min(m):
    m = int(m) % (24 * 60)
    return "%02d:%02d" % (m // 60, m % 60)


def _movement_label(title):
    """'Direction 01  (Source: Movement 2.1) :' -> ('2.1', 'turn'); '(Source: Tube 6.1)' -> ('Tube 6.1', 'link')."""
    t = str(title)
    m = re.search(r"Movement\s*([0-9A-Za-z.\-_]+)", t, flags=re.I)
    if m:
        return m.group(1).strip(" .:"), "turn"
    m = re.search(r"(Tube|Link|ATC|Section)\s*([0-9A-Za-z.\-_]+)", t, flags=re.I)
    if m:
        return "%s %s" % (m.group(1).title(), m.group(2).strip(" .:")), "link"
    m = re.search(r"Direction\s*([0-9A-Za-z.\-_]+)", t, flags=re.I)
    if m:
        return m.group(1).strip(" .:"), "turn"
    return t.strip(" :"), "turn"


def sniff_layout(data, filename=""):
    """Return 'survey', 'long' or 'unknown' for an uploaded file (bytes)."""
    if filename.lower().endswith(".csv"):
        df = pd.read_csv(io.BytesIO(data), nrows=5)
        cols = {str(c).strip().lower() for c in df.columns}
        return "long" if {"junction", "movement", "from"} <= cols else "unknown"
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    for ws in wb.worksheets:
        n = 0
        has_dir = has_time = False
        for row in ws.iter_rows(values_only=True, max_row=80):
            n += 1
            v = row[0] if row else None
            if isinstance(v, str) and v.strip().lower().startswith("direction"):
                has_dir = True
            if isinstance(v, str) and v.strip().upper() == "TIME":
                has_time = True
            if row and any(str(c).strip().lower() == "movement" for c in row if c is not None) and \
                    any(str(c).strip().lower() == "junction" for c in row if c is not None):
                return "long"
        if has_dir and has_time:
            return "survey"
    return "unknown"


def read_survey_blocks(data, class_table, sheet=None, junction_name=None):
    """Read the survey-block layout. Returns (tidy DataFrame, info dict)."""
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    if sheet is None:
        sheet = next((ws.title for ws in wb.worksheets if "tmc" in ws.title.lower()), wb.worksheets[0].title)
    ws = wb[sheet]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    info = {"sheet": sheet, "unmatched_classes": [], "location": None, "date": None}
    header = None
    for i, r in enumerate(rows):
        if r and isinstance(r[0], str):
            s = r[0].strip().lower()
            if s.startswith("location") and len(r) > 1:
                info["location"] = str(r[1]).strip() if r[1] else None
            elif s.startswith("date") and len(r) > 1:
                info["date"] = r[1]
            elif s == "time" and header is None:
                header = (i, r)
    if header is None:
        raise ValueError("No header row starting with TIME was found in sheet %s." % sheet)
    hi, hrow = header
    cols = {}
    for j, name in enumerate(hrow[1:], start=1):
        if name is None:
            continue
        if str(name).strip().upper() in ("TOTAL", "TOTALS", "PCU", "TOTAL PCU"):
            continue
        key = vtypes.match_class(name, class_table)
        if key is None:
            info["unmatched_classes"].append(str(name))
        else:
            cols[j] = key
    junction = junction_name or info["location"] or sheet
    out = []
    mov = kind = None
    for r in rows[hi + 1:]:
        if not r or r[0] is None:
            continue
        v = r[0]
        if isinstance(v, str) and v.strip().lower().startswith("direction"):
            mov, kind = _movement_label(v)
            continue
        tr = parse_time_range(v)
        if tr is None or mov is None:
            continue
        for j, key in cols.items():
            c = r[j] if j < len(r) else None
            try:
                c = float(c) if c not in (None, "") else 0.0
            except (TypeError, ValueError):
                c = 0.0
            out.append((junction, mov, kind, tr[0], tr[1], key, c))
    df = pd.DataFrame(out, columns=TIDY_COLUMNS)
    df = df.groupby(TIDY_COLUMNS[:-1], as_index=False)["count"].sum()
    info["junction"] = junction
    return df, info


def read_long(data, filename, class_table):
    """The app template: Junction, Movement, Kind, From, To, <class columns>."""
    if filename.lower().endswith(".csv"):
        df = pd.read_csv(io.BytesIO(data))
    else:
        raw = pd.read_excel(io.BytesIO(data), header=None)
        hi = next(i for i, r in raw.iterrows()
                  if {"junction", "movement"} <= {str(x).strip().lower() for x in r.values})
        df = pd.read_excel(io.BytesIO(data), header=hi)
    return read_mapped(df, {"junction": "Junction", "movement": "Movement", "kind": "Kind",
                            "from": "From", "to": "To"}, class_table)


def read_mapped(df, colmap, class_table, class_columns=None, fixed_junction=None, interval_min=15):
    """Any table, given which column holds what.

    colmap keys: junction, movement, kind (optional), from, to (optional: from + interval_min).
    class_columns: {column name: class key}; default = columns whose name matches a class.
    """
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    lower = {c.lower(): c for c in df.columns}

    def col(k):
        v = colmap.get(k)
        if v is None:
            return None
        return v if v in df.columns else lower.get(str(v).lower())

    if class_columns is None:
        class_columns = {}
        for c in df.columns:
            key = vtypes.match_class(c, class_table)
            if key:
                class_columns[c] = key
    if not class_columns:
        raise ValueError("No vehicle class columns were recognised. Map them in the column-mapping step.")
    jc, mc, kc, fc, tc = col("junction"), col("movement"), col("kind"), col("from"), col("to")
    if mc is None or fc is None:
        raise ValueError("The movement and the start-time columns are needed.")
    out = []
    for _, r in df.iterrows():
        tr = parse_time_range(r[fc])
        if tr:
            t0, t1 = tr
        else:
            t0 = parse_time(r[fc])
            if t0 is None:
                continue
            t1 = parse_time(r[tc]) if tc else None
            t1 = t1 if t1 is not None and t1 > t0 else t0 + interval_min
        j = fixed_junction or (str(r[jc]).strip() if jc else "Junction")
        m = str(r[mc]).strip()
        if m.endswith(".0") and m[:-2].isdigit():
            m = m[:-2]
        k = str(r[kc]).strip().lower() if kc and pd.notna(r[kc]) else "turn"
        k = "link" if k.startswith(("link", "tube", "atc", "edge")) else "turn"
        for c, key in class_columns.items():
            v = r[c]
            try:
                v = float(v) if pd.notna(v) else 0.0
            except (TypeError, ValueError):
                v = 0.0
            out.append((j, m, k, t0, t1, key, v))
    tidy = pd.DataFrame(out, columns=TIDY_COLUMNS)
    return tidy.groupby(TIDY_COLUMNS[:-1], as_index=False)["count"].sum()


def read_any(data, filename, class_table):
    lay = sniff_layout(data, filename)
    if lay == "survey":
        return read_survey_blocks(data, class_table)
    if lay == "long":
        df = read_long(data, filename, class_table)
        return df, {"junction": ", ".join(sorted(df.junction.unique())), "sheet": None, "unmatched_classes": []}
    raise ValueError("Layout not recognised: use the column-mapping option.")


def template_bytes(class_table):
    """An Excel template in the long layout, with two example rows."""
    labels = list(class_table["label"])
    rows = [["Junction A", "1.1", "turn", "08:00", "08:15"] + [0] * len(labels),
            ["Junction A", "Tube 1.1", "link", "08:00", "08:15"] + [0] * len(labels)]
    df = pd.DataFrame(rows, columns=["Junction", "Movement", "Kind", "From", "To"] + labels)
    notes = pd.DataFrame({"Notes": [
        "One row per junction, movement and 15-minute interval.",
        "Kind: turn for a turning movement, link for a tube / link count.",
        "Movement: any label; you map each one to network edges in the app (Demand step).",
        "From / To: interval start and end as HH:MM.",
        "Class columns: rename or add columns; the app matches names to its vehicle classes.",
    ]})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, index=False, sheet_name="Counts")
        notes.to_excel(xw, index=False, sheet_name="Notes")
    return buf.getvalue()


def summary(tidy, pcu=None):
    """Totals per junction and movement over the whole file (vehicles and PCU)."""
    t = tidy.copy()
    if pcu:
        t["pcu"] = t["count"] * t["vclass"].map(pcu).fillna(1.0)
    g = t.groupby(["junction", "movement", "kind"], as_index=False)[["count"] + (["pcu"] if pcu else [])].sum()
    return g


def hourly_profile(tidy, pcu=None):
    t = tidy.copy()
    t["hour"] = (t["t0"] // 60).astype(int)
    if pcu:
        t["value"] = t["count"] * t["vclass"].map(pcu).fillna(1.0)
    else:
        t["value"] = t["count"]
    return t.groupby(["junction", "hour"], as_index=False)["value"].sum()


def peak_hour(tidy, pcu=None, start=None, end=None):
    """Busiest rolling 60 minutes (4 x 15 min) over all junctions. Returns (t0, t1, value)."""
    t = tidy.copy()
    t["value"] = t["count"] * (t["vclass"].map(pcu).fillna(1.0) if pcu else 1.0)
    s = t[t.kind == "turn"].groupby("t0")["value"].sum().sort_index()
    if start is not None:
        s = s[(s.index >= start) & (s.index < end)]
    best = None
    for t0 in s.index:
        win = s[(s.index >= t0) & (s.index < t0 + 60)]
        if len(win) < 4:
            continue
        v = win.sum()
        if best is None or v > best[2]:
            best = (int(t0), int(t0) + 60, float(v))
    return best
