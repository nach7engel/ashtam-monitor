"""CTR (zonas de control) de aeropuertos y detección de entrada de la pluma."""
import json, re
from math import cos, radians, sin, pi
from pathlib import Path

from navroutes import inside, _nm

try:
    DATA = json.loads((Path(__file__).parent / "data" / "ctr.json").read_text())
except Exception as e:  # un problema con los CTR nunca debe detener los avisos
    print("CTR: no pude cargar data/ctr.json ->", repr(e))
    DATA = {"ctr": []}


def circle_poly(lat, lon, nm, n=72):
    r = nm / 60.0
    return [(lat + r * cos(2 * pi * i / n), lon + r * sin(2 * pi * i / n) / cos(radians(lat)))
            for i in range(n)]


def zone_poly(z):
    if z.get("poly"):
        return [tuple(p) for p in z["poly"]]
    c = z.get("circle")
    return circle_poly(c["lat"], c["lon"], c["nm"]) if c else []


def _ccw(a, b, c):
    return (c[0] - a[0]) * (b[1] - a[1]) > (b[0] - a[0]) * (c[1] - a[1])


def _cross(a, b, c, d):
    return _ccw(a, c, d) != _ccw(b, c, d) and _ccw(a, b, c) != _ccw(a, b, d)


def overlap(A, B):
    """¿Se tocan dos polígonos [(lat, lon)...]?"""
    if len(A) < 3 or len(B) < 3:
        return False
    if any(inside(p, B) for p in A) or any(inside(p, A) for p in B):
        return True
    for i in range(len(A)):
        for j in range(len(B)):
            if _cross(A[i], A[(i + 1) % len(A)], B[j], B[(j + 1) % len(B)]):
                return True
    return False


def ft(s):
    """'GND'/'SFC'->0, 'FL095'->9500, '9500 FT AMSL'->9500, 'UNL'->99999; AGL o desconocido->None."""
    if not s:
        return None
    t = s.upper()
    if "AGL" in t:
        return None
    if re.search(r"\b(GND|SFC)\b", t):
        return 0
    if "UNL" in t:
        return 99999
    m = re.search(r"FL\s?(\d{3})", t)
    if m:
        return int(m[1]) * 100
    m = re.search(r"(\d{3,5})\s*FT", t)
    return int(m[1]) if m else None


def plume_ft(levels):
    m = re.match(r"\s*(\S+?)\s*/\s*(\S+)\s*$", levels or "")
    return (ft(m[1]), ft(m[2])) if m else (None, None)


def vertical(levels, zone):
    p0, p1 = plume_ft(levels)
    z0, z1 = ft(zone.get("lower")), ft(zone.get("upper"))
    if None in (p0, p1, z0, z1):
        return "n/d"
    return "solapa" if (p0 <= z1 and p1 >= z0) else "sin solape"


def zones_near(ref, max_nm=80):
    if not ref:
        return []
    out = []
    for z in DATA.get("ctr", []):
        poly = zone_poly(z)
        if not poly:
            continue
        cen = (sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly))
        if _nm(ref, cen) <= max_nm:
            out.append({**z, "_poly": poly})
    return out


def evaluate(zone, sources):
    """sources: [{'src','poly','levels','current'}] -> lista con hit/vertical."""
    res = []
    for s in sources:
        hit = overlap(s["poly"], zone["_poly"])
        res.append({"src": s["src"], "current": s["current"], "hit": hit,
                    "vert": vertical(s["levels"], zone) if hit else ""})
    return res


def lines(zones, sources, missing_icao=()):
    """Texto por CTR + banderas (hay entrada actual / solo en pronóstico)."""
    out, cur, fc = [], [], []
    for z in zones:
        res = evaluate(z, sources)
        parts = []
        for r in res:
            if r["hit"]:
                v = {"solapa": "vertical conflict: YES", "sin solape": "vertical conflict: NO",
                     "n/d": "vertical conflict: N/A"}[r["vert"]]
                parts.append(f"{r['src']} ENTRA ({v})")
            else:
                parts.append(f"{r['src']} no entra")
        lim = f" [{z.get('lower', '?')}/{z.get('upper', '?')}]"
        out.append(f"{z.get('kind', 'CTR')} {z['icao']} {z.get('name', '')}{lim}: " + "; ".join(parts))
        tag = f"{z.get('kind', 'CTR')} {z['icao']}"
        if any(r["hit"] and r["current"] for r in res):
            cur.append(tag)
        elif any(r["hit"] for r in res):
            fc.append(tag)
    if missing_icao:
        out.append("CTR/ATZ sin datos cargados: " + ", ".join(missing_icao))
    return out, cur, fc
