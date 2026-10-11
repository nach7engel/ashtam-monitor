"""Aeropuertos de Colombia (coordenadas aproximadas) y cálculo de cercanía."""
from math import radians, degrees, sin, cos, asin, sqrt, atan2

# (ICAO, IATA, nombre, lat, lon)
AIRPORTS = [
    ("SKPP", "PPN", "Popayán", 2.4544, -76.6093),
    ("SKCL", "CLO", "Cali", 3.5432, -76.3816),
    ("SKUL", "ULQ", "Tuluá", 4.0883, -76.2339),
    ("SKBU", "BUN", "Buenaventura", 3.8196, -76.9898),
    ("SKGP", "GPI", "Guapi", 2.5703, -77.8987),
    ("SKTM", "TCO", "Tumaco", 1.8144, -78.7492),
    ("SKPS", "PSO", "Pasto", 1.3963, -77.2915),
    ("SKIP", "IPI", "Ipiales", 0.8619, -77.6718),
    ("SKNV", "NVA", "Neiva", 2.9501, -75.2943),
    ("SKFL", "FLA", "Florencia", 1.5892, -75.5644),
    ("SKMZ", "MZL", "Manizales", 5.0296, -75.4647),
    ("SKPE", "PEI", "Pereira", 4.8127, -75.7395),
    ("SKAR", "AXM", "Armenia", 4.4528, -75.7664),
    ("SKIB", "IBE", "Ibagué", 4.4216, -75.1333),
    ("SKGI", "GIR", "Girardot", 4.2762, -74.7967),
    ("SKMD", "MDE", "Rionegro (JMC)", 6.1645, -75.4231),
    ("SKUI", "UIB", "Quibdó", 5.7908, -76.6412),
    ("SKBO", "BOG", "Bogotá", 4.7016, -74.1469),
    ("SKVV", "VVC", "Villavicencio", 4.1679, -73.6138),
    ("SKYP", "EYP", "Yopal", 5.3191, -72.3840),
    ("SKBG", "BGA", "Bucaramanga", 7.1265, -73.1848),
    ("SKCC", "CUC", "Cúcuta", 7.9276, -72.5115),
    ("SKMR", "MTR", "Montería", 8.8238, -75.8258),
    ("SKCG", "CTG", "Cartagena", 10.4424, -75.5130),
    ("SKBQ", "BAQ", "Barranquilla", 10.8896, -74.7808),
    ("SKSM", "SMR", "Santa Marta", 11.1196, -74.2306),
    ("SKVP", "VUP", "Valledupar", 10.4350, -73.2495),
    ("SKSJ", "SJE", "San José del Guaviare", 2.5797, -72.6394),
]

_P = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]


def _dist_brg(lat1, lon1, lat2, lon2):
    p1, p2 = radians(lat1), radians(lat2)
    dl = radians(lon2 - lon1)
    a = sin((p2 - p1) / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    nm = 2 * 3440.065 * asin(sqrt(a))
    y = sin(dl) * cos(p2)
    x = cos(p1) * sin(p2) - sin(p1) * cos(p2) * cos(dl)
    return nm, (degrees(atan2(y, x)) + 360) % 360


def compass(brg):
    return _P[int((brg + 22.5) // 45) % 8]


def nearby(ref, max_nm=80, min_n=2, max_n=5):
    """Aeropuertos cerca de ref=(lat, lon): los que estén a <=max_nm; si hay
    menos de min_n, completa con los más cercanos."""
    if not ref:
        return []
    rows = []
    for icao, iata, name, lat, lon in AIRPORTS:
        nm, brg = _dist_brg(ref[0], ref[1], lat, lon)
        rows.append({"icao": icao, "iata": iata, "name": name,
                     "lat": lat, "lon": lon, "nm": nm, "brg": brg})
    rows.sort(key=lambda r: r["nm"])
    sel = [r for r in rows if r["nm"] <= max_nm][:max_n]
    return sel if len(sel) >= min_n else rows[:min_n]
