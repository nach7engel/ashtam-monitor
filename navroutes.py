"""Aerovías y VOR comprometidos por la pluma (datos: AIP Colombia ENR 3.1/3.2/4.1)."""
import json, re
from math import radians, sin, cos, asin, sqrt
from pathlib import Path

NAV = json.loads((Path(__file__).parent / "data" / "navdata.json").read_text())
ROUTES, VORS = NAV["routes"], NAV["vors"]
RID = r"(?:[ABGRVWZ]\d{2,3}|U[A-Z]\d{2,3})"


def _nm(a, b):
    p1, p2 = radians(a[0]), radians(b[0])
    h = sin((p2 - p1) / 2) ** 2 + cos(p1) * cos(p2) * sin(radians(b[1] - a[1]) / 2) ** 2
    return 2 * 3440.065 * asin(sqrt(h))


def inside(pt, poly):
    """Punto (lat, lon) dentro de polígono [(lat, lon)...] (ray casting)."""
    y, x = pt
    ins = False
    for i in range(len(poly)):
        y1, x1 = poly[i]; y2, x2 = poly[(i + 1) % len(poly)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            ins = not ins
    return ins


def clip(a, b, poly):
    """Tramos de a->b (lat, lon) que quedan dentro del polígono."""
    ts = [0.0, 1.0]
    for i in range(len(poly)):
        c, d = poly[i], poly[(i + 1) % len(poly)]
        r = (b[0] - a[0], b[1] - a[1]); s = (d[0] - c[0], d[1] - c[1])
        den = r[0] * s[1] - r[1] * s[0]
        if abs(den) < 1e-12:
            continue
        q = (c[0] - a[0], c[1] - a[1])
        t = (q[0] * s[1] - q[1] * s[0]) / den
        u = (q[0] * r[1] - q[1] * r[0]) / den
        if 0 < t < 1 and 0 <= u <= 1:
            ts.append(t)
    ts.sort()
    out = []
    for t0, t1 in zip(ts, ts[1:]):
        if t1 - t0 < 1e-9:
            continue
        m = (t0 + t1) / 2
        if inside((a[0] + (b[0] - a[0]) * m, a[1] + (b[1] - a[1]) * m), poly):
            p0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
            p1 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
            if out and abs(out[-1][1][0] - p0[0]) < 1e-9 and abs(out[-1][1][1] - p0[1]) < 1e-9:
                out[-1] = (out[-1][0], p1)
            else:
                out.append((p0, p1))
    return out


def parse_h(h):
    """Campo H -> {ruta: (extremo1, extremo2) o None}. Ej: 'R567 BTN VOR/DME PPN AND REP KUDGA'."""
    found = {}
    ms = list(re.finditer(rf"\b({RID})\b", h))
    for i, m in enumerate(ms):
        seg = h[m.end(): ms[i + 1].start() if i + 1 < len(ms) else len(h)]
        span = None
        b = re.search(r"\bBTN\b(.*?)\bAND\b(.*)", seg, re.S)
        if b:
            ends = []
            for part in b.groups():
                toks = [x for x in re.findall(r"[A-Z0-9ÁÉÍÓÚÑ]+", part)
                        if x not in ("VOR", "DME", "DVOR", "REP", "OVER", "NDB", "AND", "BTN")]
                ends.append(toks[0] if part is b.group(1) and toks else (toks[-1] if toks else None))
            if all(ends):
                span = (ends[0], ends[1])
        found[m.group(1)] = span
    return found


def _idx(pts, tok):
    for i, p in enumerate(pts):
        if tok == p.get("ident") or tok == p["name"] or p["name"].startswith(tok):
            return i
    return None


def affected(block_h, poly):
    """Tramos de aerovía dentro de la pluma + VOR comprometidos."""
    named = parse_h(block_h or "")
    pieces, pts = [], []
    if len(poly) >= 3:
        for rid, rp in ROUTES.items():
            i0, i1 = 0, len(rp) - 1
            sp = named.get(rid)
            if sp:
                a, b = _idx(rp, sp[0]), _idx(rp, sp[1])
                if a is not None and b is not None and a != b:
                    i0, i1 = min(a, b), max(a, b)
            for i in range(i0, i1):
                A, B = rp[i], rp[i + 1]
                for p0, p1 in clip((A["lat"], A["lon"]), (B["lat"], B["lon"]), poly):
                    pieces.append({"route": rid, "frm": A["name"], "to": B["name"],
                                   "p0": p0, "p1": p1, "nm": _nm(p0, p1),
                                   "lower": A.get("lower"), "mea": A.get("mea"),
                                   "cls": A.get("cls"), "in_h": rid in named})
                    pts += [p0, p1]
    vors = []
    h_ids = set(re.findall(r"\b([A-Z]{3})\b", block_h or ""))
    for v in VORS:
        ins = len(poly) >= 3 and inside((v["lat"], v["lon"]), poly)
        cit = v["ident"] in h_ids and re.search(rf"VOR\S*\s+{v['ident']}\b", block_h or "")
        if ins or cit:
            vors.append({**v, "dentro": bool(ins)}); pts.append((v["lat"], v["lon"]))
    missing = [r for r in named if r not in ROUTES]
    no_cross = [r for r in named if r in ROUTES and not any(p["route"] == r for p in pieces)]
    return {"pieces": pieces, "vors": vors, "pts": pts, "named": named,
            "missing": missing, "no_cross": no_cross}


def summary_lines(aff):
    out = []
    by = {}
    for p in aff["pieces"]:
        by.setdefault((p["route"], p["frm"], p["to"]), []).append(p)
    for (rid, frm, to), ps in by.items():
        nm = sum(p["nm"] for p in ps)
        lim = ""
        if ps[0]["lower"]:
            lim = f"; límite inf. {ps[0]['lower']}" + (f", MEA {ps[0]['mea']}" if ps[0]["mea"] else "")
        tag = " (citada en H)" if ps[0]["in_h"] else ""
        out.append(f"{rid} {frm}-{to}: {nm:.0f} NM dentro{lim}{tag}")
    for v in aff["vors"]:
        out.append(f"VOR {v['ident']} ({v['name']}): " + ("dentro del área" if v["dentro"] else "citado en H"))
    for r in aff["no_cross"]:
        out.append(f"{r} citada en H pero su tramo no cruza el área F")
    for r in aff["missing"]:
        out.append(f"{r} citada en H: sin datos en la base cargada")
    return out


def affected_multi(block_h, sources):
    """Tramos de aerovía y VOR afectados por cada fuente de ceniza.

    sources: [{'src','key','poly','levels','current'}] -> ASHTAM, Advisory obs./est. y pronósticos.
    El campo H del ASHTAM solo acota los tramos de la fuente ASHTAM; para el
    Advisory se usa la ruta completa y se recorta con cada polígono."""
    named = parse_h(block_h or "")
    pieces, pts, vors = [], [], {}
    h_ids = set(re.findall(r"\b([A-Z]{3})\b", block_h or ""))
    for s in sources:
        poly = s["poly"]
        if len(poly) < 3:
            continue
        is_ash = s["key"] == "ASHTAM"
        for rid, rp in ROUTES.items():
            i0, i1 = 0, len(rp) - 1
            sp = named.get(rid) if is_ash else None
            if sp:
                a, b = _idx(rp, sp[0]), _idx(rp, sp[1])
                if a is not None and b is not None and a != b:
                    i0, i1 = min(a, b), max(a, b)
            for i in range(i0, i1):
                A, B = rp[i], rp[i + 1]
                for p0, p1 in clip((A["lat"], A["lon"]), (B["lat"], B["lon"]), poly):
                    pieces.append({"route": rid, "frm": A["name"], "to": B["name"],
                                   "p0": p0, "p1": p1, "nm": _nm(p0, p1),
                                   "lower": A.get("lower"), "upper": A.get("upper"),
                                   "mea": A.get("mea"), "cls": A.get("cls"),
                                   "in_h": is_ash and rid in named,
                                   "src": s["src"], "key": s["key"], "levels": s["levels"],
                                   "current": s["current"]})
                    pts += [p0, p1]
        for v in VORS:
            if inside((v["lat"], v["lon"]), poly):
                e = vors.setdefault(v["ident"], {**v, "srcs": [], "citado": False})
                e["srcs"].append(s["key"])
    for v in VORS:  # VOR citados en el campo H del ASHTAM
        if v["ident"] in h_ids and re.search(rf"VOR\S*\s+{v['ident']}\b", block_h or ""):
            e = vors.setdefault(v["ident"], {**v, "srcs": [], "citado": False})
            e["citado"] = True
    for v in vors.values():
        pts.append((v["lat"], v["lon"]))
    ash_pieces = {p["route"] for p in pieces if p["key"] == "ASHTAM"}
    return {"pieces": pieces, "vors": list(vors.values()), "pts": pts, "named": named,
            "missing": [r for r in named if r not in ROUTES],
            "no_cross": [r for r in named if r in ROUTES and r not in ash_pieces
                         and any(s["key"] == "ASHTAM" and len(s["poly"]) >= 3 for s in sources)]}
