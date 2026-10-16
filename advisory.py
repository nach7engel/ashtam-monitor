"""Advisory (VAA) del VAAC Washington: lectura y análisis del texto OACI."""
import hashlib, re

POINT = re.compile(r"([NS])\s?(\d{2})(\d{2})\s*([EW])\s?(\d{3})(\d{2})")
TAGS = (r"((?:OBS|EST) VA DTG|(?:OBS|EST) VA CLD|FCST VA CLD \+\d+ ?HR|SOURCE ELEV|"
        r"SUMMIT ELEV|ADVISORY NR|INFO SOURCE|AVIATION COLOU?R CODE|ERUPTION DETAILS|"
        r"NXT ADVISORY|VOLCANO|VAAC|AREA|PSN|RMK|DTG):")
LEVELS = re.compile(r"\b(SFC|FL\d{3})\s*/\s*(FL\d{3})")


def points(txt):
    out = []
    for m in POINT.finditer(txt):
        la = int(m[2]) + int(m[3]) / 60
        lo = int(m[5]) + int(m[6]) / 60
        out.append((-la if m[1] == "S" else la, -lo if m[4] == "W" else lo))
    return out


def extract(text):
    """Texto del advisory más reciente dentro de la página (o None)."""
    m = re.search(r"VA ADVISORY[^\n]*\s+DTG:.*?NXT ADVISORY:[^\n]*", text, re.S)
    return m.group(0) if m else None


def _layer(key, time, val):
    lv = LEVELS.search(val)
    poly = points(val)
    mov = re.search(r"MOV\s+([NSEW]{1,3})\s+(\d+)\s?KT", val)
    return {"key": key, "time": time, "levels": f"{lv[1]}/{lv[2]}" if lv else "",
            "poly": poly, "mov": f"{mov[1]} {mov[2]} KT" if mov else "",
            "none": "" if poly else re.sub(r"^\d{2}/\d{4}Z\s*", "", val).strip()}


def parse_advisory(text):
    raw = extract(text)
    if not raw:
        return None
    flat = " ".join(raw.split())
    ms = list(re.finditer(TAGS, flat))
    f = {}
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(flat)
        f[m.group(1).replace("  ", " ")] = flat[m.end():end].strip()
    layers = []
    for tag in ("OBS", "EST"):
        if f"{tag} VA CLD" in f:
            layers.append(_layer(tag, f.get(f"{tag} VA DTG", ""), f[f"{tag} VA CLD"]))
    for k, v in f.items():
        h = re.match(r"FCST VA CLD \+(\d+) ?HR", k)
        if h:
            t = re.match(r"(\d{2}/\d{4}Z)", v)
            layers.append(_layer(f"+{h[1]}", t[1] if t else "", v))
    vol = f.get("VOLCANO", "")
    psn = points(f.get("PSN", ""))
    return {"raw": raw, "dtg": f.get("DTG", ""), "volcano": vol,
            "name": re.sub(r"\s*\d{4,}\s*$", "", vol).strip(),
            "psn": psn[0] if psn else None, "nr": f.get("ADVISORY NR", ""),
            "color": f.get("AVIATION COLOR CODE", f.get("AVIATION COLOUR CODE", "")),
            "details": f.get("ERUPTION DETAILS", ""), "source": f.get("INFO SOURCE", ""),
            "rmk": f.get("RMK", ""), "nxt": f.get("NXT ADVISORY", ""),
            "layers": layers, "hash": hashlib.sha256(flat.encode()).hexdigest()}


ES = {"OBS": "Observada", "EST": "Estimada", "+6": "Pronóstico +6 h",
      "+12": "Pronóstico +12 h", "+18": "Pronóstico +18 h"}


def layer_lines(a):
    out = []
    for L in a["layers"]:
        t = f" {L['time']}" if L["time"] else ""
        if L["poly"]:
            mov = f", mov. {L['mov']}" if L["mov"] else ""
            out.append(f"{ES.get(L['key'], L['key'])}{t}: {L['levels']} ({len(L['poly'])} pts{mov})")
        else:
            txt = L["none"]
            if "NO VA EXP" in txt:
                txt = "sin ceniza esperada"
            elif "NOT IDENTIFIABLE" in txt:
                txt = "ceniza no identificable en satélite"
            out.append(f"{ES.get(L['key'], L['key'])}{t}: {txt}")
    return out


def summary_lines(a):
    out = [f"Advisory VAAC Washington {a['nr']} - {a['name']}",
           f"Emitido: DTG {a['dtg']}" + (f" | {a['details']}" if a["details"] else "")]
    out += layer_lines(a)
    if a["rmk"]:
        out.append("RMK: " + a["rmk"])
    if a["nxt"]:
        out.append("Próximo: " + a["nxt"])
    return out
