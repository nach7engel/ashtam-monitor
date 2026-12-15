#!/usr/bin/env python3
"""Monitor del ASHTAM de Aerocivil -> notificación ntfy (texto + mapa)."""
import hashlib, json, os, re, smtplib, sys, time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from airports import nearby, compass
from navroutes import affected, affected_multi, summary_lines
import advisory as adv_mod
import ctr as ctr_mod
import procedures as proc_mod

URL = os.getenv("ASHTAM_URL",
    "https://www.aerocivil.gov.co/proveedor_servicios/publicaciones/4410/ashtam/")
ADVISORY_URL = os.getenv("ADVISORY_URL") or ("https://www.ospo.noaa.gov/products/atmosphere/"
                                              "vaac/volcanoes/PURACE.html")
APP_NAME, VERSION, AUTHOR = "AshWatch", "1.1.0 (Beta)", "Dispatch Standards - Avianca Group"
FOOT_GRAPH = f"By {AUTHOR} © 2026\n{APP_NAME}\nVersion {VERSION}"
FOOT_TXT = f"{APP_NAME} v{VERSION} | By {AUTHOR} © 2026"
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
FORCE = os.getenv("FORCE", "").lower() in ("1", "true", "yes")
STATE = Path("state/last.json")
NO_BASEMAP = False  # True: mapa sin costas/fronteras (si falla la descarga del fondo)
MAP = Path("state/ashtam.png")
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
           "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept-Language": "es-CO,es;q=0.9,en;q=0.8"}


def fetch_text(url=None):
    last = None
    for i in range(3):  # hasta 3 intentos por si la página tarda o falla una vez
        try:
            r = requests.get(url or URL, headers=HEADERS, timeout=60)
            r.raise_for_status()
            return _clean(r.text)
        except Exception as e:
            last = e
            print(f"Lectura {url or URL} intento {i + 1}/3 falló: {e!r}")
            time.sleep(4)
    raise last


def _clean(html):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    return soup.get_text("\n", strip=True)


LEVEL_RE = re.compile(r"\b(SFC|FL\d{3})\s*/\s*(FL\d{3})")
ASH_START = re.compile(r"^\(?\s*ASHTAM\s+\d")
STOP = re.compile(r"^(?:Vistas|Publicaci[oó]n|Modificaci[oó]n|FECHA DE VIGENCIA|Compartir|Imprimir)\b", re.I)


def parse(text):
    """Extrae cada ASHTAM de la página: campos A) a K) y su vigencia."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    blocks, vals = [], []
    i = 0
    while i < len(lines):
        if ASH_START.match(lines[i]):
            prev = " ".join(lines[max(0, i - 6):i])
            vm = re.findall(r"(?:VALIDITY DATE TIL|HASTA)\D{0,20}(\d{10,12})", prev, re.I)
            chunk, seen_k, j = [], False, i
            while j < len(lines):
                l = lines[j]
                if j > i and (STOP.match(l) or ASH_START.match(l)):
                    break
                if seen_k and re.search(r"[a-záéíóúñ]", l):
                    break  # tras el campo K, el texto del ASHTAM va en mayúsculas
                chunk.append(l)
                if re.match(r"K\)", l):
                    seen_k = True
                if seen_k and l.endswith(")") and l != "K)":
                    j += 1
                    break
                j += 1
            joined = " ".join(chunk)
            parts = re.split(r"\s+(?=[A-K]\)(?:\s|$))", joined)
            blocks.append("\n".join(x.strip() for x in parts))
            vals.append(vm[-1] if vm else "")
            i = j
        else:
            i += 1
    mod = re.search(r"Modificaci[oó]n:\s*([\d/]+)", text)
    return {"validity": vals[0] if vals else "", "validities": vals,
            "modified": mod.group(1) if mod else "", "blocks": blocks}


def coords(block):
    """Coordenadas ICAO tipo 0216N 07623W (ddmmN dddmmW) o con segundos."""
    pts = []
    pat = r"(\d{2})(\d{2})(\d{2})?\s?([NS])\s?(\d{3})(\d{2})(\d{2})?\s?([EW])"
    for m in re.finditer(pat, block):
        la = int(m[1]) + int(m[2]) / 60 + (int(m[3]) / 3600 if m[3] else 0)
        lo = int(m[5]) + int(m[6]) / 60 + (int(m[7]) / 3600 if m[7] else 0)
        pts.append((-la if m[4] == "S" else la, -lo if m[8] == "W" else lo))
    return pts


def field(block, letter):
    m = re.search(rf"^{letter}\)\s*(.*)$", block, re.M)
    return m.group(1).strip() if m else ""


def ref_point(block):
    """Punto de referencia: el volcán (campo D) o el centro del área (F)."""
    v = coords(field(block, "D"))
    if v:
        return v[0]
    p = coords(field(block, "F"))
    if p:
        return (sum(a for a, _ in p) / len(p), sum(b for _, b in p) / len(p))
    return None


def airport_lines(block):
    out = []
    for a in nearby(ref_point(block)):
        out.append(f"{a['icao']} {a['name']}: {a['nm']:.0f} NM al {compass(a['brg'])} del volcán")
    return out


SHORT = {"ASHTAM": "ASHTAM", "OBS": "Adv. obs.", "EST": "Adv. est.",
         "+6": "Adv. +6 h", "+12": "Adv. +12 h", "+18": "Adv. +18 h"}
ORDER = ["ASHTAM", "OBS", "EST", "+6", "+12", "+18"]


def route_lines(block, adv=None):
    """Aerovías y VOR afectados por el ASHTAM y por cada capa del Advisory."""
    aff = affected_multi(field(block, "H") if block else "", plume_sources(block, adv))
    groups = {}
    for p in aff["pieces"]:
        g = groups.setdefault((p["route"], p["frm"], p["to"]), {"p": p, "src": {}})
        g["src"].setdefault(p["key"], {"nm": 0.0, "levels": p["levels"]})["nm"] += p["nm"]
    out = []
    for (rid, frm, to), g in groups.items():
        p = g["p"]
        parts = []
        for k in sorted(g["src"], key=ORDER.index):
            d = g["src"][k]
            v = ctr_mod.vertical(d["levels"], {"lower": p["lower"], "upper": p["upper"]})
            vt = {"solapa": "vertical conflict: YES", "sin solape": "vertical conflict: NO",
                  "n/d": "vertical conflict: N/A"}[v]
            nm = f"{d['nm']:.0f}" if d["nm"] >= 1 else "<1"
            parts.append(f"{SHORT[k]} {nm} NM ({vt})")
        lim = f" [{p['lower'] or '?'}/{p['upper'] or '?'}" + (f", MEA {p['mea']}" if p["mea"] else "") + "]"
        h = " (citada en H)" if p["in_h"] else ""
        out.append(f"{rid} {frm}-{to}{lim}{h}: " + "; ".join(parts))
    for v in aff["vors"]:
        why = [SHORT[k] for k in sorted(set(v["srcs"]), key=ORDER.index)]
        if v["citado"]:
            why.append("citado en H")
        out.append(f"VOR {v['ident']} ({v['name']}): " + ", ".join(why))
    for r in aff["no_cross"]:
        out.append(f"{r} citada en H pero su tramo no cruza el área F")
    for r in aff["missing"]:
        out.append(f"{r} citada en H: sin datos en la base cargada")
    return out


def plume_sources(block, adv):
    """Polígonos de ceniza con sus niveles: ASHTAM (obs.) y capas del Advisory."""
    out = []
    if block:
        poly = coords(field(block, "F"))
        lv = LEVEL_RE.search(field(block, "F"))
        if len(poly) >= 3:
            out.append({"src": "ASHTAM", "key": "ASHTAM", "poly": poly, "current": True,
                        "levels": f"{lv[1]}/{lv[2]}" if lv else ""})
    if adv:
        for L in adv["layers"]:
            if len(L["poly"]) >= 3:
                out.append({"src": "Advisory " + adv_mod.ES.get(L["key"], L["key"]),
                            "key": L["key"], "poly": L["poly"], "levels": L["levels"],
                            "current": L["key"] in ("OBS", "EST")})
    return out


def ctr_for(block, adv):
    """Texto y banderas de entrada de la pluma a CTR/ATZ cercanos."""
    ref = ref_point(block) if block else (adv["psn"] if adv and adv.get("psn") else None)
    zones = ctr_mod.zones_near(ref, 40)
    have = {z["icao"] for z in zones}
    missing = [a["icao"] for a in nearby(ref, max_nm=30, min_n=0, max_n=5)
               if a["icao"] not in have]
    srcs = plume_sources(block, adv)
    if zones and not srcs:
        return [f"{z.get('kind', 'CTR')} {z['icao']}: sin polígono de ceniza que evaluar"
                for z in zones] + (["CTR/ATZ sin datos cargados: " + ", ".join(missing)]
                                   if missing else []), [], []
    return ctr_mod.lines(zones, srcs, missing)


def proc_for(block, adv):
    """Procedimientos de la aerolínea afectados (texto) y bandera now/fc/''."""
    ref = ref_point(block) if block else (adv["psn"] if adv and adv.get("psn") else None)
    apts = proc_mod.airports_near(ref, 40)
    if not apts:
        return [], ""
    res = proc_mod.evaluate(apts, plume_sources(block, adv))
    return proc_mod.lines(res, SHORT), proc_mod.flags(res)


ADV_STYLE = {"OBS": ("#6A1B9A", "--"), "EST": ("#6A1B9A", "--"), "+6": ("#1565C0", (0, (4, 1.5, 1, 1.5))),
             "+12": ("#2E7D32", ":"), "+18": ("#616161", (0, (1, 3)))}


def make_map(block, path, adv=None):
    """Mapa del ASHTAM (block) y/o del Advisory VAAC (adv); cualquiera puede faltar."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    poly = coords(field(block, "F")) if block else []
    volcano = coords(field(block, "D")) if block else []
    if not volcano and adv and adv.get("psn"):
        volcano = [adv["psn"]]
    ref = ref_point(block) if block else (adv["psn"] if adv else None)
    apts = nearby(ref, max_nm=50, min_n=1, max_n=4)
    srcs = plume_sources(block, adv)
    aff = affected_multi(field(block, "H") if block else "", srcs)
    layers = adv["layers"] if adv else []
    advpts = [pt for L in layers for pt in L["poly"]]
    zones = ctr_mod.zones_near(ref, 40)
    zres = {z["icao"] + z.get("kind", "CTR"): ctr_mod.evaluate(z, srcs) for z in zones}
    zpts = [pt for z in zones for pt in z["_poly"]]
    try:
        papts = proc_mod.airports_near(ref, 40)
        pres = proc_mod.evaluate(papts, srcs)
        ppts = proc_mod.points(papts)
    except Exception as e:  # los procedimientos nunca deben impedir el mapa
        print("Procedimientos (mapa): ERROR ->", repr(e))
        papts, pres, ppts = [], [], []
    allpts = poly + volcano + advpts + zpts + ppts + [(x["lat"], x["lon"]) for x in apts] + aff["pts"]
    if not allpts:
        return False
    lats = [p[0] for p in allpts]; lons = [p[1] for p in allpts]
    span = max(max(lats) - min(lats), max(lons) - min(lons), 0.3)
    half = span / 2 + max(0.15, span * 0.15)
    clon = (max(lons) + min(lons)) / 2
    # el espacio libre queda arriba, donde va la leyenda (arriba a la izquierda)
    bottom = min(lats) - (half - span / 2) * 0.5
    ext = [clon - half, clon + half, bottom, bottom + 2 * half]
    code = (field(block, "E") if block else (adv or {}).get("color", "")).upper()
    color = {"RED": "red", "ORANGE": "darkorange", "YELLOW": "gold",
             "GREEN": "green"}.get(code, "darkorange" if block else "#6A1B9A")
    try:
        if NO_BASEMAP:
            raise ImportError("fondo desactivado")
        import cartopy.crs as ccrs, cartopy.feature as cf
        fig = plt.figure(figsize=(8, 8))
        ax = plt.axes(projection=ccrs.PlateCarree())
        ax.set_extent(ext, crs=ccrs.PlateCarree())
        ax.add_feature(cf.LAND, facecolor="#efefe6")
        ax.add_feature(cf.OCEAN, facecolor="#cfe3f3")
        ax.add_feature(cf.COASTLINE.with_scale("10m"), linewidth=0.6)
        ax.add_feature(cf.BORDERS.with_scale("10m"), linewidth=0.6, linestyle="--")
        ax.gridlines(draw_labels=True, linewidth=0.3)
        kw = {"transform": ccrs.PlateCarree()}
        xc = ccrs.PlateCarree()._as_mpl_transform(ax)
    except Exception:
        fig, ax = plt.subplots(figsize=(8, 8))
        ax.set_xlim(ext[0], ext[1]); ax.set_ylim(ext[2], ext[3])
        ax.set_aspect("equal"); ax.grid(alpha=.3)
        kw = {}
        xc = "data"
    handles = []
    # CTR / ATZ del AIP (contorno verde azulado)
    for z in zones:
        kind = z.get("kind", "CTR")
        entra = any(r["hit"] for r in zres[z["icao"] + kind])
        zx = [q[1] for q in z["_poly"]] + [z["_poly"][0][1]]
        zy = [q[0] for q in z["_poly"]] + [z["_poly"][0][0]]
        lw, ls = (2.6, "-") if kind == "CTR" else (1.5, (0, (4, 2)))
        ax.plot(zx, zy, color="#00796B", lw=lw, ls=ls, zorder=4, **kw)
        top = max(range(len(z["_poly"])), key=lambda i: z["_poly"][i][0])
        ax.text(z["_poly"][top][1], z["_poly"][top][0], f" {kind} {z['icao']}",
                fontsize=8, weight="bold", color="#00796B", va="bottom", zorder=6, **kw)
        handles.append(Line2D([], [], color="#00796B", lw=lw, ls=ls,
                              label=f"{kind} {z.get('name', '')} {z.get('lower', '')}/{z.get('upper', '')}"
                                    + (" - PLUMA ENTRA" if entra else "")))
    # Advisory VAAC: capas con color y trazo distintos (sin relleno fuerte)
    for L in layers:
        col, ls = ADV_STYLE.get(L["key"], ("#444444", "-"))
        name = adv_mod.ES.get(L["key"], L["key"])
        lab = f"Advisory {name} {L['time']}".strip()
        if L["poly"] and len(L["poly"]) >= 3:
            xs = [q[1] for q in L["poly"]]; ys = [q[0] for q in L["poly"]]
            ax.fill(xs, ys, color=col, alpha=0.06, zorder=2, **kw)
            ax.plot(xs, ys, color=col, ls=ls, lw=2.2, zorder=3, **kw)
            handles.append(Line2D([], [], color=col, ls=ls, lw=2.2,
                                  label=f"{lab} {L['levels']}"))
        else:
            txt = L["none"]
            txt = ("sin ceniza esperada" if "NO VA EXP" in txt else
                   "no identificable en satélite" if "NOT IDENTIFIABLE" in txt else txt)
            handles.append(Line2D([], [], color="none", label=f"{lab}: {txt}"))
    # ASHTAM (observado): relleno del color de alerta
    if len(poly) >= 3:
        ax.fill([q[1] for q in poly], [q[0] for q in poly],
                color=color, alpha=0.35, zorder=2, **kw)
        ax.plot([q[1] for q in poly] + [poly[0][1]],
                [q[0] for q in poly] + [poly[0][0]], color=color, lw=2, zorder=3, **kw)
        lv = LEVEL_RE.search(field(block, "F"))
        num = re.search(r"ASHTAM\s+(\d+)", block)
        handles.insert(0, Patch(facecolor=color, alpha=0.5, edgecolor=color,
                                label=f"ASHTAM {num[1] if num else ''} (obs.)"
                                      + (f" {lv[1]}/{lv[2]}" if lv else "")))
    elif poly:
        ax.plot([q[1] for q in poly], [q[0] for q in poly], color=color, lw=2, **kw)
    if volcano:
        ax.plot(volcano[0][1], volcano[0][0], "^", color="black", ms=11, zorder=4, **kw)
        nm = field(block, "C") if block else adv["volcano"]
        ax.text(volcano[0][1], volcano[0][0], "  " + nm, fontsize=9, weight="bold", **kw)
    def note(lon, lat, text, dx=5, dy=5, ha="left", va="bottom", **st):
        ax.annotate(text, xy=(lon, lat), xycoords=xc, xytext=(dx, dy),
                    textcoords="offset points", ha=ha, va=va, zorder=8, **st)

    # Aerovías afectadas: solo el tramo dentro de algún polígono (ASHTAM o Advisory),
    # en rojo y delgado. El detalle por fuente va en el texto del aviso.
    import matplotlib.patheffects as pe
    for pc in aff["pieces"]:
        xs = [pc["p0"][1], pc["p1"][1]]; ys = [pc["p0"][0], pc["p1"][0]]
        ax.plot(xs, ys, color="white", lw=3.8, solid_capstyle="butt", zorder=5, **kw)
        ax.plot(xs, ys, color="#C00000", lw=2.0, solid_capstyle="butt", zorder=5.5, **kw)
    best = {}  # una etiqueta por aerovía, sobre su tramo más largo
    for pc in aff["pieces"]:
        if pc["route"] not in best or pc["nm"] > best[pc["route"]]["nm"]:
            best[pc["route"]] = pc
    for rid, pc in best.items():
        note((pc["p0"][1] + pc["p1"][1]) / 2, (pc["p0"][0] + pc["p1"][0]) / 2, rid,
             dx=6, dy=6, fontsize=8.5, weight="bold", color="#C00000",
             path_effects=[pe.withStroke(linewidth=2.5, foreground="white")])
    if aff["pieces"]:
        handles.append(Line2D([], [], color="#C00000", lw=2.0,
                              label="Aerovía afectada (tramo dentro de la pluma)"))
    # Procedimientos de la aerolínea (APP/SID) y pista
    try:
        handles += proc_mod.draw(ax, pres, kw, xc, pe.withStroke(linewidth=2.6, foreground="white"))
    except Exception as e:
        print("Procedimientos (dibujo): ERROR ->", repr(e))
    for v in aff["vors"]:
        ax.plot(v["lon"], v["lat"], "D", color="#C00000", ms=8,
                markeredgecolor="white", zorder=6, **kw)
        note(v["lon"], v["lat"], "VOR " + v["ident"], dx=-7, dy=7, ha="right",
             fontsize=9, weight="bold", color="#C00000")
    for x in apts:
        ax.plot(x["lon"], x["lat"], "o", color="#185FA5", ms=7,
                markeredgecolor="white", **kw)
        note(x["lon"], x["lat"], f"{x['icao']} {x['name']}", dx=7, dy=-7, va="top",
             fontsize=8, color="#0C447C")
    if block:
        head = block.splitlines()[0].lstrip("(")
        title = f"{head} | {field(block, 'A')} | {field(block, 'E')}"
    else:
        title = f"Advisory VAAC {adv['nr']}"
    if adv and block:
        title += f"\nAdvisory VAAC {adv['nr']} | DTG {adv['dtg']}"
    ax.set_title(title, fontsize=10)
    leg = None
    if handles:
        leg = ax.legend(handles=handles, loc="upper left", fontsize=7.5, framealpha=0.92,
                        handlelength=4.2)
    try:
        proc_mod.badges(ax, pres, xc, leg)
    except Exception as e:
        print("Procedimientos (placas): ERROR ->", repr(e))
    fig.text(0.5, 0.0, FOOT_GRAPH, ha="center", va="top", fontsize=8,
             color="#444444", linespacing=1.3)
    fig.savefig(path, dpi=130, bbox_inches="tight")
    return True


def skyvector_link(block):
    pts = coords(field(block, "F")) or coords(field(block, "D"))
    if not pts:
        return URL
    lat = sum(p[0] for p in pts) / len(pts); lon = sum(p[1] for p in pts) / len(pts)
    return f"https://skyvector.com/?ll={lat:.4f},{lon:.4f}&chart=301&zoom=6"


def cut_bytes(text, n=3990):
    """Corta a n bytes (límite de ntfy) conservando siempre el pie final."""
    b = text.encode("utf-8")
    if len(b) <= n:
        return text
    tail = ("\n\n" + FOOT_TXT) if text.endswith(FOOT_TXT) else ""
    room = n - len(tail.encode("utf-8")) - 4
    return b[:room].decode("utf-8", "ignore") + "…" + tail


def _ntfy_check(r):
    """Si ntfy rechaza el envío, deja en el registro el motivo exacto que responde."""
    if r.status_code >= 400:
        print(f"ntfy respondió {r.status_code}: {r.text[:300]}")
    r.raise_for_status()


APNS_MAX = 3800  # Apple descarta (sin avisar) un push de más de 4096 bytes; se deja margen


def apns_bytes(p):
    """Tamaño aproximado del push que ntfy.sh manda al iPhone (vía Firebase/APNs).
    ntfy copia el mensaje COMPLETO + título + click + botones al push, y si pasa de
    4 KB Apple lo descarta: el texto no llega al iPhone aunque ntfy respondió 200."""
    acts = json.dumps([{"id": "x" * 10, "action": a["action"], "label": a["label"],
                        "clear": False, "url": a["url"]} for a in p["actions"]],
                      separators=(",", ":"), ensure_ascii=False)
    data = {"id": "x" * 12, "time": "1765000000", "event": "message", "topic": p["topic"],
            "sequence_id": "x" * 12, "priority": str(p["priority"]), "tags": ",".join(p["tags"]),
            "click": p["click"], "icon": "", "title": p["title"], "message": p["message"],
            "content_type": "", "encoding": "", "actions": acts}
    s = json.dumps({"aps": {"alert": {"title": p["title"], "body": p["message"][:100]},
                            "mutable-content": 1}, **data}, separators=(",", ":"), ensure_ascii=False)
    return len(s.encode("utf-8")) + 5 * sum(s.count(c) for c in "<>&") + 200  # 200: claves de Firebase


ANALYSIS_HDRS = ("=== AEROVÍAS", "=== CTR", "=== PROCEDIMIENTOS")


def split_official(message):
    """Separa el texto oficial (ASHTAM + Advisory tal como se publican) del análisis del monitor."""
    body = message[:-len(FOOT_TXT)].rstrip() if message.endswith(FOOT_TXT) else message
    cut = min([i for i in (body.find("\n\n" + h) for h in ANALYSIS_HDRS) if i >= 0] or [len(body)])
    return body[:cut].strip(), body[cut:].strip()


def ntfy_text(title, message, click, repo_url=None):
    """Envía el texto COMPLETO, sin resumir ni recortar nada.
    - Si cabe en el aviso del iPhone: un solo mensaje.
    - Si no: 1/N = ASHTAM y Advisory oficiales; 2/N... = aerovías, CTR/ATZ y procedimientos.
      Se divide por secciones (y, solo si una sección sola no cabe, por líneas)."""
    base = {"topic": NTFY_TOPIC, "title": title, "priority": 4, "tags": ["volcano", "warning"],
            "click": click,
            "actions": [{"action": "view", "label": "Ver ASHTAM", "url": URL},
                        {"action": "view", "label": "Advisory", "url": ADVISORY_URL}]
                       + ([{"action": "view", "label": "Repositorio", "url": repo_url}] if repo_url else [])}
    rest = {**base, "actions": []}  # los mensajes 2/N... van sin botones (ya están en el 1/N): más espacio
    t_rest = f"{APP_NAME} (9/9): impacto en aerovías, CTR y procedimientos"
    pad = "\n\n(Continúa en el mensaje 9/9.)\n\n" + FOOT_TXT

    def fits(t, msg, b=None):
        return apns_bytes({**(b or base), "title": t, "message": msg}) <= APNS_MAX

    def pack(text, t, b=None):
        """Agrupa secciones en mensajes que quepan; nunca corta una línea."""
        units = []
        for sec in re.split(r"\n\n(?==== )", text):
            if fits(t, sec + pad, b):
                units.append(sec)
                continue
            cur = ""  # sección demasiado larga: se parte por líneas
            for line in sec.split("\n"):
                if cur and not fits(t, cur + "\n" + line + pad, b):
                    units.append(cur)
                    cur = line
                else:
                    cur = (cur + "\n" + line) if cur else line
            if cur:
                units.append(cur)
        out, cur = [], ""
        for u in units:
            if cur and not fits(t, cur + "\n\n" + u + pad, b):
                out.append(cur)
                cur = u
            else:
                cur = (cur + "\n\n" + u) if cur else u
        return out + ([cur] if cur else [])

    if fits(title, message):
        msgs = [(title, message, base)]
    else:
        official, analysis = split_official(message)
        parts = pack(official, title + " (9/9)") + (pack(analysis, t_rest, rest) if analysis else [])
        n = len(parts)
        msgs = []
        for i, txt in enumerate(parts, 1):
            t = f"{title} ({i}/{n})" if i == 1 else f"{APP_NAME} ({i}/{n}): impacto en aerovías, CTR y procedimientos"
            more = f"\n\n(Continúa en el mensaje {i + 1}/{n}.)" if i < n else ""
            msgs.append((t, txt + more + "\n\n" + FOOT_TXT, base if i == 1 else rest))
    for t, msg, b in msgs:
        p = {**b, "title": t, "message": msg}
        print(f"ntfy texto: {len(msg.encode())} bytes, aviso iPhone aprox. {apns_bytes(p)} bytes (máx. 4096)")
        r = requests.post(NTFY_SERVER, timeout=30, json=p)
        _ntfy_check(r)


def ntfy_image(path, caption):
    with open(path, "rb") as f:
        r = requests.put(f"{NTFY_SERVER}/{NTFY_TOPIC}", data=f, timeout=60,
                         headers={"Filename": "ashtam.png", "Priority": "high",
                                  "Title": "Mapa de la restriccion",
                                  "Message": caption.encode("ascii", "ignore").decode()})
    r.raise_for_status()


def send_email(subject, body, images):
    """Correo por SMTP (opcional): texto completo + mapas adjuntos."""
    user = os.getenv("EMAIL_USER", "")
    pwd = os.getenv("EMAIL_PASSWORD", "")
    to = [x.strip() for x in os.getenv("EMAIL_TO", "").split(",") if x.strip()]
    if not (user and pwd and to):
        print("Correo: sin configurar, se omite.")
        return None
    host = os.getenv("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.getenv("SMTP_PORT") or "587")
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content(body)
    for i, img in enumerate(images, 1):
        msg.add_attachment(Path(img).read_bytes(), maintype="image", subtype="png",
                           filename=f"ashtam_mapa_{i}.png")
    try:
        if port == 465:
            srv = smtplib.SMTP_SSL(host, port, timeout=30)
        else:
            srv = smtplib.SMTP(host, port, timeout=30)
            srv.starttls()
        with srv:
            srv.login(user, pwd)
            srv.send_message(msg)
        print(f"Correo enviado a {len(to)} dirección(es).")
        return True
    except Exception as e:  # no detener el aviso por ntfy si falla el correo
        print("Correo: ERROR ->", repr(e))
        return False


def pair_blocks(blocks, adv):
    """Une cada ASHTAM con el Advisory del mismo volcán; si el Advisory no
    tiene ASHTAM (todavía), se grafica solo."""
    pairs, used = [], False
    for b in blocks:
        hit = bool(adv and adv["name"] and adv["name"] in field(b, "C").upper())
        used = used or hit
        pairs.append((b, adv if hit else None))
    if adv and not used:
        pairs.append((None, adv))
    return pairs


def ashtam_section(data, label):
    body = "\n\n".join((f"Vigente hasta: {v}\n" if v else "") + b
                        for b, v in zip(data["blocks"], data["validities"]))
    for b in data["blocks"]:
        al = airport_lines(b)
        if al:
            body += "\n\nAeropuertos cercanos (" + field(b, "C") + "):\n" + "\n".join(al)
    nums = [m.group(1) for b in data["blocks"] for m in [re.search(r"ASHTAM\s+(\d+)", b)] if m]
    return f"=== ASHTAM {', '.join(nums)} | {label} ===\n" + body


def advisory_section(adv, label, blocks):
    extra = []
    for b in blocks:
        if adv["name"] and adv["name"] in field(b, "C").upper():
            m = re.search(r"(\d{4}/\d+)", field(b, "J"))
            if m and m.group(1) != adv["nr"]:
                extra.append(f"Nota: el ASHTAM cita el Advisory {m.group(1)}; "
                             f"el más reciente del VAAC es {adv['nr']}.")
    parts = [f"=== ADVISORY {adv['nr']} | {label} ===", re.sub(r"\n\s*\n", "\n", adv["raw"].strip()),
             "Resumen:\n" + "\n".join(adv_mod.layer_lines(adv) + extra)]
    return "\n\n".join(parts)


def main():
    if not NTFY_TOPIC:
        sys.exit("Falta el secret NTFY_TOPIC")
    STATE.parent.mkdir(exist_ok=True)

    # 1) ASHTAM (Aerocivil) y 2) Advisory (VAAC Washington): lecturas independientes
    data = None
    try:
        text = fetch_text()
        data = parse(text)
        if not data["blocks"]:
            print("DIAGNÓSTICO: caracteres leídos:", len(text))
            print("Líneas con 'ASHTAM':", [l for l in text.split("\n") if "ASHTAM" in l.upper()][:8])
            print("ASHTAM: no encontré ningún ASHTAM (¿cambió el formato o bloquearon la IP?)")
            data = None
    except Exception as e:
        print("ASHTAM: ERROR ->", repr(e))
    adv = None
    if ADVISORY_URL:
        try:
            adv = adv_mod.parse_advisory(fetch_text(ADVISORY_URL))
            if not adv:
                print("Advisory: no encontré el texto del advisory en la página")
        except Exception as e:
            print("Advisory: ERROR ->", repr(e))
    if not data and not adv:
        sys.exit("No pude leer ni el ASHTAM ni el Advisory.")

    old = json.loads(STATE.read_text()) if STATE.exists() else {}
    old_ash = old.get("ashtam") or ({"hash": old["hash"]} if "hash" in old else {})
    old_adv = old.get("advisory") or {}
    ash_hash = hashlib.sha256("\n".join(data["blocks"] + data["validities"]).encode()).hexdigest() if data else None
    ash_changed = bool(data) and ash_hash != old_ash.get("hash")
    adv_changed = bool(adv) and adv["hash"] != old_adv.get("hash")
    print("ASHTAM  :", ", ".join(re.search(r"ASHTAM\s+(\d+)", b).group(1) for b in data["blocks"]
                                if re.search(r"ASHTAM\s+(\d+)", b)) if data else "NO LEÍDO",
          "| huella", (ash_hash or "-")[:8], "| guardada", (old_ash.get("hash") or "-")[:8],
          "| cambió:", ash_changed)
    print("ADVISORY:", f"{adv['nr']} DTG {adv['dtg']}" if adv else "NO LEÍDO",
          "| huella", (adv["hash"] if adv else "-")[:8], "| guardada", (old_adv.get("hash") or "-")[:8],
          "| cambió:", adv_changed)
    if not (ash_changed or adv_changed or FORCE):
        print("Sin cambios en ninguno de los dos."); return

    pairs = pair_blocks(data["blocks"] if data else [], adv)
    ctr_txt, ctr_cur, ctr_fc = [], [], []
    for b_, a_ in pairs:
        try:
            l_, c_, f_ = ctr_for(b_, a_)
        except Exception as e:
            print("CTR: ERROR ->", repr(e))
            l_, c_, f_ = ["CTR/ATZ: no se pudo evaluar (ver registro)"], [], []
        ctr_txt += l_; ctr_cur += c_; ctr_fc += f_

    if not old:
        title = "Monitor ASHTAM + Advisory activo"
    elif ash_changed and adv_changed:
        title = "ASHTAM y Advisory VAAC actualizados"
    elif ash_changed:
        title = "El ASHTAM ha sido actualizado"
    elif adv_changed:
        title = f"Nuevo Advisory VAAC {adv['nr']} - {adv['name']}"
    else:
        title = "Prueba: estado actual ASHTAM + Advisory"

    secs = []
    if data:
        secs.append((ash_changed, ashtam_section(data, "ACTUALIZADO" if ash_changed else "vigente")))
    else:
        secs.append((False, "=== ASHTAM ===\nNo se pudo leer en esta ejecución."))
    if adv:
        secs.append((adv_changed, advisory_section(adv, "NUEVO" if adv_changed else "vigente",
                                                   data["blocks"] if data else [])))
    elif ADVISORY_URL:
        secs.append((False, "=== ADVISORY VAAC ===\nNo se pudo leer en esta ejecución."))
    secs.sort(key=lambda x: not x[0])  # lo que cambió, primero
    proc_txt, proc_flag = [], ""
    for b_, a_ in pairs:
        try:
            l_, f_ = proc_for(b_, a_)
        except Exception as e:
            print("Procedimientos: ERROR ->", repr(e))
            l_, f_ = ["no se pudieron evaluar (ver registro)"], ""
        proc_txt += l_
        if f_ == "now" or (f_ == "fc" and not proc_flag):
            proc_flag = f_
    if ctr_cur:
        title += " | PLUMA EN " + ", ".join(dict.fromkeys(ctr_cur))
    elif ctr_fc:
        title += " | pronóstico entra a " + ", ".join(dict.fromkeys(ctr_fc))
    body = "\n\n".join(t for _, t in secs)
    rt = []
    for b_, a_ in pairs:
        try:
            r_ = route_lines(b_, a_)
        except Exception as e:
            print("Aerovías: ERROR ->", repr(e))
            r_ = ["no se pudieron evaluar (ver registro)"]
        if r_:
            rt.append((f"{field(b_, 'C')}:\n" if b_ else "") + "\n".join(r_))
    if rt:
        body += ("\n\n=== AEROVÍAS / VOR AFECTADOS (ASHTAM + Advisory) ===\n" + "\n".join(rt)
                 + "\nRutas según AIP Colombia AIRAC 67/24 (nov 2024); verifique con la carta vigente.")
    if ctr_txt:
        body += "\n\n=== CTR / ATZ (AIP) ===\n" + "\n".join(ctr_txt)
    if proc_txt:
        body += ("\n\n=== PROCEDIMIENTOS AEROLÍNEA (AIP) ===\n" + "\n".join(proc_txt)
                 + "\nVerifique con la carta vigente.")
    if proc_flag == "now":
        title += " | APP/SID AFECTADO"
    elif proc_flag == "fc":
        title += " | APP/SID en pronóstico"
    body += "\n\n" + FOOT_TXT

    if pairs and pairs[0][0]:
        link = skyvector_link(pairs[0][0])
    elif adv and adv.get("psn"):
        link = f"https://skyvector.com/?ll={adv['psn'][0]:.4f},{adv['psn'][1]:.4f}&chart=301&zoom=6"
    else:
        link = URL
    repo = os.getenv("GITHUB_REPOSITORY", "")
    repo_url = f"{os.getenv('GITHUB_SERVER_URL', 'https://github.com')}/{repo}" if repo else None
    maps = []
    for i, (b, a) in enumerate(pairs):
        path = Path(f"state/ashtam_{i}.png")
        try:
            drawn = make_map(b, path, a)
        except Exception as e:
            print("Mapa: ERROR ->", repr(e), "| reintento sin fondo de costas/fronteras")
            global NO_BASEMAP
            NO_BASEMAP = True
            try:
                drawn = make_map(b, path, a)
            except Exception as e2:
                print("Mapa: ERROR ->", repr(e2))
                drawn = False
        if drawn:
            cap = " | ".join(x for x in [
                (field(b, "A") + " - " + field(b, "E")) if b else "",
                f"Advisory {a['nr']}" if a else ""] if x)
            maps.append((path, cap))
    ntfy_ok = False
    try:
        ntfy_text(title, body, link, repo_url)
        ntfy_ok = True  # el texto salió; un fallo del mapa no anula el aviso
        for path, cap in maps:
            ntfy_image(path, cap)
    except Exception as e:
        print("ntfy: ERROR ->", repr(e))
    mail = body + "\n\nSkyVector: " + link + "\nASHTAM: " + URL + "\nAdvisory: " + ADVISORY_URL
    if repo_url:
        mail += f"\nRepositorio: {repo_url}"
    mail_ok = send_email(title, mail, [m[0] for m in maps])  # None = correo sin configurar
    if not ntfy_ok and mail_ok is not True:
        sys.exit("No salió ningún aviso: no guardo el estado, se reintenta en la próxima ejecución.")
    STATE.write_text(json.dumps({
        "ashtam": {"hash": ash_hash or old_ash.get("hash"),
                   "validity": data["validity"] if data else old_ash.get("validity", ""),
                   "modified": data["modified"] if data else old_ash.get("modified", "")},
        "advisory": {"hash": adv["hash"] if adv else old_adv.get("hash"),
                     "nr": adv["nr"] if adv else old_adv.get("nr", "")}}))
    print("Notificación enviada.")


if __name__ == "__main__":
    main()
