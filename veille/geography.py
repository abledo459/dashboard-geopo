"""L'IA fournit un toponyme présent dans l'article. Les coordonnées sont locales."""

import gzip
import json
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from babel import Locale
from geonamescache import GeonamesCache
from shapely.geometry import Point, Polygon, mapping
from shapely.ops import unary_union

GC = GeonamesCache()
COUNTRIES = GC.get_countries()
FR = Locale.parse("fr").territories
OVERSEAS = set("GP MQ GF RE YT NC PF MF BL PM WF TF".split())
MIDEAST = set("AE BH CY IL IQ IR JO KW LB OM PS QA SA SY TR YE".split())
MAP_SOURCE = "https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-admin-1-states-provinces/"
CREDIT = (
    "GeoNames (CC BY, https://www.geonames.org/) • Natural Earth 5.1.1, limites administratives simplifiées"
)


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "").casefold().replace("œ", "oe"))
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in s if not unicodedata.combining(c))))


def contains(text, term):
    return bool(norm(term)) and f" {norm(term)} " in f" {norm(text)} "


def region(cc):
    if cc in MIDEAST:
        return "Moyen-Orient"
    if cc in ("US", "CA", "GL", "BM", "PM"):
        return "Amérique du Nord"
    if cc == "RU":
        return "Europe"
    return {
        "EU": "Europe",
        "NA": "Amérique latine",
        "SA": "Amérique latine",
        "AS": "Asie-Pacifique",
        "AF": "Afrique",
        "OC": "Océanie",
    }.get(COUNTRIES[cc]["continentcode"])


@lru_cache(maxsize=1)
def _areas():
    with gzip.open(Path(__file__).with_name("data") / "admin1.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=64)
def divisions(cc):
    result = []
    for names, parts in _areas().get(cc, []):
        for rings in parts:
            p = Polygon(rings[0], rings[1:])
            if not p.is_empty and p.is_valid and p.area > 0:
                result.append((names, p))
    return result


@lru_cache(maxsize=1)
def cities():
    by_cc = {}
    for city in GC.get_cities().values():
        by_cc.setdefault(city["countrycode"], []).append(city)
    return by_cc


@lru_cache(maxsize=32)
def city_index(cc):
    # Construire une fois par pays, y compris les variantes locales et traduites.
    idx = {}
    for c in cities().get(cc, []):
        main = norm(c["name"])
        names = {norm(alt) for alt in c["alternatenames"] if len(alt) < 60}
        names.add(main)
        for key in names:
            idx.setdefault(key, []).append((key == main, c["population"], c["latitude"], c["longitude"]))
    return idx


def city_coords(cc, key):
    matches = city_index(cc).get(key, [])
    if not matches:
        return None
    matches.sort(reverse=True)
    if len(matches) > 1 and matches[0][0] == matches[1][0] and matches[0][1] < 3 * matches[1][1]:
        return None
    return matches[0][2:]


def resolve(place, text, zone=False):
    cc = place.country_code
    name = place.location.strip()
    if cc not in COUNTRIES or len(norm(name)) < 2 or not contains(text, name):
        return None
    key = norm(name)
    country_name = key in {norm(COUNTRIES[cc]["name"]), norm(FR.get(cc))}
    if country_name and not zone:
        # Un pays cité seul reçoit un repère intérieur sur sa principale masse terrestre.
        # Évite de choisir la capitale ou la plus vaste province comme lieu de l'événement.
        land = unary_union([poly for _, poly in divisions(cc)])
        if land.is_empty:
            return None
        main = max(getattr(land, "geoms", [land]), key=lambda g: g.area)
        pt = main.representative_point()
        return dict(location=name, country_code=cc, lat=pt.y, lon=pt.x, geo_precision="pays")
    xy = city_coords(cc, key)
    area = None
    precision = "ville"
    if xy and zone:
        pt = Point(xy[1], xy[0])
        area = next(((n, g) for n, g in divisions(cc) if g.covers(pt)), None)
        if not area:
            return None
    if not xy:
        candidates = [(n, g) for n, g in divisions(cc) if key in {norm(alias) for alias in n}]
        if candidates:
            precision = "région"
        if not candidates:
            return None
        area = max(candidates, key=lambda x: x[1].area)
        pt = area[1].representative_point()
        xy = pt.y, pt.x
    data = dict(location=name, country_code=cc, lat=xy[0], lon=xy[1], geo_precision=precision)
    if zone:
        names, polygon = area
        data.update(
            zone_polygon=mapping(polygon),
            zone_label=f"{names[0]} · zone administrative".upper(),
            geometry_source=MAP_SOURCE,
            geometry_kind="admin1",
            geometry_version="5.1.1",
            country=FR.get(cc, COUNTRIES[cc]["name"]),
            iso_n3=str(COUNTRIES[cc]["isonumeric"]).zfill(3),
        )
    return data


def valid_point(e):
    def ok(x, max_abs):
        return type(x) in (float, int) and math.isfinite(x) and abs(x) <= max_abs

    return ok(e.get("lat"), 90) and ok(e.get("lon"), 180)


def valid_polygon(zone):
    try:
        g = zone["zone_polygon"]
        if g["type"] != "Polygon" or not valid_point(zone):
            return False
        for ring in g["coordinates"]:
            if len(ring) < 4 or ring[0] != ring[-1]:
                return False
            if any(not valid_point(dict(lat=y, lon=x)) for x, y in ring):
                return False
        p = Polygon(g["coordinates"][0], g["coordinates"][1:])
        return bool(p.is_valid and p.area > 0 and p.covers(Point(zone["lon"], zone["lat"])))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False


def distance_km(a, b):
    if not valid_point(a) or not valid_point(b):
        return float("inf")
    lat1, lat2 = map(math.radians, (a["lat"], b["lat"]))
    dl = math.radians(a["lon"] - b["lon"])
    h = math.sin((lat1 - lat2) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dl / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1, h)))


COUNTRY_TERMS = {
    "US": (
        "USA",
        "United States",
        "U.S.",
        "U.S.A.",
        "États-Unis",
        "American",
        "américain",
        "américaine",
        "US government",
        "US president",
        "Maison-Blanche",
        "White House",
    ),
    "CA": ("Canadian", "Canadien", "Canadienne", "Canada"),
    "MX": ("Mexican", "Mexicain", "Mexicaine", "México"),
    "BR": ("Brazilian", "Brésilien", "Brésilienne", "Brasil"),
    "AR": ("Argentinian", "Argentine", "Argentin", "Argentina"),
    "VE": ("Venezuelan", "Vénézuélien", "Vénézuélienne"),
    "CO": ("Colombian", "Colombien", "Colombienne"),
    "CL": ("Chilean", "Chilien", "Chilienne"),
    "PE": ("Peruvian", "Péruvien", "Péruvienne"),
    "CU": ("Cuban", "Cubain", "Cubaine"),
    "HT": ("Haitian", "Haïtien", "Haïtienne"),
    "BO": ("Bolivian", "Bolivien", "Bolivienne"),
    "EC": ("Ecuadorian", "Équatorien", "Équatorienne"),
    "GT": ("Guatemalan", "Guatémaltèque"),
    "GB": ("Royaume-Uni", "Britain", "United Kingdom", "UK", "British"),
    "FR": ("français", "française", "françaises", "French", "Élysée", "Matignon", "Assemblée nationale"),
    "UA": ("Ukraine", "Ukrainian", "ukrainienne", "ukrainien"),
    "RU": ("Russia", "Russie", "Russian", "russe"),
    "CD": ("RDC", "DR Congo", "DRC", "RD Congo", "Congo-Kinshasa"),
    "PS": ("Palestine", "Palestinian territories", "Gaza", "Cisjordanie"),
    "MM": ("Myanmar", "Birmanie", "Burma"),
    "CN": ("China", "Chine", "Chinese", "chinois"),
    "IR": ("Iran", "iranien", "iranienne", "Iranian"),
    "IL": ("Israël", "Israeli", "israélien", "israélienne"),
}
CITY_TERMS = {
    ("UA", "Kyiv"): ("Kiev", "Kyiv"),
    ("CN", "Beijing"): ("Pékin", "Beijing"),
    ("GB", "London"): ("Londres", "London"),
    ("US", "Washington"): ("Washington DC", "Washington D.C.", "Washington"),
    ("UA", "Odesa"): ("Odessa", "Odesa"),
    ("CH", "Genève"): ("Geneva", "Genève"),
    ("BE", "Bruxelles"): ("Brussels", "Bruxelles"),
    ("RU", "Moscow"): ("Moscow", "Moscou"),
}


def country_cited(cc, text):
    if cc == "US" and re.search(r"(?<![A-Za-z])US(?![A-Za-z])", text):
        return True
    names = [COUNTRIES[cc]["name"], FR.get(cc, ""), *COUNTRY_TERMS.get(cc, ())]
    return any(contains(text, n) for n in names if n)


def locate(place, text, zone=False, allow_country=True):
    """Résolution précise puis indication nationale si la pièce justifie ce niveau."""
    cc = place.country_code
    if cc not in COUNTRIES:
        return None
    options = [place.location]
    first = place.location.split(",")[0].split(" (")[0].strip()
    if first != place.location:
        options.append(first)
    for (code, _), aliases in CITY_TERMS.items():
        if cc == code and norm(first) in {norm(n) for n in aliases}:
            options.extend(aliases)
    for name in dict.fromkeys(options):
        match = resolve(place.model_copy(update={"location": name}), text, zone)
        if match:
            return match
    if not allow_country or not country_cited(cc, text):
        return None
    name = FR.get(cc, COUNTRIES[cc]["name"])
    country = resolve(place.model_copy(update={"location": name}), name)
    if country and zone:
        country.update(
            country=name,
            iso_n3=str(COUNTRIES[cc]["isonumeric"]).zfill(3),
            geometry_kind="country_point",
            zone_polygon=None,
            zone_label="PAYS · LIEU PRÉCIS NON CONFIRMÉ",
            geometry_source=MAP_SOURCE,
        )
    return country


def valid_zone(z):
    if z.get("geometry_kind") == "country_point":
        return (
            z.get("zone_polygon") is None
            and z.get("geo_precision") == "pays"
            and valid_point(z)
            and z.get("country_code") in COUNTRIES
        )
    return valid_polygon(z)
