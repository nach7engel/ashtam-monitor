#!/usr/bin/env python3
"""Monitor del ASHTAM de Aerocivil -> notificación ntfy (texto + mapa)."""
import hashlib, json, os, re, smtplib, sys
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from airports import nearby, compass
from navroutes import affected, summary_lines

URL = os.getenv("ASHTAM_URL",
    "https://www.aerocivil.gov.co/proveedor_servicios/publicaciones/4410/ashtam/")
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
FORCE = os.getenv("FORCE", "").lower() in ("1", "true", "yes")
STATE = Path("state/last.json")
MAP = Path("state/ashtam.png")
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
           "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept-Language": "es-CO,es;q=0.9,en;q=0.8"}


def fetch_text():
    r = requests.get(URL, headers=HEADERS, timeout=60)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    return soup.get_text("\n", strip=True)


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


def route_lines(block):
    aff = affected(field(block, "H"), coords(field(block, "F")))
    return summary_lines(aff)


def make_map(block, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    area_txt = field(block, "F")
    poly = coords(area_txt)
    volcano = coords(field(block, "D"))
    apts = nearby(ref_point(block), max_nm=50, min_n=1, max_n=4)
    aff = affected(field(block, "H"), poly)
    allpts = poly + volcano + [(a["lat"], a["lon"]) for a in apts] + aff["pts"]
    if not allpts:
        return False
    lats = [p[0] for p in allpts]; lons = [p[1] for p in allpts]
    span = max(max(lats) - min(lats), max(lons) - min(lons), 0.3)
    half = span / 2 + max(0.15, span * 0.15)
    clat = (max(lats) + min(lats)) / 2; clon = (max(lons) + min(lons)) / 2
    ext = [clon - half, clon + half, clat - half, clat + half]
    color = {"RED": "red", "ORANGE": "darkorange", "YELLOW": "gold",
             "GREEN": "green"}.get(field(block, "E").upper(), "red")
    try:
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
    except Exception:
        fig, ax = plt.subplots(figsize=(8, 8))
        ax.set_xlim(ext[0], ext[1]); ax.set_ylim(ext[2], ext[3])
        ax.set_aspect("equal"); ax.grid(alpha=.3)
        kw = {}
    if len(poly) >= 3:
        ax.fill([p[1] for p in poly], [p[0] for p in poly],
                color=color, alpha=0.35, **kw)
        ax.plot([p[1] for p in poly] + [poly[0][1]],
                [p[0] for p in poly] + [poly[0][0]], color=color, lw=2, **kw)
    elif poly:
        ax.plot([p[1] for p in poly], [p[0] for p in poly], color=color, lw=2, **kw)
    if volcano:
        ax.plot(volcano[0][1], volcano[0][0], "^", color="black", ms=11, **kw)
        ax.text(volcano[0][1], volcano[0][0], "  " + field(block, "C"),
                fontsize=9, weight="bold", **kw)
    for pc in aff["pieces"]:
        ax.plot([pc["p0"][1], pc["p1"][1]], [pc["p0"][0], pc["p1"][0]],
                color="#C00000", lw=4, solid_capstyle="round", zorder=5, **kw)
        ax.text((pc["p0"][1] + pc["p1"][1]) / 2, (pc["p0"][0] + pc["p1"][0]) / 2,
                " " + pc["route"], fontsize=9, weight="bold", color="#C00000",
                zorder=6, **kw)
    for v in aff["vors"]:
        ax.plot(v["lon"], v["lat"], "D", color="#C00000", ms=8,
                markeredgecolor="white", zorder=6, **kw)
        ax.text(v["lon"], v["lat"], "  VOR " + v["ident"], fontsize=9,
                weight="bold", color="#C00000", zorder=6, **kw)
    for a in apts:
        ax.plot(a["lon"], a["lat"], "o", color="#185FA5", ms=7,
                markeredgecolor="white", **kw)
        ax.text(a["lon"], a["lat"], f"  {a['icao']} {a['name']}",
                fontsize=8, color="#0C447C", va="top", **kw)
    head = block.splitlines()[0].lstrip("(")
    ax.set_title(f"{head} | {field(block, 'A')} | {field(block, 'E')}", fontsize=11)
    fig.savefig(path, dpi=130, bbox_inches="tight")
    return True


def skyvector_link(block):
    pts = coords(field(block, "F")) or coords(field(block, "D"))
    if not pts:
        return URL
    lat = sum(p[0] for p in pts) / len(pts); lon = sum(p[1] for p in pts) / len(pts)
    return f"https://skyvector.com/?ll={lat:.4f},{lon:.4f}&chart=301&zoom=6"


def ntfy_text(title, message, click):
    r = requests.post(NTFY_SERVER, timeout=30, json={
        "topic": NTFY_TOPIC, "title": title, "message": message[:3900],
        "priority": 4, "tags": ["volcano", "warning"], "click": click,
        "actions": [{"action": "view", "label": "Ver ASHTAM", "url": URL},
                    {"action": "view", "label": "SkyVector", "url": click}]})
    r.raise_for_status()


def ntfy_image(path, caption):
    with open(path, "rb") as f:
        r = requests.put(f"{NTFY_SERVER}/{NTFY_TOPIC}", data=f, timeout=60,
                         headers={"Filename": "ashtam.png",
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
        return True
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


def main():
    if not NTFY_TOPIC:
        sys.exit("Falta el secret NTFY_TOPIC")
    STATE.parent.mkdir(exist_ok=True)
    text = fetch_text()
    data = parse(text)
    if not data["blocks"]:
        print("DIAGNÓSTICO: caracteres leídos:", len(text))
        print("Líneas con 'ASHTAM':", [l for l in text.split("\n") if "ASHTAM" in l.upper()][:8])
        sys.exit("No encontré ningún ASHTAM en la página (¿cambió el formato o bloquearon la IP?)")
    digest = hashlib.sha256("\n".join(data["blocks"] + data["validities"]).encode()).hexdigest()
    old = json.loads(STATE.read_text()) if STATE.exists() else {}
    if digest == old.get("hash") and not FORCE:
        print("Sin cambios."); return

    primero = not old
    title = "ASHTAM monitor activo" if primero else "El ASHTAM ha sido actualizado"
    body = "\n\n".join((f"Vigente hasta: {v}\n" if v else "") + b
                        for b, v in zip(data["blocks"], data["validities"]))
    for b in data["blocks"]:
        al = airport_lines(b)
        if al:
            body += "\n\nAeropuertos cercanos (" + field(b, "C") + "):\n" + "\n".join(al)
    for b in data["blocks"]:
        rl = route_lines(b)
        if rl:
            body += "\n\nAerovías/VOR comprometidos (" + field(b, "C") + "):\n" + "\n".join(rl)
    body += "\n\nRutas según AIP Colombia AIRAC 67/24 (nov 2024); verifique con la carta vigente."
    link = skyvector_link(data["blocks"][0])
    maps = []
    for i, b in enumerate(data["blocks"]):
        path = Path(f"state/ashtam_{i}.png")
        if make_map(b, path):
            maps.append((path, field(b, "A") + " - " + field(b, "E")))
    ok = []
    try:
        ntfy_text(title, body, link)
        for path, cap in maps:
            ntfy_image(path, cap)
        ok.append(True)
    except Exception as e:
        print("ntfy: ERROR ->", repr(e))
        ok.append(False)
    ok.append(send_email(title, body + "\n\nSkyVector: " + link + "\nPágina: " + URL,
                         [m[0] for m in maps]))
    if not any(ok):
        sys.exit("No se pudo enviar por ningún canal.")
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps({"hash": digest, **{k: data[k] for k in ("validity", "modified")}}))
    print("Notificación enviada.")


if __name__ == "__main__":
    main()
