"""Vehicle classes and driver behaviour for Indian mixed traffic (all values editable in the app).

Defaults are starting values for calibration, not measurements:
  * sizes and speeds are typical Indian urban vehicles;
  * PCU: IRC:106-1990 urban values for a class share of 10 % or more; mini bus and multi-axle
    truck are not in IRC:106, so their values are assumptions;
  * driver behaviour reflects weak lane discipline: two-wheelers, autos and cycles move freely
    across the lane (sublane model, latAlignment="arbitrary"), keep small side gaps, push into
    gaps, start before the green and creep through give-way junctions.
Behaviour parameters (SUMO names):
  sigma       driver imperfection 0-1 (random braking)          tau      desired time headway, s
  speedFactor mean speed / speed limit                          speedDev spread of speedFactor
  impatience  0-1, accepts smaller gaps the longer it waits     lcAssertive  accepts smaller gaps when changing lane
  lcPushy     0-1, pushes sideways into gaps                     lcSublane    eagerness to move sideways in the lane
  jmDriveAfterRedTime  s after red onset still driven through    jmIgnoreFoeProb  probability of not giving way
  jmIgnoreFoeSpeed     m/s, foes slower than this may be ignored  jmIgnoreKeepClearTime  s waited before entering a blocked box
  minGapLat   m, side gap kept                                   maxSpeedLat  m/s, sideways speed
"""
import pandas as pd

COLUMNS = ["key", "label", "aliases", "vClass", "length", "width", "max_kmh", "accel", "decel", "minGap",
           "pcu", "latAlignment", "minGapLat", "maxSpeedLat", "sigma", "tau", "speedFactor", "speedDev",
           "impatience", "lcAssertive", "lcPushy", "lcSublane", "jmDriveAfterRedTime", "jmIgnoreFoeProb",
           "jmIgnoreFoeSpeed", "jmIgnoreKeepClearTime"]

DEFAULT_CLASSES = [
    # key label aliases vClass len wid kmh acc dec minGap pcu latAlign gapLat vLat sigma tau sF sDev imp lcA lcP lcS red ignP ignV keep
    ("car", "Four Wheeler", "car, four wheeler, 4w, car/jeep/taxi, car, jeep or taxi, cars, jeep, taxi", "passenger",
     4.2, 1.7, 90, 2.6, 4.5, 1.5, 1.0, "center", 0.5, 1.0, 0.5, 1.0, 1.0, 0.15, 0.5, 1.3, 0.3, 1.5, 1.0, 0.10, 2.0, 2.0),
    ("tw", "Two wheeler", "two wheeler, 2w, motorcycle, scooter, two-wheeler, bike, motorbike", "motorcycle",
     1.9, 0.7, 80, 3.0, 5.0, 0.8, 0.75, "arbitrary", 0.3, 1.5, 0.6, 0.7, 1.1, 0.20, 0.8, 2.0, 0.7, 3.0, 2.0, 0.30, 3.0, 1.0),
    ("auto", "Auto rickshaw", "auto rickshaw, auto, 3w, three wheeler, auto-rickshaw", "passenger",
     2.8, 1.4, 50, 1.8, 4.0, 1.0, 2.0, "arbitrary", 0.4, 1.2, 0.6, 0.8, 0.95, 0.20, 0.7, 1.8, 0.6, 2.5, 1.5, 0.25, 2.5, 1.0),
    ("minibus", "Mini Bus", "mini bus, minibus, tempo traveller", "bus",
     7.5, 2.2, 70, 1.5, 4.0, 1.5, 2.0, "center", 0.6, 0.8, 0.5, 1.2, 0.95, 0.10, 0.4, 1.2, 0.3, 1.0, 1.0, 0.10, 1.5, 2.0),
    ("bus", "Bus", "bus, buses, govt bus, pvt bus, bmtc, ksrtc", "bus",
     12.0, 2.5, 70, 1.2, 4.0, 2.0, 3.7, "center", 0.6, 0.6, 0.5, 1.3, 0.95, 0.10, 0.5, 1.5, 0.4, 1.0, 1.0, 0.10, 1.5, 2.0),
    ("lcv", "LCV", "lcv, light commercial vehicle, goods auto, mini truck", "delivery",
     5.5, 1.9, 70, 1.8, 4.0, 1.5, 2.0, "center", 0.5, 0.8, 0.5, 1.1, 0.95, 0.15, 0.5, 1.3, 0.3, 1.2, 1.0, 0.10, 1.5, 2.0),
    ("truck2", "Two-Axle truck", "two-axle truck, 2 axle truck, 2-axle truck, truck, two axle truck", "truck",
     8.5, 2.5, 60, 1.0, 4.0, 2.0, 3.7, "center", 0.6, 0.5, 0.4, 1.4, 0.90, 0.10, 0.3, 1.0, 0.2, 1.0, 0.5, 0.05, 1.0, 3.0),
    ("mav", "Multi-Axle truck", "multi-axle truck, mav, multi axle truck, 3 axle truck, articulated", "trailer",
     14.0, 2.6, 50, 0.8, 4.0, 2.5, 4.5, "center", 0.6, 0.4, 0.4, 1.6, 0.85, 0.10, 0.2, 1.0, 0.2, 1.0, 0.5, 0.05, 1.0, 3.0),
    ("cycle", "Cycle", "cycle, bicycle, cycles", "bicycle",
     1.8, 0.6, 18, 1.0, 3.0, 0.5, 0.5, "arbitrary", 0.3, 0.6, 0.6, 1.0, 1.0, 0.20, 0.6, 1.2, 0.5, 2.0, 2.0, 0.20, 1.5, 1.0),
]

HELP = {
    "pcu": "Passenger car units, used for V/C and reporting only (IRC:106).",
    "sigma": "Driver imperfection 0-1. Higher = more random slowing.",
    "tau": "Desired time headway to the vehicle in front, seconds.",
    "speedFactor": "Mean desired speed as a share of the speed limit.",
    "speedDev": "Spread of the desired speed between drivers.",
    "impatience": "0-1. Drivers waiting longer accept smaller gaps.",
    "lcAssertive": "Above 1 = accepts smaller gaps when changing lane.",
    "lcPushy": "0-1. Pushes sideways into gaps (filtering).",
    "lcSublane": "Eagerness to move sideways within the lane.",
    "jmDriveAfterRedTime": "Seconds after the red starts that a driver still goes through.",
    "jmIgnoreFoeProb": "Probability of not giving way at a junction.",
    "jmIgnoreFoeSpeed": "Foes slower than this (m/s) may be ignored when not giving way.",
    "jmIgnoreKeepClearTime": "Seconds waited before entering a blocked junction box.",
    "minGapLat": "Side gap kept to other vehicles, m.",
    "maxSpeedLat": "Sideways speed, m/s.",
    "latAlignment": "arbitrary = free position across the lane; center = lane discipline.",
}


def default_table():
    return pd.DataFrame([list(r) for r in DEFAULT_CLASSES], columns=COLUMNS)


def table_from_config(cfg_rows):
    if not cfg_rows:
        return default_table()
    df = pd.DataFrame(cfg_rows)
    d = default_table().set_index("key")
    for c in COLUMNS:          # older projects: fill new columns from defaults
        if c not in df.columns:
            df[c] = [d.at[k, c] if k in d.index else d.iloc[0][c] for k in df["key"]]
    return df[COLUMNS]


def match_class(name, table):
    """Return the class key for a column name from a count sheet, or None."""
    n = str(name).strip().lower()
    for _, r in table.iterrows():
        if n == str(r["key"]).lower() or n == str(r["label"]).strip().lower():
            return r["key"]
    for _, r in table.iterrows():
        al = [a.strip().lower() for a in str(r["aliases"]).split(",") if a.strip()]
        if n in al:
            return r["key"]
    return None


def pcu_map(table):
    return {r["key"]: float(r["pcu"]) for _, r in table.iterrows()}


def write_vtypes(table, path):
    lines = ["<additional>"]
    for _, r in table.iterrows():
        f = lambda c: float(r[c])
        lines.append(
            '    <vType id="%s" vClass="%s" length="%.2f" width="%.2f" maxSpeed="%.2f" accel="%.2f" decel="%.2f" '
            'minGap="%.2f" latAlignment="%s" minGapLat="%.2f" maxSpeedLat="%.2f" sigma="%.2f" tau="%.2f" '
            'speedFactor="%.3f" speedDev="%.3f" impatience="%.2f" lcAssertive="%.2f" lcPushy="%.2f" lcSublane="%.2f" '
            'jmDriveAfterRedTime="%.1f" jmIgnoreFoeProb="%.2f" jmIgnoreFoeSpeed="%.1f" jmIgnoreKeepClearTime="%.1f">'
            '<param key="pcu" value="%.2f"/></vType>'
            % (r["key"], r["vClass"], f("length"), f("width"), f("max_kmh") / 3.6, f("accel"), f("decel"),
               f("minGap"), r["latAlignment"], f("minGapLat"), f("maxSpeedLat"), f("sigma"), f("tau"),
               f("speedFactor"), f("speedDev"), f("impatience"), f("lcAssertive"), f("lcPushy"), f("lcSublane"),
               f("jmDriveAfterRedTime"), f("jmIgnoreFoeProb"), f("jmIgnoreFoeSpeed"), f("jmIgnoreKeepClearTime"),
               f("pcu")))
    lines.append("</additional>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
