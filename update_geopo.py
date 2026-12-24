import email.utils
import json
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import feedparser
from google import genai
from google.genai import types

DATA_PATH = os.environ.get("DATA_PATH", "data.json")
MODEL_NAME = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
CONFLICT_MODEL_NAME = os.environ.get("CONFLICT_GEMINI_MODEL", "gemini-4-hydrogen")

# Intervalle minimal entre 2 appels vers gemini-4-hydrogen (palier gratuit ~5 req/min)
MIN_HYDROGEN_INTERVAL_S = 13.0
_last_hydrogen_call_ts = 0.0

# Durée avant suppression d'un conflit qui n'est plus signalé comme actif (jours)
CONFLICT_RETENTION_DAYS = 7

REGION_QUOTAS = {
    "Europe": 4,
    "Afrique": 4,
    "Amérique latine": 3,
    "Amérique du Nord": 3,
    "Moyen-Orient": 3,
    "Asie-Pacifique": 4,
    "Océanie": 1,  # 0 ou 1 uniquement si score >= 3
}

FRANCE_IMPORTANT_QUOTA = 8
FRANCE_FAITS_DIVERS_QUOTA = 4

WORLD_FEEDS = {
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "France 24": "https://www.france24.com/fr/monde/rss",
    "Le Monde International": "https://www.lemonde.fr/international/rss_full.xml",
    "The Guardian World": "https://www.theguardian.com/world/rss",
    "NY Times": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
    "Al Jazeera": "https://www.aljazeera.com/xml/rss/all.xml",
}

FRANCE_FEEDS = {
    "Le Monde Politique": "https://www.lemonde.fr/politique/rss_full.xml",
    "France 24 France": "https://www.france24.com/fr/france/rss",
    "Le Parisien": "https://feeds.leparisien.fr/leparisien/rss",
    "Midi Libre": "https://www.midilibre.fr/rss.xml",
    "L'Indépendant": "https://www.lindependant.fr/rss.xml",
    "L'Humanité": "https://www.humanite.fr/feed",
    "Le Figaro": "https://www.lefigaro.fr/rss/figaro_actualites.xml",
    "Sud Ouest": "https://www.sudouest.fr/rss.xml",
}

# Sources locales réservées EXCLUSIVEMENT aux faits divers (apostrophe normalisée)
FAITS_DIVERS_ONLY_SOURCES = {"midi libre", "l'indépendant", "l'independant"}

# Mots-clés de sécurité nationale imposant toujours 'importante' (priorité absolue)
SECURITY_PRIORITY_KEYWORDS = (
    "dgsi", "attentat", "attentats", "terrorisme", "terroriste", "terroristes",
    "état d'urgence", "etat d'urgence", "sécurité nationale", "securite nationale",
)

# Autres mots-clés imposant 'importante' (pour les sources nationales)
IMPORTANT_FRANCE_KEYWORDS = (
    "élysée", "elysée", "elysee", "matignon",
    "assemblée nationale", "assemblee nationale", "sénat", "senat",
    "défense", "defense", "ministre", "ministres", "président", "president",
    "gouvernement", "loi", "lois", "réforme", "reforme", "décret", "decret",
)

# Villes étrangères proches des frontières françaises (rattrape Genève, Bruxelles, etc.)
FOREIGN_BORDER_CITIES = (
    "bruxelles", "brussels", "liège", "liege", "charleroi", "tournai", "gand",
    "anvers", "luxembourg", "esch-sur-alzette", "sarrebruck", "francfort",
    "frankfurt", "stuttgart", "fribourg-en-brisgau", "karlsruhe", "bâle", "bale",
    "basel", "genève", "geneve", "geneva", "lausanne", "zurich", "berne",
    "monaco", "monte-carlo", "andorre", "andorra", "turin", "milan", "gênes",
    "genes", "vintimille", "barcelone", "barcelona", "gérone", "gerone",
    "saint-sébastien", "san sebastian", "bilbao", "pampelune", "londres", "london",
)

# Polygones simplifiés fidèles de la France métropolitaine + Corse (lat, lon)
FRANCE_METRO_POLY = [
    (51.09, 2.54), (50.79, 3.12), (50.48, 3.60), (50.28, 4.18), (50.15, 4.82),
    (49.55, 5.45), (49.46, 6.36), (49.13, 6.95), (48.98, 8.24), (48.55, 7.80),
    (47.58, 7.56), (47.24, 6.95), (46.45, 6.10), (46.23, 6.01), (46.12, 6.15),
    (46.40, 6.80), (45.88, 6.95), (45.25, 7.05), (44.85, 6.72), (44.20, 6.95),
    (43.78, 7.52), (43.50, 7.00), (43.10, 5.95), (43.25, 5.30), (43.45, 4.15),
    (42.43, 3.18), (42.34, 2.40), (42.50, 1.75), (42.70, 1.00), (42.80, -0.40),
    (43.05, -1.35), (43.38, -1.79), (44.65, -1.30), (45.60, -1.25), (47.20, -2.50),
    (47.80, -4.40), (48.55, -4.85), (48.75, -1.95), (49.72, -1.95), (49.55, 0.05),
    (50.10, 1.45), (50.96, 1.75),
]
FRANCE_CORSICA_POLY = [
    (43.02, 9.35), (42.72, 9.57), (41.36, 9.25),
    (41.55, 8.78), (42.20, 8.53), (42.78, 8.95),
]

# Mots-clés attestant d'un lien direct avec la France pour un fait situé à l'étranger
FRANCE_ABROAD_LINK_KEYWORDS = (
    "france", "français", "française", "françaises", "francais", "francaise",
    "francaises", "hexagone", "paris", "élysée", "elysee", "matignon",
    "quai d'orsay", "macron", "ambassade de france", "ambassadeur de france",
    "consulat de france", "ressortissant", "ressortissants",
    "armée française", "armee francaise", "diplomatie française", "diplomatie francaise",
    "ministère des armées", "ministere des armees",
    "ministère des affaires étrangères", "ministere des affaires etrangeres",
    "dgsi", "dgse", "gouvernement français", "gouvernement francais",
    "sénat", "senat", "assemblée nationale", "assemblee nationale",
    "guadeloupe", "martinique", "guyane", "la réunion", "la reunion",
    "île de la réunion", "ile de la reunion", "mayotte",
    "nouvelle-calédonie", "nouvelle caledonie", "nouméa", "noumea",
    "polynésie", "polynesie", "tahiti", "papeete", "saint-martin",
    "saint-barthélemy", "saint-barthelemy", "saint-pierre-et-miquelon",
    "wallis-et-futuna", "outre-mer", "outremer",
)

# Codes ISO numériques canoniques pour dédupliquer les variantes de noms de pays
COUNTRY_TO_ISO: dict[str, str] = {
    "ukraine": "804",
    "soudan": "729", "sudan": "729",
    "soudan du sud": "728", "south sudan": "728",
    "rd congo": "180", "rdc": "180", "république démocratique du congo": "180",
    "republique democratique du congo": "180", "dr congo": "180", "drc": "180",
    "congo-kinshasa": "180",
    "birmanie": "104", "myanmar": "104", "burma": "104",
    "mali": "466",
    "libye": "434", "libya": "434",
    "yémen": "887", "yemen": "887",
    "syrie": "760", "syria": "760",
    "palestine": "275", "gaza": "275", "territoires palestiniens": "275",
    "israël": "376", "israel": "376",
    "liban": "422", "lebanon": "422",
    "somalie": "706", "somalia": "706",
    "éthiopie": "231", "ethiopie": "231", "ethiopia": "231",
    "haïti": "332", "haiti": "332",
    "iran": "364",
    "niger": "562",
    "burkina faso": "854", "burkina": "854",
    "nigeria": "566", "nigéria": "566",
    "tchad": "148", "chad": "148",
    "afghanistan": "004",
    "irak": "368", "iraq": "368",
    "russie": "643", "russia": "643",
    "colombie": "170", "colombia": "170",
    "mozambique": "508",
    "centrafrique": "140", "république centrafricaine": "140",
}

# Alias bilingues FR/EN pour retrouver les dépêches RSS liées à chaque conflit
CONFLICT_ALIASES: dict[str, tuple[str, ...]] = {
    "804": ("ukraine", "ukrainien", "ukrainian", "kyiv", "kiev", "donbas", "donbass", "kharkiv", "crimea", "crimée", "zaporizhzhia", "pokrovsk", "odessa", "russia", "russie"),
    "729": ("soudan", "sudan", "sudanese", "khartoum", "darfour", "darfur", "rsf", "saf", "el-fasher", "el fasher", "fasher", "kordofan"),
    "728": ("soudan du sud", "south sudan", "juba"),
    "180": ("rd congo", "rdc", "congo", "drc", "kivu", "goma", "ituri", "m23", "fardc", "bukavu", "kinshasa"),
    "104": ("birmanie", "myanmar", "burma", "burmese", "junta", "junte", "arakan", "rakhine", "naypyidaw", "yangon", "rangoun", "rohingya"),
    "466": ("mali", "malian", "malien", "bamako", "azawad", "kidal", "jnim", "sahel"),
    "434": ("libye", "libya", "libyan", "tripoli", "benghazi", "haftar"),
    "887": ("yémen", "yemen", "yemeni", "houthi", "houthis", "sanaa", "aden", "red sea", "mer rouge", "bab-el-mandeb"),
    "760": ("syrie", "syria", "syrian", "damascus", "damas", "aleppo", "alep", "idlib", "hts", "sdf"),
    "275": ("gaza", "palestine", "palestinian", "palestinien", "hamas", "rafah", "khan younis", "west bank", "cisjordanie"),
    "376": ("israël", "israel", "israeli", "idf", "tsahal", "gaza", "hamas", "hezbollah"),
    "422": ("liban", "lebanon", "lebanese", "hezbollah", "beirut", "beyrouth", "litani"),
    "706": ("somalie", "somalia", "somali", "al-shabaab", "shabaab", "mogadishu", "mogadiscio"),
    "231": ("éthiopie", "ethiopie", "ethiopia", "ethiopian", "amhara", "oromia", "tigray", "tigré", "fano"),
    "332": ("haïti", "haiti", "haitian", "port-au-prince", "viv ansanm"),
    "364": ("iran", "iranian", "tehran", "téhéran", "hormuz", "ormuz"),
    "562": ("niger", "niamey", "sahel", "jnim", "isgs"),
    "854": ("burkina", "burkina faso", "ouagadougou", "sahel", "jnim"),
    "566": ("nigeria", "nigéria", "boko haram", "iswap", "abuja"),
    "148": ("tchad", "chad", "n'djamena", "ndjamena"),
    "004": ("afghanistan", "afghan", "taliban", "kabul", "kaboul"),
    "368": ("irak", "iraq", "iraqi", "baghdad", "bagdad"),
    "170": ("colombie", "colombia", "colombian", "eln", "farc"),
    "508": ("mozambique", "cabo delgado"),
}

# URLs Wikipédia FR de référence pour fiabiliser les liens et illustrations
CONFLICT_WIKI_FALLBACKS = {
    "804": "https://fr.wikipedia.org/wiki/Guerre_russo-ukrainienne",
    "729": "https://fr.wikipedia.org/wiki/Guerre_civile_soudanaise_(depuis_2023)",
    "180": "https://fr.wikipedia.org/wiki/Guerre_du_Kivu",
    "104": "https://fr.wikipedia.org/wiki/Guerre_civile_en_Birmanie_(depuis_2021)",
    "466": "https://fr.wikipedia.org/wiki/Guerre_du_Mali",
    "434": "https://fr.wikipedia.org/wiki/Deuxi%C3%A8me_guerre_civile_libyenne",
    "887": "https://fr.wikipedia.org/wiki/Guerre_civile_y%C3%A9m%C3%A9nite",
    "760": "https://fr.wikipedia.org/wiki/Guerre_civile_syrienne",
    "275": "https://fr.wikipedia.org/wiki/Guerre_entre_Isra%C3%ABl_et_le_Hamas_(depuis_2023)",
    "376": "https://fr.wikipedia.org/wiki/Conflit_isra%C3%A9lo-palestinien",
    "422": "https://fr.wikipedia.org/wiki/Conflit_entre_Isra%C3%ABl_et_le_Liban",
}

STOPWORDS_FR = {
    "les", "des", "une", "dans", "pour", "par", "sur", "avec", "sans", "plus",
    "moins", "entre", "vers", "chez", "sous", "depuis", "avant", "après", "apres",
    "cette", "cet", "ces", "son", "ses", "leur", "leurs", "nous", "vous", "ils",
    "elles", "est", "sont", "ont", "fait", "être", "etre", "avoir", "aux", "qui",
    "que", "quoi", "dont", "mais", "donc", "car", "comme", "aussi", "tout", "tous",
    "toute", "toutes", "nouveau", "nouvelle", "nouveaux", "nouvelles", "contre",
    "face", "pays", "gouvernement", "président", "president", "ministre", "selon",
}

# Mots génériques de presse / faits divers exclus de la comparaison anti-doublon
GENERIC_NEWS_STOPWORDS = {
    "homme", "femme", "jeune", "personne", "personnes", "victime", "victimes",
    "suspect", "suspects", "individu", "individus", "auteur", "auteurs", "mineur",
    "enfant", "majeur", "automobiliste", "conducteur", "chauffeur", "passant",
    "interpellé", "interpelle", "interpellée", "interpellation", "arrêté", "arrete",
    "arrêtée", "arrestation", "placé", "place", "placée", "garde", "vue", "mis",
    "mise", "examen", "condamné", "condamne", "jugé", "juge", "poursuivi",
    "écroué", "ecroue", "enquête", "enquete", "ouverte", "plainte", "police",
    "gendarmerie", "gendarmes", "policiers", "pompiers", "secours", "justice",
    "tribunal", "procureur", "parquet", "mort", "morts", "tué", "tue", "blessé",
    "blesse", "blessés", "blesses", "décédé", "decede", "retrouvé", "retrouve",
    "découvert", "decouvert", "près", "pres", "hier", "soir", "matin", "nuit",
    "jour", "jours", "ans", "mois", "semaine", "semaines", "france", "annonce",
    "annoncé", "annoncee", "deux", "trois", "quatre", "cinq", "info", "direct",
}

FR_MONTHS = [
    "Janv.", "Févr.", "Mars", "Avr.", "Mai", "Juin",
    "Juil.", "Août", "Sept.", "Oct.", "Nov.", "Déc.",
]

VALID_DOMAINS = {"Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"}


def _normalize_text(text: Any) -> str:
    """Normalise en minuscules avec apostrophes droites ASCII."""
    return str(text or "").lower().replace("\u2019", "'").replace("\u2018", "'").strip()


def _matches_any_keyword(text: Any, keywords: tuple[str, ...] | set[str]) -> bool:
    """Recherche par frontières de mots (évite 'loi' dans 'Loire' ou 'emploi')."""
    hay = _normalize_text(text)
    if not hay:
        return False
    for raw_kw in keywords:
        kw = _normalize_text(raw_kw)
        if kw and re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", hay):
            return True
    return False


def _format_month_fr(dt: datetime) -> str:
    """Formate une date en mois abrégé français + année (ex: 'Déc. 2026')."""
    return f"{FR_MONTHS[dt.month - 1]} {dt.year}"


def parse_score(raw: Any) -> int:
    """Convertit un score ('4/5', 4, '3') en entier borné entre 1 et 5."""
    if isinstance(raw, (int, float)) and math.isfinite(raw):
        return max(1, min(5, int(round(raw))))
    match = re.search(r"([1-5])", str(raw or ""))
    return int(match.group(1)) if match else 3


def _parse_valid_coords(fact: dict[str, Any]) -> tuple[float, float] | None:
    """Valide et retourne (lat, lon) finis et dans les bornes terrestres, sinon None."""
    raw_lat = fact.get("lat")
    raw_lon = fact.get("lon")
    if raw_lat in (None, "") or raw_lon in (None, ""):
        return None
    try:
        lat = float(raw_lat)
        lon = float(raw_lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


def _point_in_polygon(lat: float, lon: float, polygon: list[tuple[float, float]]) -> bool:
    """Algorithme ray-casting pour tester si (lat, lon) est dans un polygone."""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        yi, xi = polygon[i]
        yj, xj = polygon[j]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def reindex_ids(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Réattribue des identifiants séquentiels propres (1, 2, 3...)."""
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if isinstance(item, dict):
            copy = dict(item)
            copy["id"] = idx
            out.append(copy)
    return out


def parse_any_datetime_utc(raw: Any) -> datetime | None:
    """
    Parse une date ISO 8601 OU RFC 2822 (format RSS : 'Mon, 01 Jan 2024 ...') en datetime UTC.
    Refuse les dates manifestement aberrantes (> +6h dans le futur).
    """
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None

    dt: datetime | None = None
    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None

    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)

    now = datetime.now(timezone.utc)
    if dt > now + timedelta(hours=6):
        return None
    return dt


def _tokenize_keywords(text: str) -> set[str]:
    """Extrait les mots-clés significatifs (hors stopwords) en minuscules."""
    tokens = re.findall(r"[a-zà-öø-ÿ0-9]{3,}", _normalize_text(text))
    return {t for t in tokens if t not in STOPWORDS_FR}


def _event_title_keywords(fact: dict[str, Any]) -> set[str]:
    """Mots-clés discriminants du titre (sans stopwords génériques ni nom de ville)."""
    loc_tokens = _tokenize_keywords(str(fact.get("location") or ""))
    return {
        t for t in _tokenize_keywords(str(fact.get("title") or ""))
        if t not in GENERIC_NEWS_STOPWORDS and t not in loc_tokens
    }


def _are_same_location(fact_a: dict[str, Any], fact_b: dict[str, Any]) -> bool:
    """Vérifie si deux faits se situent au même endroit (~120 km max)."""
    loc_a = _normalize_text(fact_a.get("location"))
    loc_b = _normalize_text(fact_b.get("location"))
    if loc_a and loc_b and (loc_a == loc_b or loc_a in loc_b or loc_b in loc_a):
        return True
    ca = _parse_valid_coords(fact_a)
    cb = _parse_valid_coords(fact_b)
    if ca and cb:
        return ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5 < 1.1
    return False


def fetch_rss_items(
    feeds: dict[str, str],
    prefix: str,
    limit_per_feed: int = 8,
) -> list[dict[str, str]]:
    """Collecte les dépêches RSS en attribuant un rss_id unique et une date UTC ISO fiable."""
    items: list[dict[str, str]] = []
    now_iso = datetime.now(timezone.utc).isoformat()
    counter = 0

    for source_name, url in feeds.items():
        try:
            parsed = feedparser.parse(url)
            for entry in parsed.entries[:limit_per_feed]:
                title = str(entry.get("title") or "").strip()
                link = str(entry.get("link") or "").strip()
                summary = re.sub(r"<[^>]+>", " ", str(entry.get("summary") or "")).strip()
                summary = re.sub(r"\s+", " ", summary)[:350]
                raw_pub = str(entry.get("published") or entry.get("updated") or "").strip()
                dt = parse_any_datetime_utc(raw_pub)
                published_iso = dt.isoformat() if dt else now_iso

                if title and link:
                    counter += 1
                    items.append({
                        "rss_id": f"{prefix}{counter}",
                        "source": source_name,
                        "title": title,
                        "summary": summary,
                        "published_iso": published_iso,
                        "url": link,
                    })
        except Exception as exc:
            print(f"[RSS] Erreur sur {source_name}: {exc}")
    return items


def _hydrate_fact_from_rss(
    raw_fact: dict[str, Any],
    rss_map: dict[str, dict[str, str]],
) -> dict[str, Any] | None:
    """
    Reconstruit url, sources et published_at en Python depuis les source_ids RSS
    renvoyés par Gemini. Rejette les fiches sans article source vérifié.
    """
    raw_ids = raw_fact.get("source_ids")
    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    elif not isinstance(raw_ids, list):
        raw_ids = []

    matched: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for rid in raw_ids:
        sid = str(rid or "").strip().upper()
        if sid in rss_map and sid not in seen_ids:
            seen_ids.add(sid)
            matched.append(rss_map[sid])

    # Repli secondaire uniquement si Gemini renvoie une URL exacte issue des flux collectés
    if not matched:
        raw_url = str(raw_fact.get("url") or "").strip()
        if raw_url:
            for entry in rss_map.values():
                if entry.get("url") == raw_url:
                    matched.append(entry)
                    break

    if not matched:
        print(f"[RSS Hydration] Rejeté (aucun source_id valide) : {raw_fact.get('title')!r}")
        return None

    sources_ordered: list[str] = []
    best_dt: datetime | None = None
    for entry in matched:
        src_name = entry["source"]
        if src_name.lower() not in {s.lower() for s in sources_ordered}:
            sources_ordered.append(src_name)
        dt = parse_any_datetime_utc(entry.get("published_iso"))
        if dt and (best_dt is None or dt > best_dt):
            best_dt = dt

    if best_dt is None:
        return None

    copy = dict(raw_fact)
    copy["sources"] = ", ".join(sources_ordered)
    copy["url"] = matched[0]["url"]
    copy["published_at"] = best_dt.isoformat()
    copy.pop("source_ids", None)
    return copy


def _clean_historical_timeline(raw_tl: Any, limit: int = 10) -> list[dict[str, str]]:
    """Normalise la chronologie historique (tournants majeurs)."""
    out_tl: list[dict[str, str]] = []
    if isinstance(raw_tl, list):
        for step in raw_tl:
            if not isinstance(step, dict):
                continue
            date_str = str(step.get("date") or "").strip()
            event_str = str(
                step.get("event") or step.get("description") or step.get("text") or ""
            ).strip()
            if date_str and event_str:
                out_tl.append({"date": date_str, "event": event_str})
    return out_tl[:limit]


def _hydrate_recent_timeline(
    raw_tl: Any,
    rss_map: dict[str, dict[str, str]],
    limit: int = 5,
) -> list[dict[str, str]]:
    """
    Reconstruit les événements des 6 derniers mois UNIQUEMENT à partir d'un source_id
    RSS réel (zéro événement inventé).
    """
    out: list[dict[str, str]] = []
    if not isinstance(raw_tl, list):
        return out

    seen_urls: set[str] = set()
    for step in raw_tl:
        if not isinstance(step, dict):
            continue
        event_str = str(
            step.get("event") or step.get("description") or step.get("text") or ""
        ).strip()
        if not event_str:
            continue

        sid = str(step.get("source_id") or "").strip().upper()
        if not sid and isinstance(step.get("source_ids"), list) and step["source_ids"]:
            sid = str(step["source_ids"][0] or "").strip().upper()

        entry = rss_map.get(sid)
        if not entry:
            continue

        url = entry["url"]
        if url in seen_urls:
            continue
        seen_urls.add(url)

        dt = parse_any_datetime_utc(entry.get("published_iso"))
        if dt is None:
            continue

        out.append({
            "date": _format_month_fr(dt),
            "event": event_str,
            "source": entry["source"],
            "url": url,
            "published_at": dt.isoformat(),
        })
    return out[:limit]


def _canonical_conflict_iso(z: dict[str, Any]) -> str:
    """Résout le code ISO numérique 3 chiffres d'un conflit (unifie RD Congo / RDC / DRC, etc.)."""
    raw_iso = str(z.get("iso_n3") or "").strip()
    if raw_iso.isdigit():
        padded = raw_iso.zfill(3)
        if padded != "000":
            return padded
    country_norm = _normalize_text(z.get("country"))
    if country_norm in COUNTRY_TO_ISO:
        return COUNTRY_TO_ISO[country_norm]
    for alias, code in COUNTRY_TO_ISO.items():
        if _matches_any_keyword(country_norm, (alias,)):
            return code
    return ""


def _conflict_key(z: dict[str, Any]) -> str:
    """Clé unique stable d'un conflit : priorité stricte à iso_n3 seul."""
    iso = _canonical_conflict_iso(z)
    if iso:
        return f"iso:{iso}"
    return f"name:{_normalize_text(z.get('country'))}"


def _find_conflict_rss(
    conflict: dict[str, Any],
    world_items: list[dict[str, str]],
    limit: int = 6,
) -> list[dict[str, str]]:
    """Recherche bilingue FR/EN les dépêches RSS correspondant à un conflit."""
    iso = _canonical_conflict_iso(conflict)
    aliases = list(CONFLICT_ALIASES.get(iso, ()))
    country_norm = _normalize_text(conflict.get("country"))
    if country_norm and country_norm not in aliases:
        aliases.append(country_norm)
    zone_tokens = [
        t for t in _tokenize_keywords(str(conflict.get("zone_label") or ""))
        if t not in {"est", "sud", "nord", "ouest", "centre", "foyer", "front", "zone"}
    ]
    aliases.extend(zone_tokens)

    if not aliases:
        return []

    matches: list[dict[str, str]] = []
    kw_tuple = tuple(dict.fromkeys(aliases))
    for rss in world_items:
        hay = f"{rss.get('title', '')} {rss.get('summary', '')}"
        if _matches_any_keyword(hay, kw_tuple):
            matches.append({
                "rss_id": rss["rss_id"],
                "source": rss["source"],
                "title": rss["title"],
                "published_iso": rss["published_iso"],
            })
            if len(matches) >= limit:
                break
    return matches


def extract_json_payload(raw_text: str) -> Any:
    """Extrait un objet ou tableau JSON depuis une réponse texte Gemini."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Réponse Gemini vide.")

    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    for open_ch, close_ch in [("[", "]"), ("{", "}")]:
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                continue

    raise ValueError(f"Impossible d'extraire du JSON valide : {text[:250]}")


def call_gemini_json(
    client: genai.Client,
    prompt: str,
    max_retries: int = 3,
    model_name: str | None = None,
) -> Any:
    """
    Appelle Gemini en mode JSON strict (sans google_search pour éviter les erreurs 429
    sur le palier gratuit) avec retry sur les erreurs temporaires 503.
    """
    target_model = model_name or MODEL_NAME
    config_kwargs: dict[str, Any] = {"response_mime_type": "application/json"}
    if "hydrogen" not in target_model.lower():
        config_kwargs["temperature"] = 0.2

    config = types.GenerateContentConfig(**config_kwargs)

    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model=target_model,
                contents=prompt,
                config=config,
            )
            return extract_json_payload(response.text or "")
        except Exception as exc:
            last_exc = exc
            msg = str(exc)
            if ("503" in msg or "UNAVAILABLE" in msg) and attempt < max_retries - 1:
                wait_s = 5 * (2 ** attempt)
                print(f"[Gemini:{target_model}] 503 temporaire, nouvelle tentative dans {wait_s}s...")
                time.sleep(wait_s)
                continue
            raise
    if last_exc:
        raise last_exc


def call_conflict_model_with_fallback(client: genai.Client, prompt: str, label: str) -> Any:
    """
    Appelle CONFLICT_MODEL_NAME (gemini-4-hydrogen) avec pause anti-429,
    repli automatique sur MODEL_NAME (gemini-3.5-flash-lite).
    """
    global _last_hydrogen_call_ts

    attempts = [CONFLICT_MODEL_NAME]
    if MODEL_NAME != CONFLICT_MODEL_NAME:
        attempts.append(MODEL_NAME)

    last_exc: Exception | None = None
    for model_id in attempts:
        if "hydrogen" in model_id.lower():
            elapsed = time.monotonic() - _last_hydrogen_call_ts
            if _last_hydrogen_call_ts > 0.0 and elapsed < MIN_HYDROGEN_INTERVAL_S:
                wait_s = round(MIN_HYDROGEN_INTERVAL_S - elapsed, 1)
                print(f"[{label}] Pause anti-429 de {wait_s}s avant appel {model_id}...")
                time.sleep(wait_s)
            _last_hydrogen_call_ts = time.monotonic()

        try:
            res = call_gemini_json(client, prompt, model_name=model_id)
            print(f"[{label}] OK via {model_id}.")
            return res
        except Exception as exc:
            last_exc = exc
            print(f"[{label}] Échec via {model_id} : {exc}")
    if last_exc:
        raise last_exc


def _merge_recent_timelines(
    old_list: list[dict[str, Any]],
    new_list: list[dict[str, Any]],
    limit: int = 5,
) -> list[dict[str, str]]:
    """
    Accumule les événements récents sourcés (< 6 mois), déduplique par URL ou sujet,
    et conserve les 5 plus récents classés du plus ancien au plus récent.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=183)
    pool: list[dict[str, Any]] = []

    for raw_list in (old_list or [], new_list or []):
        for step in raw_list:
            if not isinstance(step, dict):
                continue
            event_str = str(step.get("event") or "").strip()
            url = str(step.get("url") or "").strip()
            # Exige une vraie source URL (purge les anciens faits non sourcés)
            if not event_str or not url:
                continue
            dt = parse_any_datetime_utc(step.get("published_at"))
            if dt and dt < cutoff:
                continue
            ts = dt.timestamp() if dt else now.timestamp()
            date_label = str(step.get("date") or (_format_month_fr(dt) if dt else "")).strip()
            ev_tokens = _tokenize_keywords(event_str) - GENERIC_NEWS_STOPWORDS

            duplicate = False
            for existing in pool:
                if existing["url"] == url:
                    duplicate = True
                    break
                ex_tokens = existing["_tokens"]
                if ev_tokens and ex_tokens:
                    common = ev_tokens & ex_tokens
                    union = ev_tokens | ex_tokens
                    if len(common) >= 3 and (len(common) / max(1, len(union))) >= 0.45:
                        duplicate = True
                        break
            if not duplicate:
                pool.append({
                    "date": date_label,
                    "event": event_str,
                    "source": str(step.get("source") or "").strip(),
                    "url": url,
                    "published_at": dt.isoformat() if dt else "",
                    "_ts": ts,
                    "_tokens": ev_tokens,
                })

    pool.sort(key=lambda x: x["_ts"])
    kept = pool[-limit:]
    return [{k: v for k, v in item.items() if not k.startswith("_")} for item in kept]


def sanitize_conflict_zones(
    items: Any,
    rss_map: dict[str, dict[str, str]],
    now_iso: str,
) -> list[dict[str, Any]]:
    """Valide et normalise les zones de conflit retournées par Gemini."""
    if not isinstance(items, list):
        return []
    valid_types = {"international", "intra_national", "insurrection"}
    cleaned: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        country = str(item.get("country") or "").strip()
        ctype = str(item.get("type") or "insurrection").strip()
        if ctype not in valid_types:
            ctype = "insurrection"
        poly = item.get("zone_polygon")
        coords = _parse_valid_coords(item)
        if not country or not isinstance(poly, dict) or coords is None:
            print(f"[Conflits Garde-fou] Zone ignorée (nom, polygone ou coords invalides) : {country!r}")
            continue

        iso = _canonical_conflict_iso(item)
        timeline = _clean_historical_timeline(item.get("timeline"), 10)
        recent_timeline = _hydrate_recent_timeline(item.get("recent_timeline"), rss_map, 5)

        wiki_url = str(item.get("wikipedia_url") or "").strip()
        if (
            not wiki_url
            or "wikipedia.org/wiki/" not in wiki_url
            or wiki_url.lower().endswith(f"/{country.lower()}")
        ):
            wiki_url = CONFLICT_WIKI_FALLBACKS.get(iso, wiki_url)

        # Hydrate source / url du conflit depuis source_ids RSS si présent
        src_str = ""
        url_str = ""
        raw_sids = item.get("source_ids")
        if isinstance(raw_sids, list):
            for sid in raw_sids:
                entry = rss_map.get(str(sid or "").strip().upper())
                if entry:
                    if not url_str:
                        url_str = entry["url"]
                    if entry["source"].lower() not in src_str.lower():
                        src_str = _merge_sources(src_str, entry["source"])

        cleaned.append({
            "iso_n3": iso,
            "country": country,
            "zone_label": str(item.get("zone_label") or country).strip().upper(),
            "type": ctype,
            "intensity_rank": parse_score(item.get("intensity_rank", 3)),
            "lat": coords[0],
            "lon": coords[1],
            "zone_polygon": poly,
            "belligerents": str(item.get("belligerents") or "").strip(),
            "since": str(item.get("since") or "").strip(),
            "status": str(item.get("status") or "Actif").strip(),
            "summary": str(item.get("summary") or "").strip(),
            "wikipedia_url": wiki_url,
            "timeline": timeline,
            "recent_timeline": recent_timeline,
            "source": src_str,
            "url": url_str,
            "last_seen_at": now_iso,
        })
    return reindex_ids(cleaned)


def merge_conflict_zones(
    existing_zones: list[dict[str, Any]],
    new_zones: list[dict[str, Any]],
    now_iso: str,
) -> list[dict[str, Any]]:
    """
    Fusionne et déduplique par iso_n3 canonique (corrige les doublons type 'RD Congo' vs
    'République démocratique du Congo'), cumule recent_timeline sourcée, conserve les
    zones vues dans les CONFLICT_RETENTION_DAYS derniers jours, et trie par intensity_rank.
    """
    now = datetime.now(timezone.utc)
    pool: dict[str, dict[str, Any]] = {}

    def _merge_two(old: dict[str, Any], incoming: dict[str, Any], refresh_seen: bool) -> dict[str, Any]:
        merged = dict(old)
        merged.update(incoming)

        canonical_iso = _canonical_conflict_iso(incoming) or _canonical_conflict_iso(old)
        if canonical_iso:
            merged["iso_n3"] = canonical_iso

        if len(incoming.get("timeline") or []) < len(old.get("timeline") or []) and old.get("timeline"):
            merged["timeline"] = old["timeline"]

        merged["recent_timeline"] = _merge_recent_timelines(
            old.get("recent_timeline") or [],
            incoming.get("recent_timeline") or [],
            limit=5,
        )

        new_sum = str(incoming.get("summary") or "").strip()
        old_sum = str(old.get("summary") or "").strip()
        if len(new_sum) < len(old_sum) and len(new_sum) < 350:
            merged["summary"] = old_sum

        if not incoming.get("wikipedia_url") and old.get("wikipedia_url"):
            merged["wikipedia_url"] = old["wikipedia_url"]
        if not incoming.get("url") and old.get("url"):
            merged["url"] = old["url"]
            merged["source"] = old.get("source", "")

        if refresh_seen:
            merged["last_seen_at"] = now_iso
        else:
            old_dt = parse_any_datetime_utc(old.get("last_seen_at"))
            inc_dt = parse_any_datetime_utc(incoming.get("last_seen_at"))
            if old_dt and inc_dt:
                merged["last_seen_at"] = max(old_dt, inc_dt).isoformat()
            else:
                merged["last_seen_at"] = old.get("last_seen_at") or incoming.get("last_seen_at") or now_iso
        return merged

    # 1. Charge et déduplique l'existant (purge > CONFLICT_RETENTION_DAYS sans mention active)
    for z in existing_zones:
        if not isinstance(z, dict) or not str(z.get("country") or "").strip():
            continue
        if not isinstance(z.get("zone_polygon"), dict) or _parse_valid_coords(z) is None:
            continue

        copy = dict(z)
        canonical_iso = _canonical_conflict_iso(copy)
        if canonical_iso:
            copy["iso_n3"] = canonical_iso

        # Migration douce : si last_seen_at est absent, on l'initialise à now_iso
        seen_dt = parse_any_datetime_utc(copy.get("last_seen_at"))
        if seen_dt is None:
            copy["last_seen_at"] = now_iso
        elif (now - seen_dt).total_seconds() / 86400 > CONFLICT_RETENTION_DAYS:
            print(f"[Conflits] Expiré (> {CONFLICT_RETENTION_DAYS}j sans mention active) : {copy.get('country')}")
            continue

        copy["recent_timeline"] = _merge_recent_timelines(copy.get("recent_timeline") or [], [], limit=5)

        k = _conflict_key(copy)
        if k in pool:
            print(f"[Conflits] Doublon existant fusionné : {pool[k].get('country')} + {copy.get('country')} ({k})")
            pool[k] = _merge_two(pool[k], copy, refresh_seen=False)
        else:
            pool[k] = copy

    # 2. Fusionne les nouvelles zones (met à jour last_seen_at)
    for z in new_zones:
        if not isinstance(z, dict) or not str(z.get("country") or "").strip():
            continue
        k = _conflict_key(z)
        if k in pool:
            pool[k] = _merge_two(pool[k], z, refresh_seen=True)
        else:
            copy = dict(z)
            copy["last_seen_at"] = now_iso
            pool[k] = copy

    result = list(pool.values())
    result.sort(
        key=lambda x: (parse_score(x.get("intensity_rank", 3)), x.get("country", "")),
        reverse=True,
    )
    return reindex_ids(result)


def enrich_incomplete_conflicts(
    client: genai.Client,
    zones: list[dict[str, Any]],
    world_items: list[dict[str, str]],
    world_rss_map: dict[str, dict[str, str]],
) -> tuple[list[dict[str, Any]], bool]:
    """
    Passe dédiée légère (sans polygones GeoJSON) pour :
    - compléter summary (< 350 car.) ou timeline historique (< 6)
    - extraire des événements récents 100 % sourcés via les alias bilingues FR/EN
      (uniquement s'il existe de vraies dépêches RSS correspondantes).
    Retourne (zones, ok_flag).
    """
    now_dt = datetime.now(timezone.utc)
    window_start = _format_month_fr(now_dt - timedelta(days=183))
    window_end = _format_month_fr(now_dt)

    targets: list[tuple[dict[str, Any], list[dict[str, str]]]] = []
    for z in zones:
        related_rss = _find_conflict_rss(z, world_items, limit=6)
        needs_text = (
            len(str(z.get("summary") or "").strip()) < 350
            or len(z.get("timeline") or []) < 6
        )
        if needs_text or related_rss:
            targets.append((z, related_rss))

    if not targets:
        return (zones, False)

    print(f"[Gemini Conflits] Enrichissement ciblé de {len(targets)} zone(s)...")
    by_key = {_conflict_key(z): z for z in zones}
    any_ok = False

    for i in range(0, len(targets), 5):
        batch = targets[i : i + 5]
        light_batch = [
            {
                "conflict_key": _conflict_key(z),
                "country": z.get("country"),
                "zone_label": z.get("zone_label"),
                "since": z.get("since"),
                "belligerents": z.get("belligerents"),
                "need_summary": len(str(z.get("summary") or "").strip()) < 350,
                "need_timeline": len(z.get("timeline") or []) < 6,
                "recent_rss": rss_list,
            }
            for z, rss_list in batch
        ]
        enrich_prompt = f"""
Tu es un analyste géopolitique francophone. Nous sommes en {window_end}.
Pour CHACUN des conflits suivants :
{json.dumps(light_batch, ensure_ascii=False)}

RÈGLE ANTI-HALLUCINATION STRICTE :
- Pour "recent_timeline", utilise EXCLUSIVEMENT les dépêches présentes dans "recent_rss" de ce conflit.
- Chaque élément de "recent_timeline" DOIT contenir "source_id" égal au "rss_id" exact de la dépêche source.
- Si "recent_rss" est vide ou ne contient pas de fait pertinent, retourne "recent_timeline": [] (NE COMBLE JAMAIS le vide avec un événement inventé).

Retourne UNIQUEMENT un tableau JSON contenant pour chaque conflit :
- "conflict_key" : exactement le même identifiant que ci-dessus
- "summary" : 5 à 7 phrases complètes et détaillées en français (minimum 450 caractères) couvrant origines, acteurs, zones de combat, enjeux humanitaires/stratégiques et situation actuelle.
- "timeline" : entre 6 et 10 tournants historiques majeurs [{{"date": "Fév. 2022", "event": "Description"}}]
- "recent_timeline" : 0 à 5 événements marquants tirés UNIQUEMENT de "recent_rss" ({window_start} à {window_end}) [{{"event": "Description courte en français", "source_id": "W12"}}]
"""
        res = None
        try:
            res = call_conflict_model_with_fallback(client, enrich_prompt, "Enrich Conflits")
            any_ok = True
        except Exception as exc:
            print(f"[Enrich Conflits] Échec complet du lot : {exc}")

        if not isinstance(res, list):
            continue

        for item in res:
            if not isinstance(item, dict):
                continue
            ck = str(item.get("conflict_key") or "").strip()
            target = by_key.get(ck)
            if not target:
                continue

            new_sum = str(item.get("summary") or "").strip()
            if len(new_sum) > len(str(target.get("summary") or "").strip()):
                target["summary"] = new_sum

            new_tl = _clean_historical_timeline(item.get("timeline"), 10)
            if len(new_tl) > len(target.get("timeline") or []):
                target["timeline"] = new_tl

            new_rec = _hydrate_recent_timeline(item.get("recent_timeline"), world_rss_map, 5)
            if new_rec:
                target["recent_timeline"] = _merge_recent_timelines(
                    target.get("recent_timeline") or [],
                    new_rec,
                    limit=5,
                )

    return (reindex_ids(zones), any_ok)


def is_same_topic(fact_a: dict[str, Any], fact_b: dict[str, Any]) -> bool:
    """
    Détermine si deux dépêches traitent réellement du même événement.
    Exclut les mots génériques (homme, interpellé, police...) et le nom de la ville
    pour éviter de fusionner une agression et un cambriolage au même endroit.
    """
    title_a = _event_title_keywords(fact_a)
    title_b = _event_title_keywords(fact_b)
    if not title_a or not title_b:
        return False

    common_title = title_a & title_b
    union_title = title_a | title_b
    jaccard_title = len(common_title) / max(1, len(union_title))

    if len(common_title) >= 3 and jaccard_title >= 0.45:
        return True

    full_a = _tokenize_keywords(
        f"{fact_a.get('title', '')} {fact_a.get('analysis', fact_a.get('summary', ''))}"
    ) - GENERIC_NEWS_STOPWORDS
    full_b = _tokenize_keywords(
        f"{fact_b.get('title', '')} {fact_b.get('analysis', fact_b.get('summary', ''))}"
    ) - GENERIC_NEWS_STOPWORDS
    common_full = full_a & full_b
    union_full = full_a | full_b
    jaccard_full = len(common_full) / max(1, len(union_full))

    if len(common_title) >= 2 and jaccard_title >= 0.50 and len(common_full) >= 5:
        return True

    same_domain = str(fact_a.get("domain") or "") == str(fact_b.get("domain") or "")
    if _are_same_location(fact_a, fact_b) and same_domain:
        if len(common_title) >= 2 and jaccard_title >= 0.40:
            return True

    if len(common_full) >= 8 and jaccard_full >= 0.38:
        return True

    return False


def _merge_sources(src_a: Any, src_b: Any) -> str:
    """Fusionne proprement les noms de sources sans doublons (apostrophes normalisées)."""
    parts: list[str] = []
    seen: set[str] = set()
    for raw in (src_a, src_b):
        for p in str(raw or "").split(","):
            name = p.strip()
            key = _normalize_text(name)
            if name and key not in seen:
                seen.add(key)
                parts.append(name)
    return ", ".join(parts)


def _normalize_world_region(fact: dict[str, Any]) -> str:
    """
    Corrige la région d'un fait Monde à partir de sa localisation d'origine (location, lat, lon),
    jamais depuis la cible (target_location) ou un pays mentionné dans le titre.
    """
    raw_region = str(fact.get("region") or "").strip()
    loc = _normalize_text(fact.get("location"))

    keyword_regions = [
        ("Amérique du Nord", (
            "washington", "new york", "ottawa", "montréal", "montreal", "toronto",
            "vancouver", "los angeles", "san francisco", "chicago", "miami", "houston",
            "dallas", "boston", "seattle", "atlanta", "denver", "états-unis", "etats-unis",
            "usa", "canada", "maison-blanche", "maison blanche", "pentagone", "capitol",
            "hawaï", "hawai", "alaska", "floride", "californie", "texas",
        )),
        ("Amérique latine", (
            "mexico", "mexique", "bogota", "colombie", "caracas", "venezuela", "lima",
            "pérou", "perou", "brasilia", "rio de janeiro", "são paulo", "sao paulo",
            "brésil", "bresil", "buenos aires", "argentine", "santiago", "chili",
            "la havane", "cuba", "panama", "quito", "équateur", "equateur", "montevideo",
            "uruguay", "paraguay", "bolivie", "haïti", "haiti", "saint-domingue",
            "guatemala", "honduras", "salvador", "nicaragua", "costa rica",
        )),
        ("Océanie", (
            "sydney", "melbourne", "canberra", "perth", "brisbane", "australie",
            "wellington", "auckland", "nouvelle-zélande", "nouvelle-zelande",
            "suva", "fidji", "port moresby", "papouasie", "nouméa", "noumea",
            "nouvelle-calédonie", "nouvelle-caledonie", "papeete", "tahiti", "polynésie",
        )),
        ("Moyen-Orient", (
            "tel-aviv", "tel aviv", "jérusalem", "jerusalem", "gaza", "cisjordanie",
            "israël", "israel", "palestine", "beyrouth", "liban", "damas", "syrie",
            "bagdad", "irak", "téhéran", "teheran", "iran", "riyad", "djeddah",
            "arabie saoudite", "doha", "qatar", "abou dabi", "abu dhabi", "dubaï",
            "dubai", "émirats", "emirats", "koweït", "koweit", "mascate", "oman",
            "sanaa", "aden", "yémen", "yemen", "amman", "jordanie", "ormuz",
            "bab-el-mandeb", "mer rouge", "bahreïn", "bahrein",
        )),
        ("Asie-Pacifique", (
            "pékin", "pekin", "beijing", "shanghai", "shenzhen", "hong kong", "taipei",
            "taïwan", "taiwan", "tokyo", "osaka", "japon", "séoul", "seoul", "pyongyang",
            "corée", "coree", "manille", "philippines", "hanoï", "hanoi", "hô chi minh",
            "vietnam", "bangkok", "thaïlande", "thailande", "singapour", "jakarta",
            "indonésie", "indonesie", "kuala lumpur", "malaisie", "new delhi", "mumbai",
            "inde", "islamabad", "karachi", "pakistan", "kaboul", "afghanistan", "dacca",
            "bangladesh", "colombo", "sri lanka", "rangoun", "naypyidaw", "birmanie",
            "myanmar", "phnom penh", "cambodge", "vientiane", "laos", "oulan-bator",
            "mongolie", "mer de chine", "chine",
        )),
        ("Europe", (
            "paris", "marseille", "lyon", "londres", "bruxelles", "berlin", "munich",
            "francfort", "madrid", "barcelone", "rome", "milan", "lisbonne", "amsterdam",
            "la haye", "varsovie", "cracovie", "prague", "vienne", "budapest", "berne",
            "genève", "geneve", "zurich", "oslo", "stockholm", "helsinki", "copenhague",
            "dublin", "athènes", "athenes", "bucarest", "sofia", "belgrade", "zagreb",
            "sarajevo", "kiev", "kyiv", "kharkiv", "odessa", "ukraine", "moscou",
            "saint-pétersbourg", "minsk", "biélorussie", "chisinau", "moldavie",
            "tallinn", "riga", "vilnius", "reykjavik", "france", "royaume-uni",
            "allemagne", "espagne", "italie", "portugal", "pologne", "suède", "norvège",
            "finlande", "belgique", "pays-bas", "suisse", "autriche", "grèce", "russie",
        )),
        ("Afrique", (
            "dakar", "sénégal", "senegal", "abidjan", "côte d'ivoire", "cote d'ivoire",
            "bamako", "mali", "niamey", "niger", "ouagadougou", "burkina", "conakry",
            "guinée", "guinee", "accra", "ghana", "lagos", "abuja", "nigeria", "yaoundé",
            "douala", "cameroun", "libreville", "gabon", "kinshasa", "goma", "rdc",
            "brazzaville", "congo", "luanda", "angola", "le cap", "johannesburg",
            "pretoria", "afrique du sud", "maputo", "mozambique", "harare", "zimbabwe",
            "nairobi", "kenya", "addis-abeba", "éthiopie", "ethiopie", "mogadiscio",
            "somalie", "khartoum", "el-facher", "soudan", "juba", "tripoli", "benghazi",
            "libye", "tunis", "tunisie", "alger", "algérie", "algerie", "rabat",
            "casablanca", "maroc", "nouakchott", "mauritanie", "n'djamena", "tchad",
            "bangui", "centrafrique", "antananarivo", "madagascar", "kigali", "rwanda",
            "sahel",
        )),
    ]
    for region_name, keywords in keyword_regions:
        if _matches_any_keyword(loc, keywords):
            if region_name == "Moyen-Orient" and raw_region == "Afrique" and "caire" in loc:
                return raw_region
            return region_name

    coords = _parse_valid_coords(fact)
    if coords is None:
        return raw_region
    lat, lon = coords

    if (lat < -10.5 and lon >= 110.0) or (-25.0 <= lat <= 5.0 and lon >= 141.0):
        return "Océanie"
    if lon < -25.0:
        if lat >= 32.5 or (lon < -125.0 and lat >= 18.0):
            return "Amérique du Nord"
        if lat < 24.5:
            return "Amérique latine"
        return raw_region if raw_region in {"Amérique du Nord", "Amérique latine"} else "Amérique du Nord"
    if lon >= 62.0 and lat >= -10.5:
        if lat >= 55.0 and raw_region == "Europe":
            return "Europe"
        return "Asie-Pacifique"
    if lat <= 11.5 and -25.0 <= lon <= 52.0:
        return "Afrique"
    if 12.5 <= lat <= 37.5 and 34.0 <= lon <= 60.0:
        return "Moyen-Orient"
    if lat >= 41.5 and -25.0 <= lon <= 40.0:
        return "Europe"
    if 12.0 <= lat <= 36.0 and -25.0 <= lon <= 34.0:
        if raw_region == "Moyen-Orient" and lon >= 25.0:
            return "Moyen-Orient"
        return "Afrique"
    if 36.0 <= lat < 41.5 and -10.0 <= lon <= 26.0:
        return "Europe"

    return raw_region


def _prepare_world_fact(fact: dict[str, Any], force_not_new: bool, now: datetime) -> dict[str, Any] | None:
    """Valide une fiche Monde unitaire (une fiche défectueuse n'invalide pas le lot entier)."""
    if not isinstance(fact, dict):
        return None
    title = str(fact.get("title") or "").strip()
    analysis = str(fact.get("analysis") or "").strip()
    if not title or not analysis:
        print(f"[Monde Garde-fou] Ignoré (titre ou analysis vide) : {title!r}")
        return None

    coords = _parse_valid_coords(fact)
    if coords is None:
        print(f"[Monde Garde-fou] Ignoré (coordonnées lat/lon invalides) : {title!r}")
        return None

    dt = parse_any_datetime_utc(fact.get("published_at"))
    if dt is None:
        print(f"[Monde Garde-fou] Expiré (published_at invalide) : {title!r}")
        return None
    if (now - dt).total_seconds() / 3600 > 48.0:
        return None

    domain = str(fact.get("domain") or "Diplomatie").strip()
    if domain not in VALID_DOMAINS:
        domain = "Diplomatie"

    copy = dict(fact)
    copy["lat"] = coords[0]
    copy["lon"] = coords[1]
    copy["domain"] = domain
    copy["region"] = _normalize_world_region(copy)
    copy["published_at"] = dt.isoformat()
    if copy["region"] not in REGION_QUOTAS:
        print(f"[Monde Garde-fou] Ignoré (région inconnue {copy['region']!r}) : {title!r}")
        return None
    if force_not_new:
        copy["is_new"] = False
    copy["_score_num"] = parse_score(copy.get("score"))
    copy["_ts"] = dt.timestamp()
    return copy


def merge_world_facts_48h(
    existing_facts: list[dict[str, Any]],
    new_facts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Conserve les faits Monde < 48h, corrige la région depuis le point d'origine,
    déduplique par sujet, met is_new=False sur les actualisations / anciens faits,
    puis applique les quotas régionaux.
    """
    now = datetime.now(timezone.utc)
    pool: list[dict[str, Any]] = []

    for fact in existing_facts:
        copy = _prepare_world_fact(fact, force_not_new=True, now=now)
        if copy is None:
            continue
        match = next((p for p in pool if is_same_topic(p, copy)), None)
        if match is not None:
            merged_sources = _merge_sources(match.get("sources"), copy.get("sources"))
            if copy["_score_num"] > match["_score_num"] or copy["_ts"] >= match["_ts"]:
                match.update(copy)
            match["sources"] = merged_sources
            match["region"] = _normalize_world_region(match)
            match["is_new"] = False
        else:
            pool.append(copy)

    for fact in new_facts:
        copy = _prepare_world_fact(fact, force_not_new=False, now=now)
        if copy is None:
            continue
        match = next((p for p in pool if is_same_topic(p, copy)), None)
        if match is not None:
            merged_sources = _merge_sources(match.get("sources"), copy.get("sources"))
            if copy["_score_num"] > match["_score_num"] or copy["_ts"] >= match["_ts"]:
                match.update(copy)
            match["sources"] = merged_sources
            match["region"] = _normalize_world_region(match)
            match["is_new"] = False
        else:
            copy["is_new"] = True
            pool.append(copy)

    pool.sort(key=lambda x: (x["_score_num"], x["_ts"]), reverse=True)
    selected: list[dict[str, Any]] = []
    region_counts: dict[str, int] = {r: 0 for r in REGION_QUOTAS}

    for item in pool:
        region = str(item.get("region") or "").strip()
        if region not in REGION_QUOTAS:
            continue
        if region == "Océanie" and item["_score_num"] < 3:
            continue
        if region_counts[region] >= REGION_QUOTAS[region]:
            continue
        region_counts[region] += 1
        selected.append({k: v for k, v in item.items() if not k.startswith("_")})

    return reindex_ids(selected)


def _is_france_fact_abroad(fact: dict[str, Any]) -> bool:
    """
    Détecte avec précision si un fait se situe hors de France métropolitaine + Corse
    (exclut Bruxelles, Genève, Barcelone, Francfort, Zurich, Luxembourg, Turin, Milan, etc.).
    """
    if fact.get("is_abroad") is True:
        return True
    if _matches_any_keyword(fact.get("location"), FOREIGN_BORDER_CITIES):
        return True
    coords = _parse_valid_coords(fact)
    if coords is None:
        return False
    lat, lon = coords
    in_metro = _point_in_polygon(lat, lon, FRANCE_METRO_POLY)
    in_corsica = _point_in_polygon(lat, lon, FRANCE_CORSICA_POLY)
    return not (in_metro or in_corsica)


def _has_direct_france_link(fact: dict[str, Any]) -> bool:
    """
    Vérifie qu'un fait situé à l'étranger mentionne explicitement un lien direct
    avec la France (france, français, quai d'orsay, paris, outre-mer, etc.).
    """
    text = f"{fact.get('title', '')} {fact.get('summary', '')} {fact.get('location', '')}"
    return _matches_any_keyword(text, FRANCE_ABROAD_LINK_KEYWORDS)


def _is_faits_divers_only_source(sources_raw: Any) -> bool:
    """Retourne True si toutes les sources proviennent uniquement de Midi Libre / L'Indépendant."""
    source_parts = [_normalize_text(p) for p in str(sources_raw or "").split(",") if p.strip()]
    return bool(source_parts) and all(s in FAITS_DIVERS_ONLY_SOURCES for s in source_parts)


def _has_security_priority(fact: dict[str, Any]) -> bool:
    """Retourne True si le fait relève de la sécurité nationale / terrorisme / DGSI."""
    text = f"{fact.get('title', '')} {fact.get('summary', '')}"
    return _matches_any_keyword(text, SECURITY_PRIORITY_KEYWORDS)


def _normalize_france_category(fact: dict[str, Any]) -> str:
    """
    Applique les règles strictes de classement France avec frontières de mots (\b...\b) :
    - Attentat déjoué / DGSI / terrorisme / sécurité nationale -> toujours 'importante'
    - L'Indépendant / Midi Libre -> exclusivement 'fait_divers'
    - Autres mots-clés politiques/institutionnels -> 'importante'
    """
    if _has_security_priority(fact):
        return "importante"

    if _is_faits_divers_only_source(fact.get("sources")):
        return "fait_divers"

    text = f"{fact.get('title', '')} {fact.get('summary', '')}"
    if _matches_any_keyword(text, IMPORTANT_FRANCE_KEYWORDS):
        return "importante"

    cat = str(fact.get("category") or "importante").strip()
    return "fait_divers" if cat == "fait_divers" else "importante"


def merge_france_facts_24h(
    existing_facts: list[dict[str, Any]],
    new_facts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Conserve les actualités France < 24h, filtre les faits étrangers sans lien
    direct avec la France, déduplique par sujet, réserve is_new=True aux inédits,
    et applique le quota strict : 8 infos importantes + 4 faits divers.
    """
    now = datetime.now(timezone.utc)
    pool: list[dict[str, Any]] = []

    def _prepare_france_fact(fact: dict[str, Any], force_not_new: bool) -> dict[str, Any] | None:
        if not isinstance(fact, dict):
            return None
        title = str(fact.get("title") or "").strip()
        summary = str(fact.get("summary") or "").strip()
        if not title or not summary:
            print(f"[France Garde-fou] Ignoré (titre ou summary vide) : {title!r}")
            return None
        coords = _parse_valid_coords(fact)
        if coords is None:
            print(f"[France Garde-fou] Ignoré (coordonnées lat/lon invalides) : {title!r}")
            return None
        dt = parse_any_datetime_utc(fact.get("published_at"))
        if dt is None:
            print(f"[France Garde-fou] Expiré (published_at invalide) : {title!r}")
            return None
        if (now - dt).total_seconds() / 3600 > 24.0:
            return None

        copy = dict(fact)
        copy["lat"] = coords[0]
        copy["lon"] = coords[1]
        copy["published_at"] = dt.isoformat()
        abroad = _is_france_fact_abroad(copy)
        if abroad and not _has_direct_france_link(copy):
            print(f"[France Garde-fou] Exclu (étranger sans lien France) : {title}")
            return None

        copy["is_abroad"] = abroad
        copy["category"] = _normalize_france_category(copy)
        if force_not_new:
            copy["is_new"] = False
        copy["_ts"] = dt.timestamp()
        return copy

    for fact in existing_facts:
        copy = _prepare_france_fact(fact, force_not_new=True)
        if copy is None:
            continue
        match = next((p for p in pool if is_same_topic(p, copy)), None)
        if match is not None:
            merged_sources = _merge_sources(match.get("sources"), copy.get("sources"))
            if copy["_ts"] >= match["_ts"]:
                match.update(copy)
            match["sources"] = merged_sources
            match["category"] = _normalize_france_category(match)
            match["is_new"] = False
        else:
            pool.append(copy)

    for fact in new_facts:
        copy = _prepare_france_fact(fact, force_not_new=False)
        if copy is None:
            continue
        match = next((p for p in pool if is_same_topic(p, copy)), None)
        if match is not None:
            merged_sources = _merge_sources(match.get("sources"), copy.get("sources"))
            if copy["_ts"] >= match["_ts"]:
                match.update(copy)
            match["sources"] = merged_sources
            match["category"] = _normalize_france_category(match)
            match["is_new"] = False
        else:
            copy["is_new"] = True
            pool.append(copy)

    important_items = [x for x in pool if x.get("category") == "importante"]
    divers_items = [x for x in pool if x.get("category") == "fait_divers"]
    important_items.sort(key=lambda x: x["_ts"], reverse=True)
    divers_items.sort(key=lambda x: x["_ts"], reverse=True)

    selected = (
        important_items[:FRANCE_IMPORTANT_QUOTA]
        + divers_items[:FRANCE_FAITS_DIVERS_QUOTA]
    )
    selected.sort(key=lambda x: x["_ts"], reverse=True)
    return reindex_ids([{k: v for k, v in item.items() if not k.startswith("_")} for item in selected])


def validate_payload(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    """
    Exécute les tests qualité rapides avant d'écrire data.json.
    Retourne (errors, warnings). Une erreur critique empêche d'écraser data.json.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(payload, dict):
        return (["Le payload final n'est pas un objet JSON."], warnings)

    for key in ("daily_facts", "weekly_facts", "france_facts", "conflict_zones"):
        if not isinstance(payload.get(key), list):
            errors.append(f"Clé obligatoire manquante ou invalide : '{key}' doit être un tableau.")
    if errors:
        return (errors, warnings)

    daily = payload["daily_facts"]
    france = payload["france_facts"]
    conflicts = payload["conflict_zones"]

    # 1. Monde : non vide, quotas régionaux, dates ISO et analysis non vide
    if len(daily) == 0:
        errors.append("daily_facts est vide (refus d'écraser data.json).")
    region_counts: dict[str, int] = {r: 0 for r in REGION_QUOTAS}
    for idx, f in enumerate(daily, start=1):
        if not isinstance(f, dict):
            errors.append(f"daily_facts[{idx}] n'est pas un objet.")
            continue
        if not str(f.get("title") or "").strip():
            errors.append(f"daily_facts[{idx}] : title vide.")
        if not str(f.get("analysis") or "").strip():
            errors.append(f"daily_facts[{idx}] : analysis vide.")
        if parse_any_datetime_utc(f.get("published_at")) is None:
            errors.append(f"daily_facts[{idx}] : published_at invalide.")
        region = str(f.get("region") or "").strip()
        if region not in REGION_QUOTAS:
            errors.append(f"daily_facts[{idx}] : region invalide ({region!r}).")
        else:
            region_counts[region] += 1
        if _parse_valid_coords(f) is None:
            errors.append(f"daily_facts[{idx}] : coordonnées lat/lon invalides.")
    for region, count in region_counts.items():
        if count > REGION_QUOTAS[region]:
            errors.append(f"Quota régional dépassé pour {region} : {count}/{REGION_QUOTAS[region]}.")

    # 2. France : quotas respectés, summary non vide, règles sources & is_abroad
    n_imp = 0
    n_fd = 0
    for idx, f in enumerate(france, start=1):
        if not isinstance(f, dict):
            errors.append(f"france_facts[{idx}] n'est pas un objet.")
            continue
        cat = str(f.get("category") or "").strip()
        if cat == "importante":
            n_imp += 1
        elif cat == "fait_divers":
            n_fd += 1
        else:
            errors.append(f"france_facts[{idx}] : category invalide ({cat!r}).")

        if not str(f.get("title") or "").strip():
            errors.append(f"france_facts[{idx}] : title vide.")
        if not str(f.get("summary") or "").strip():
            errors.append(f"france_facts[{idx}] : summary vide.")
        if parse_any_datetime_utc(f.get("published_at")) is None:
            errors.append(f"france_facts[{idx}] : published_at invalide.")
        if cat == "importante" and _is_faits_divers_only_source(f.get("sources")) and not _has_security_priority(f):
            errors.append(
                f"france_facts[{idx}] : source réservée aux faits divers classée en 'importante' ({f.get('sources')})."
            )
        if _is_france_fact_abroad(f) and not _has_direct_france_link(f):
            errors.append(
                f"france_facts[{idx}] : fait étranger sans lien direct avec la France ({f.get('title')!r})."
            )

    if n_imp > FRANCE_IMPORTANT_QUOTA:
        errors.append(f"Quota France 'importante' dépassé : {n_imp}/{FRANCE_IMPORTANT_QUOTA}.")
    if n_fd > FRANCE_FAITS_DIVERS_QUOTA:
        errors.append(f"Quota France 'fait_divers' dépassé : {n_fd}/{FRANCE_FAITS_DIVERS_QUOTA}.")
    if n_imp < FRANCE_IMPORTANT_QUOTA or n_fd < FRANCE_FAITS_DIVERS_QUOTA:
        warnings.append(
            f"Quotas France incomplets : {n_imp}/{FRANCE_IMPORTANT_QUOTA} importantes, "
            f"{n_fd}/{FRANCE_FAITS_DIVERS_QUOTA} faits divers."
        )

    # 3. Conflits 2D : summary non vide, clés uniques et structure valide
    if len(conflicts) == 0:
        warnings.append("conflict_zones est vide.")
    seen_ckeys: set[str] = set()
    for idx, z in enumerate(conflicts, start=1):
        if not isinstance(z, dict):
            errors.append(f"conflict_zones[{idx}] n'est pas un objet.")
            continue
        country = str(z.get("country") or "").strip()
        summary = str(z.get("summary") or "").strip()
        ck = _conflict_key(z)
        if ck in seen_ckeys:
            errors.append(f"conflict_zones[{idx}] ({country}) : doublon détecté ({ck}).")
        seen_ckeys.add(ck)
        if not country:
            errors.append(f"conflict_zones[{idx}] : country vide.")
        if not summary:
            errors.append(f"conflict_zones[{idx}] ({country}) : summary vide.")
        elif len(summary) < 350:
            warnings.append(f"conflict_zones[{idx}] ({country}) : summary court ({len(summary)} car.).")
        rec_len = len(z.get("recent_timeline") or [])
        if rec_len < 5:
            warnings.append(
                f"conflict_zones[{idx}] ({country}) : {rec_len} événement(s) récent(s) sourcé(s) (0–5 autorisé)."
            )
        if not isinstance(z.get("zone_polygon"), dict):
            errors.append(f"conflict_zones[{idx}] ({country}) : zone_polygon invalide.")

    return (errors, warnings)


def write_json_atomically(path: str, payload: dict[str, Any]) -> None:
    """Valide la sérialisation JSON stricte puis écrit le fichier de façon atomique."""
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    reparsed = json.loads(serialized)

    errors, warnings = validate_payload(reparsed)
    for w in warnings:
        print(f"[TESTS WARN] {w}")
    if errors:
        print("[TESTS ÉCHEC] data.json existant conservé intact. Erreurs détectées :")
        for e in errors:
            print(f"  - {e}")
        raise SystemExit(1)

    tmp_path = f"{path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(serialized)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    print("[TESTS OK] JSON valide, daily_facts non vide, quotas France/Monde et summaries vérifiés.")


def load_existing_data() -> dict[str, Any]:
    """Charge l'ancien data.json s'il existe afin de servir de repli en cas d'erreur."""
    default_data: dict[str, Any] = {
        "daily_facts": [],
        "weekly_facts": [],
        "france_facts": [],
        "conflict_zones": [],
    }
    if not os.path.exists(DATA_PATH):
        return default_data
    try:
        with open(DATA_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                for key in ("daily_facts", "weekly_facts", "france_facts", "conflict_zones"):
                    if not isinstance(data.get(key), list):
                        data[key] = []
                return data
    except Exception:
        pass
    return default_data


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("La variable d'environnement GEMINI_API_KEY est manquante.")

    client = genai.Client(api_key=api_key)
    existing = load_existing_data()

    print("1/3 Collecte des flux RSS...")
    world_items = fetch_rss_items(WORLD_FEEDS, prefix="W", limit_per_feed=8)
    france_items = fetch_rss_items(FRANCE_FEEDS, prefix="F", limit_per_feed=6)

    world_rss_map = {item["rss_id"]: item for item in world_items}
    france_rss_map = {item["rss_id"]: item for item in france_items}

    france_national_items = [
        item for item in france_items
        if _normalize_text(item["source"]) not in FAITS_DIVERS_ONLY_SOURCES
    ]
    france_local_fd_items = [
        item for item in france_items
        if _normalize_text(item["source"]) in FAITS_DIVERS_ONLY_SOURCES
    ]

    print(f"2/3 Analyse géopolitique mondiale & France via {MODEL_NAME}...")
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    window_start = _format_month_fr(now_dt - timedelta(days=183))
    window_end = _format_month_fr(now_dt)

    # Suivi strict du succès de chaque appel pour ne jamais rafraîchir updated_at sur panne totale
    world_ok = False
    france_ok = False
    conflicts_ok = False

    # --- Appel 1 : Monde ---
    world_prompt_items = [
        {k: item[k] for k in ("rss_id", "source", "title", "summary")}
        for item in world_items[:48]
    ]
    world_prompt = f"""
Tu es un analyste géopolitique francophone.
À partir des dépêches suivantes (numérotées par "rss_id") :
{json.dumps(world_prompt_items, ensure_ascii=False)}

RÈGLE DE TRAÇABILITÉ STRICTE :
- Chaque fait de "daily_facts" DOIT indiquer "source_ids" : tableau des identifiants "rss_id" (ex: ["W3", "W7"]) réellement utilisés.
- NE renvoie PAS "url", "sources" ni "published_at" : Python les reconstruira automatiquement depuis les flux RSS officiels.

RÈGLE ANTI-DOUBLON STRICTE :
- Ne crée JAMAIS deux faits distincts pour le même événement ou la même annonce (par exemple, un embargo des États-Unis sur les puces IA vers la Chine doit être représenté par UN SEUL point à Washington, avec "target_location": "Pékin" pour l'arc, et PAS un deuxième point à Washington ou en Chine sur le même sujet).
- Regroupe les dépêches qui parlent du même événement dans "source_ids".

RÈGLE DE RÉGION STRICTE :
- Le champ "region" DOIT correspondre UNIQUEMENT à la localisation géographique du point d'origine ("location", "lat", "lon"), et JAMAIS à celle de la cible ("target_location") ou d'un autre pays mentionné.
- Exemple obligatoire : un fait situé à Washington (même s'il concerne la Chine ou l'Indopacifique) doit TOUJOURS avoir "region": "Amérique du Nord" (JAMAIS "Asie-Pacifique").

Retourne UNIQUEMENT un objet JSON valide avec deux clés :
1. "daily_facts" : tableau de faits majeurs en français avec cette RÉPARTITION GÉOGRAPHIQUE STRICTE :
   - Europe : 4 faits
   - Afrique : 4 faits
   - Amérique latine : 3 faits
   - Amérique du Nord : 3 faits
   - Moyen-Orient : 3 faits
   - Asie-Pacifique : 4 faits
   - Océanie : 0 ou 1 fait (UNIQUEMENT si son importance est >= 3/5)
   Chaque élément doit avoir :
   - "source_ids" : tableau non vide de "rss_id" (ex: ["W1", "W5"])
   - "title" (string)
   - "location" (ville ou détroit précis, string)
   - "region" : exactement une valeur parmi ["Europe", "Afrique", "Amérique latine", "Amérique du Nord", "Moyen-Orient", "Asie-Pacifique", "Océanie"]
   - "lat" (float), "lon" (float)
   - "domain" : exactement une valeur parmi ["Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"]
   - "score" : note d'importance de "1/5" à "5/5"
   - "analysis" (synthèse neutre de 2-3 phrases en français)
   - optionnel si relation bilatérale claire : "target_location" (capitale/ville cible), "target_lat" (float), "target_lon" (float).
2. "weekly_facts" : tableau de 3 à 5 tendances géopolitiques de la semaine. Chaque élément : "title", "tag" (ex: "Diplomatie · 4/5"), "analysis".
"""
    daily_facts = merge_world_facts_48h(existing.get("daily_facts", []), [])
    weekly_facts = existing.get("weekly_facts", [])
    try:
        world_res = call_gemini_json(client, world_prompt)
        if isinstance(world_res, dict):
            raw_daily = world_res.get("daily_facts") if isinstance(world_res.get("daily_facts"), list) else []
            hydrated_daily: list[dict[str, Any]] = []
            for rf in raw_daily:
                if isinstance(rf, dict):
                    hf = _hydrate_fact_from_rss(rf, world_rss_map)
                    if hf is not None:
                        hydrated_daily.append(hf)
            if hydrated_daily:
                daily_facts = merge_world_facts_48h(existing.get("daily_facts", []), hydrated_daily)
                world_ok = True
            if isinstance(world_res.get("weekly_facts"), list) and world_res["weekly_facts"]:
                clean_weekly = [
                    w for w in world_res["weekly_facts"]
                    if isinstance(w, dict) and str(w.get("title") or "").strip() and str(w.get("analysis") or "").strip()
                ]
                if clean_weekly:
                    weekly_facts = reindex_ids(clean_weekly)
                    world_ok = True
    except Exception as exc:
        print(f"[Gemini World] Erreur : {exc}")

    # --- Appel 2 : France ---
    fr_nat_prompt_items = [
        {k: item[k] for k in ("rss_id", "source", "title", "summary")}
        for item in france_national_items[:36]
    ]
    fr_loc_prompt_items = [
        {k: item[k] for k in ("rss_id", "source", "title", "summary")}
        for item in france_local_fd_items[:12]
    ]
    france_prompt = f"""
Tu es un journaliste francophone.
Voici DEUX listes distinctes de dépêches France (numérotées par "rss_id") :

LISTE A — Sources nationales (à utiliser pour les 8 infos "importante") :
{json.dumps(fr_nat_prompt_items, ensure_ascii=False)}

LISTE B — Sources locales Midi Libre et L'Indépendant (à utiliser EXCLUSIVEMENT pour les 4 "fait_divers") :
{json.dumps(fr_loc_prompt_items, ensure_ascii=False)}

RÈGLES STRICTES :
1. TRAÇABILITÉ : chaque objet DOIT indiquer "source_ids" (ex: ["F4"]). NE renvoie PAS "url", "sources" ni "published_at" : Python les reconstruira depuis les vrais flux RSS.
2. QUOTAS EXACTS : retourne EXACTEMENT 12 actualités au total :
   - EXACTEMENT 8 actualités avec "category": "importante" (tirées de la LISTE A uniquement).
   - EXACTEMENT 4 actualités avec "category": "fait_divers" (tirées en priorité de la LISTE B — Midi Libre et L'Indépendant ; complète avec un fait divers de la LISTE A seulement si la LISTE B n'en fournit pas 4).
3. RÈGLE DE CLASSEMENT :
   - "Midi Libre" et "L'Indépendant" servent EXCLUSIVEMENT aux "fait_divers", JAMAIS aux infos "importante".
   - Ne mets JAMAIS un événement de sécurité nationale, terrorisme ou attentat déjoué (ex: DGSI) dans "fait_divers" : ces sujets doivent venir de la LISTE A et être classés "importante".
4. ANTI-DOUBLON : regroupe les dépêches qui parlent du même événement dans "source_ids".
5. FILTRE GÉOGRAPHIQUE ÉTRANGER : EXCLUE totalement toute actualité internationale qui n'a AUCUN lien direct avec la France ou des ressortissants français. Si un fait est à l'étranger, mentionne explicitement ce lien dans "title" ou "summary".

Retourne UNIQUEMENT un tableau JSON de 12 objets. Chaque objet doit avoir :
- "source_ids" : tableau non vide de "rss_id"
- "category" : "importante" ou "fait_divers"
- "title" (string)
- "location" (ville ou pays si à l'étranger)
- "lat" (float), "lon" (float)
- "is_abroad" (bool : true si hors France métropolitaine / Corse)
- "summary" (2 phrases en français, jamais vide)
"""
    france_facts = merge_france_facts_24h(existing.get("france_facts", []), [])
    try:
        fr_res = call_gemini_json(client, france_prompt)
        if isinstance(fr_res, list) and fr_res:
            hydrated_fr: list[dict[str, Any]] = []
            for rf in fr_res:
                if isinstance(rf, dict):
                    hf = _hydrate_fact_from_rss(rf, france_rss_map)
                    if hf is not None:
                        hydrated_fr.append(hf)
            if hydrated_fr:
                france_facts = merge_france_facts_24h(existing.get("france_facts", []), hydrated_fr)
                france_ok = True
    except Exception as exc:
        print(f"[Gemini France] Erreur : {exc}")

    # --- Appel 3 : Conflits armés 2D ---
    print(f"3/3 Mise à jour des zones de conflit via {CONFLICT_MODEL_NAME} (sans google_search, repli {MODEL_NAME})...")
    conflict_prompt = f"""
Tu es un cartographe géopolitique. Nous sommes en {window_end}.
Voici les 48 dépêches mondiales du jour (numérotées par "rss_id") :
{json.dumps(world_prompt_items, ensure_ascii=False)}

Identifie entre 6 et 10 zones de conflits armés MAJEURS actuellement ACTIFS dans le monde (incluant à la fois ceux présents dans l'actualité récente ET les conflits de longue durée toujours en cours comme l'Ukraine, le Soudan, l'Est de la RDC, la Birmanie/Myanmar, etc.).

Pour chaque zone, fournis un champ "zone_polygon" au format GeoJSON Polygon représentant la FORME GÉOGRAPHIQUE RÉELLE du théâtre d'opérations (front, région insurgée, couloir de combat), PAS un simple carré ou rectangle de 4 points.
Contraintes strictes :
- Entre 8 et 16 sommets [longitude, latitude] formant une boucle fermée (premier point == dernier point).
- Respecter strictement la géographie réelle (ne pas couvrir tout un pays si le conflit est localisé).
- Utiliser des coordonnées décimales précises à 1 ou 2 décimales.

RÈGLE ANTI-HALLUCINATION SUR LES FAITS RÉCENTS :
- "timeline" : les 6 à 10 tournants historiques majeurs de toute l'histoire du conflit.
- "recent_timeline" : **0 à 5** événements récents ({window_start} à {window_end}) UNIQUEMENT s'ils correspondent à une vraie dépêche RSS ci-dessus. Chaque entrée DOIT inclure "source_id" égal au "rss_id" exact (ex: "W12"). Si aucune dépêche du jour ne concerne ce conflit, retourne "recent_timeline": [] (NE COMBLE JAMAIS le vide avec un fait inventé).

Retourne UNIQUEMENT un tableau JSON. Chaque objet doit contenir :
- "iso_n3" (string code ISO numérique 3 chiffres du pays principal, ex: "804", "180", "729")
- "country" (string en français)
- "zone_label" (string court en MAJUSCULES)
- "type" : exactement une valeur parmi ["international", "intra_national", "insurrection"]
- "intensity_rank" : entier interne de 1 à 5 (5 = conflit le plus intense) servant uniquement au tri
- "lat" (float centre), "lon" (float centre)
- "zone_polygon" : {{"type": "Polygon", "coordinates": [[[lon1, lat1], ..., [lon1, lat1]]]}}
- "belligerents" (string)
- "since" (année string)
- "status" (string court)
- "summary" (5 à 7 phrases complètes et détaillées en français, minimum 450 caractères : origines, acteurs, zones clés, bilan et situation actuelle)
- "wikipedia_url" (URL exacte de la page Wikipédia en français du CONFLIT, ex: "https://fr.wikipedia.org/wiki/Guerre_civile_en_Birmanie_(depuis_2021)")
- "source_ids" : tableau optionnel des "rss_id" liés à ce conflit (ex: ["W2", "W9"])
- "timeline" : tableau de max 10 objets {{"date": "Fév. 2022", "event": "Description courte du tournant majeur"}}
- "recent_timeline" : tableau de 0 à 5 objets {{"event": "Description courte en français", "source_id": "W12"}}
"""
    conflict_zones = merge_conflict_zones(existing.get("conflict_zones", []), [], now_iso)
    try:
        conf_res = call_conflict_model_with_fallback(client, conflict_prompt, "Gemini Conflits")
        sanitized = sanitize_conflict_zones(conf_res, world_rss_map, now_iso)
        if sanitized:
            conflict_zones = merge_conflict_zones(conflict_zones, sanitized, now_iso)
            conflicts_ok = True
            print(f"[Gemini Conflits] {len(conflict_zones)} zones actives après fusion.")
    except Exception as exc:
        print(f"[Gemini Conflits] Échec complet : {exc}")

    # Enrichissement ciblé (summary/timeline + événements récents 100 % sourcés via alias FR/EN)
    if conflict_zones:
        conflict_zones, enrich_ok = enrich_incomplete_conflicts(
            client, conflict_zones, world_items, world_rss_map
        )
        if enrich_ok:
            conflicts_ok = True
        # Écarte un éventuel conflit isolé resté avec un summary vide après enrichissement
        conflict_zones = [
            z for z in conflict_zones
            if str(z.get("summary") or "").strip()
        ]
        conflict_zones = reindex_ids(conflict_zones)
        for z in conflict_zones:
            print(
                f"  · {z.get('country')} [{z.get('iso_n3') or '—'}]: "
                f"summary={len(str(z.get('summary') or ''))} car., "
                f"timeline={len(z.get('timeline') or [])}, "
                f"recent={len(z.get('recent_timeline') or [])}"
            )

    # Ne jamais rafraîchir updated_at ni retourner succès si les 3 appels Gemini ont échoué
    if not (world_ok or france_ok or conflicts_ok):
        print(
            "[ÉCHEC] Aucun appel Gemini n'a réussi (Monde, France, Conflits). "
            "data.json existant conservé sans modifier updated_at."
        )
        raise SystemExit(1)

    n_imp = sum(1 for x in france_facts if x.get("category") == "importante")
    n_fd = sum(1 for x in france_facts if x.get("category") == "fait_divers")

    updated_at_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    payload = {
        "updated_at": updated_at_str,
        "daily_facts": daily_facts,
        "weekly_facts": weekly_facts,
        "france_facts": france_facts,
        "conflict_zones": conflict_zones,
    }

    write_json_atomically(DATA_PATH, payload)

    print(
        f"Terminé [world={world_ok}, france={france_ok}, conflicts={conflicts_ok}] : "
        f"{DATA_PATH} mis à jour ({len(daily_facts)} faits monde, {len(france_facts)} France "
        f"[{n_imp} importantes / {n_fd} faits divers], {len(conflict_zones)} conflits)."
    )


if __name__ == "__main__":
    main()
