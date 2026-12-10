"""Procedimientos de la aerolínea (APP/SID) y su afectación por la ceniza.

Datos: data/procedures.json (AIP Colombia AD 2). Un problema con este archivo
nunca debe detener los avisos: si falta o está dañado, el módulo queda vacío.
"""
import json, math
from pathlib import Path

from navroutes import clip, _nm
import ctr as ctr_mod

try:
    DATA = json.loads((Path(__file__).parent / "data" / "procedures.json").read_text())
except Exception as e:
    print("Procedimientos: no pude cargar data/procedures.json ->", repr(e))
    DATA = {"airports": []}

MAG, AMB, GRY = "#B0127A", "#E08A00", "#8A96A3"   # afectado / solo pronóstico / libre
RWY_COL = "#2B2B2B"
TAG = {"now": "AFECTADO", "fc": "PRONÓSTICO", "ok": "LIBRE"}
COL = {"now": MAG, "fc": AMB, "ok": GRY}
VT = {"solapa": "vertical conflict: YES", "sin solape": "vertical conflict: NO",
      "n/d": "vertical conflict: N/A"}


def dms(s):
    """'022705.63N 0763703.39W' -> (lat, lon) en grados decimales."""
    a, o = s.split()
    lat = int(a[0:2]) + int(a[2:4]) / 60 + float(a[4:-1]) / 3600
    lon = int(o[0:3]) + int(o[3:5]) / 60 + float(o[5:-1]) / 3600
    return (-lat if a[-1] == "S" else lat, -lon if o[-1] == "W" else lon)


def _rf(a, b, c, turn, n=24):
    """Arco RF de a a b con centro c. L = antihorario, R = horario."""
    k = math.cos(math.radians(c[0]))
    ang = lambda p: math.atan2(p[0] - c[0], (p[1] - c[1]) * k)
    r = (math.hypot(a[0] - c[0], (a[1] - c[1]) * k) + math.hypot(b[0] - c[0], (b[1] - c[1]) * k)) / 2
    t0, t1 = ang(a), ang(b)
    if turn == "L":
        while t1 <= t0:
            t1 += 2 * math.pi
    else:
        while t1 >= t0:
            t1 -= 2 * math.pi
    return [(c[0] + r * math.sin(t0 + (t1 - t0) * i / n),
             c[1] + r * math.cos(t0 + (t1 - t0) * i / n) / k) for i in range(n + 1)]


def _prepare(apt):
    if "_w" in apt:
        return apt
    apt["_w"] = {k: dms(v) for k, v in apt["wpt"].items()}
    apt["_arp"] = dms(apt["arp"])
    for P in apt["procedures"]:
        for L in P.get("legs", []) + P.get("missed", []):
            a, b = apt["_w"][L["from"]], apt["_w"][L["to"]]
            L["_path"] = (_rf(a, b, apt["_w"][L["center"]], L["turn"])
                          if L.get("type") == "RF" else [a, b])
    return apt


def airports_near(ref, max_nm=40):
    """Aeropuertos con procedimientos cargados a max_nm o menos del punto de referencia."""
    if not ref:
        return []
    out = []
    for apt in DATA.get("airports", []):
        try:
            apt = _prepare(apt)
        except Exception as e:  # dato mal escrito: se avisa y se omite ese aeropuerto
            print(f"Procedimientos {apt.get('icao', '?')}: dato inválido ->", repr(e))
            continue
        if _nm(ref, apt["_arp"]) <= max_nm:
            out.append(apt)
    return out


def evaluate(apts, sources):
    """sources: [{'src','key','poly','levels','current'}] (ASHTAM y capas del Advisory).
    -> lista de resultados por procedimiento, con los tramos afectados y su estado."""
    res = []
    for apt in apts:
        for P in apt["procedures"]:
            r = {"apt": apt, "P": P, "legs": [], "state": "ok"}
            for part in ("legs", "missed"):
                for L in P.get(part, []):
                    hits = []
                    for s in sources:
                        if len(s["poly"]) < 3:
                            continue
                        segs = [q for x, y in zip(L["_path"], L["_path"][1:]) for q in clip(x, y, s["poly"])]
                        if not segs:
                            continue
                        lo, hi = min(L["alt"]), max(L["alt"])
                        v = ctr_mod.vertical(s["levels"], {"lower": f"{lo} FT", "upper": f"{hi} FT"})
                        hits.append({"src": s, "segs": segs, "v": v,
                                     "nm": sum(_nm(q[0], q[1]) for q in segs)})
                    r["legs"].append({"L": L, "part": part, "hits": hits})
                    if hits:
                        if any(h["src"]["current"] for h in hits):
                            r["state"] = "now"
                        elif r["state"] == "ok":
                            r["state"] = "fc"
            res.append(r)
    return res


def lines(res, short):
    """Texto del aviso. short: nombres cortos de cada fuente (ASHTAM, Adv. +6 h...)."""
    out = []
    order = ["ASHTAM", "OBS", "EST", "+6", "+12", "+18"]
    for r in res:
        P = r["P"]
        kind = "APP" if P["kind"] == "APP" else "SID"
        hit = [lg for lg in r["legs"] if lg["hits"]]
        if not hit:
            out.append(f"{kind} {P['name']}: libre")
            continue
        for lg in hit:
            L = lg["L"]
            mis = " (frustrada)" if lg["part"] == "missed" else ""
            parts = []
            for h in sorted(lg["hits"], key=lambda h: order.index(h["src"]["key"])
                            if h["src"]["key"] in order else 99):
                nm = f"{h['nm']:.1f}" if h["nm"] >= .1 else "<0.1"
                parts.append(f"{short.get(h['src']['key'], h['src']['key'])} {nm} NM ({VT[h['v']]})")
            out.append(f"{kind} {P['name']}{mis} {L['from']}-{L['to']} "
                       f"[{L['alt'][0]}/{L['alt'][1]} FT]: " + "; ".join(parts))
    return out


def flags(res):
    """('now' si algún procedimiento lo toca la ceniza actual, 'fc' si solo un pronóstico, '' si ninguno)."""
    st = {r["state"] for r in res}
    return "now" if "now" in st else ("fc" if "fc" in st else "")


def points(apts):
    """Puntos que el mapa debe incluir: pista y fijos a 15 NM o menos del aeropuerto."""
    pts = []
    for apt in apts:
        for f, p in apt["_w"].items():
            if _nm(apt["_arp"], p) <= 15 and not f.startswith("PPC"):
                pts.append(p)
    return pts


def draw(ax, res, kw, xc, stroke):
    """Dibuja pista, procedimientos (APP línea simple, SID línea doble), fijos clave y placas.
    Devuelve los elementos de leyenda que corresponden."""
    import matplotlib.patheffects as pe
    from matplotlib.lines import Line2D
    from matplotlib.patches import FancyArrowPatch
    tr = ax.transData if xc == "data" else xc
    WS = [stroke]
    fixes, drew_missed = {}, False
    for r in res:
        col = COL[r["state"]]
        sid = r["P"]["kind"] == "SID"
        for lg in r["legs"]:
            miss = lg["part"] == "missed"
            if miss and not lg["hits"]:
                continue  # la frustrada solo se dibuja si está afectada
            drew_missed |= miss
            p = lg["L"]["_path"]
            xs = [q[1] for q in p]; ys = [q[0] for q in p]
            ax.plot(xs, ys, color=col, lw=2.6 if sid else 1.5, alpha=.95 if r["state"] == "ok" else .7,
                    ls=(0, (3, 2)) if miss else "-", zorder=6, path_effects=WS,
                    solid_capstyle="round", **kw)
            if sid and not miss:
                ax.plot(xs, ys, color="white", lw=.9, zorder=6.2, **kw)
            for h in lg["hits"]:
                c2 = MAG if h["src"]["current"] else AMB
                for s in h["segs"]:
                    ax.plot([s[0][1], s[1][1]], [s[0][0], s[1][0]], color=c2,
                            lw=4 if c2 == MAG else 3.4, ls="-" if c2 == MAG else (0, (2, 1.2)),
                            zorder=6.5, solid_capstyle="round", **kw)
            k = len(p) // 2  # flecha de sentido en la mitad del tramo
            a, c = (p[k - 1], p[k]) if len(p) > 2 else (p[0], ((p[0][0] + p[1][0]) / 2, (p[0][1] + p[1][1]) / 2))
            ax.add_patch(FancyArrowPatch((a[1], a[0]), (c[1], c[0]), arrowstyle="-|>", mutation_scale=11,
                                         color=col, lw=0, zorder=7.5, transform=tr))
            for f in (lg["L"]["from"], lg["L"]["to"]):
                if f.startswith("RWY") or f in ("PPN", "CLO") or f not in r["apt"]["_w"]:
                    continue
                prev = fixes.get(f)
                role = r["P"].get("roles", {}).get(f)
                c_ = col if prev is None or prev[0] == GRY else prev[0]
                fixes[f] = (c_, role if role is not None else (prev[1] if prev else None), r["apt"]["_w"][f])
    for f, (col, role, p) in fixes.items():
        ax.plot(p[1], p[0], marker="^", ms=6, color="white", mec=col, mew=1.4, zorder=7.6, **kw)
        if role is None:
            continue
        ax.annotate(f + (f" ({role})" if role else ""), xy=(p[1], p[0]), xycoords=xc, xytext=(6, 5),
                    textcoords="offset points", ha="left", va="center", fontsize=7, color=col,
                    zorder=8, path_effects=WS)
    for apt in {id(r["apt"]): r["apt"] for r in res}.values():  # pista como referencia de dirección
        for rw in apt.get("runways", []):
            ends = {k: dms(v) for k, v in rw["ends"].items()}
            (n1, p1), (n2, p2) = list(ends.items())[:2]
            ax.plot([p1[1], p2[1]], [p1[0], p2[0]], color=RWY_COL, lw=2.6, solid_capstyle="butt", zorder=8, **kw)
            for n, p, off in ((n1, p1, (-9, -5)), (n2, p2, (9, 5))):
                ax.annotate(n, xy=(p[1], p[0]), xycoords=xc, xytext=off, textcoords="offset points",
                            ha="center", va="center", fontsize=8, weight="bold", color=RWY_COL,
                            zorder=9, path_effects=WS)
    if not res:
        return []
    st = {r["state"] for r in res}
    h = []
    if "now" in st:
        h.append(Line2D([], [], color=MAG, lw=4, label="Procedimiento afectado (pluma actual)"))
    if "fc" in st:
        h.append(Line2D([], [], color=AMB, lw=3.4, ls=(0, (2, 1.2)), label="Procedimiento afectado solo en pronóstico"))
    if "ok" in st:
        h.append(Line2D([], [], color=GRY, lw=1.5, label="Procedimiento libre"))
    kinds = {r["P"]["kind"] for r in res}
    if "APP" in kinds:
        h.append(Line2D([], [], color=GRY, lw=1.5, label="APP: aproximación (línea simple)"))
    if "SID" in kinds:
        h.append(Line2D([], [], color=GRY, lw=2.6, label="SID: salida (línea doble)",
                        path_effects=[pe.Stroke(linewidth=2.6, foreground=GRY),
                                      pe.Stroke(linewidth=.9, foreground="white")]))
    if drew_missed:
        h.append(Line2D([], [], color=MAG, lw=1.4, ls=(0, (3, 2)), label="Aprox. frustrada afectada"))
    names = sorted({rw["id"] for r in res for rw in r["apt"].get("runways", [])})
    if names:
        h.append(Line2D([], [], color=RWY_COL, lw=2.6, label="Pista " + ", ".join(names)))
    return h


def badges(ax, res, xc, legend=None):
    """Placas 'APP/SID + nombre + estado'. Se colocan sin tapar la leyenda, otras placas
    ni salirse del mapa: se prueba primero la posición de los datos y luego alternativas."""
    fig = ax.figure
    rnd = fig.canvas.get_renderer()
    taken = [legend.get_window_extent(rnd)] if legend else []
    box = ax.get_window_extent(rnd)
    alt = [(0, 45), (70, 30), (-70, 30), (90, 0), (-90, 0), (70, -45), (-70, -45), (0, -55),
           (120, 50), (-120, 50), (0, 85)]
    for r in res:
        lab = r["P"].get("label", {})
        at = r["apt"]["_w"].get(lab.get("at", ""))
        if not at:
            continue
        col = COL[r["state"]]
        kind = "APP" if r["P"]["kind"] == "APP" else "SID"
        text = f"{kind}  {r['P']['name']}\n{TAG[r['state']]}"
        first = None
        for dx, dy in [(lab.get("dx", 0), lab.get("dy", 20))] + alt:
            ann = ax.annotate(text, xy=(at[1], at[0]), xycoords=xc, xytext=(dx, dy), textcoords="offset points",
                              ha="center", va="bottom", fontsize=7.6, weight="bold", color=col, zorder=9,
                              linespacing=1.3, annotation_clip=False,
                              bbox=dict(boxstyle="round,pad=0.35", fc="white", ec=col, lw=1.3, alpha=.95))
            bb = ann.get_tightbbox(rnd)
            inside = (bb.x0 >= box.x0 and bb.x1 <= box.x1 and bb.y0 >= box.y0 and bb.y1 <= box.y1)
            if inside and not any(bb.overlaps(t) for t in taken):
                taken.append(bb)
                if first is not None:
                    first.remove()
                first = None
                break
            if first is None:
                first = ann  # se conserva la preferida si ninguna alternativa sirve
            else:
                ann.remove()
        if first is not None:
            taken.append(first.get_tightbbox(rnd))
