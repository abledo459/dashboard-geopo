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

# Sources locales réservées EXCLUSIVEMENT aux faits divers
FAITS_DIVERS_ONLY_SOURCES = {"midi libre", "l'indépendant", "l'independant"}

# Mots-clés de sécurité nationale imposant toujours 'importante' (priorité absolue)
SECURITY_PRIORITY_KEYWORDS = {
    "dgsi", "attentat", "terrorisme", "terroriste",
    "état d'urgence", "etat d'urgence", "sécurité nationale", "securite nationale",
}

# Autres mots-clés imposant 'importante' (pour les sources nationales)
IMPORTANT_FRANCE_KEYWORDS = {
    "elysée", "elysee", "matignon", "assemblée nationale", "assemblee nationale",
    "sénat", "senat", "défense", "defense", "ministre", "président", "president",
    "gouvernement", "loi", "réforme", "reforme",
}

# Mots-clés attestant d'un lien direct avec la France pour un fait situé à l'étranger
FRANCE_ABROAD_LINK_KEYWORDS = (
    "france", "français", "française", "françaises", "francais", "francaise",
    "francaises", "hexagone", "paris", "élysée", "elysee", "matignon",
    "quai d'orsay", "quai d’orsay", "macron", "ambassade de france",
    "ambassadeur de france", "consulat de france", "ressortissant",
    "ressortissants", "armée française", "armee francaise",
    "diplomatie française", "diplomatie francaise",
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

# URLs Wikipédia FR de référence pour fiabiliser les liens et illustrations
CONFLICT_WIKI_FALLBACKS = {
    "ukraine": "https://fr.wikipedia.org/wiki/Guerre_russo-ukrainienne",
    "soudan": "https://fr.wikipedia.org/wiki/Guerre_civile_soudanaise_(depuis_2023)",
    "rd congo": "https://fr.wikipedia.org/wiki/Guerre_du_Kivu",
    "république démocratique du congo": "https://fr.wikipedia.org/wiki/Guerre_du_Kivu",
    "birmanie": "https://fr.wikipedia.org/wiki/Guerre_civile_en_Birmanie_(depuis_2021)",
    "myanmar": "https://fr.wikipedia.org/wiki/Guerre_civile_en_Birmanie_(depuis_2021)",
    "mali": "https://fr.wikipedia.org/wiki/Guerre_du_Mali",
    "libye": "https://fr.wikipedia.org/wiki/Deuxi%C3%A8me_guerre_civile_libyenne",
    "yémen": "https://fr.wikipedia.org/wiki/Guerre_civile_y%C3%A9m%C3%A9nite",
    "yemen": "https://fr.wikipedia.org/wiki/Guerre_civile_y%C3%A9m%C3%A9nite",
    "syrie": "https://fr.wikipedia.org/wiki/Guerre_civile_syrienne",
    "palestine": "https://fr.wikipedia.org/wiki/Conflit_isra%C3%A9lo-palestinien",
    "gaza": "https://fr.wikipedia.org/wiki/Guerre_entre_Isra%C3%ABl_et_le_Hamas_(depuis_2023)",
    "israël": "https://fr.wikipedia.org/wiki/Conflit_isra%C3%A9lo-palestinien",
    "liban": "https://fr.wikipedia.org/wiki/Conflit_entre_Isra%C3%ABl_et_le_Liban",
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

FR_MONTHS = [
    "Janv.", "Févr.", "Mars", "Avr.", "Mai", "Juin",
    "Juil.", "Août", "Sept.", "Oct.", "Nov.", "Déc.",
]


def _format_month_fr(dt: datetime) -> str:
    """Formate une date en mois abrégé français + année (ex: 'Déc. 2026')."""
    return f"{FR_MONTHS[dt.month - 1]} {dt.year}"


def _clean_timeline(raw_tl: Any, limit: int) -> list[dict[str, str]]:
    """Normalise une chronologie en liste de {'date', 'event'}."""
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


def parse_score(raw: Any) -> int:
    """Convertit un score ('4/5', 4, '3') en entier borné entre 1 et 5."""
    if isinstance(raw, (int, float)) and math.isfinite(raw):
        return max(1, min(5, int(round(raw))))
    match = re.search(r"([1-5])", str(raw or ""))
    return int(match.group(1)) if match else 3


def reindex_ids(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Réattribue des identifiants séquentiels propres (1, 2, 3...)."""
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if isinstance(item, dict):
            copy = dict(item)
            copy["id"] = idx
            out.append(copy)
    return out


def parse_iso_utc(raw: Any) -> datetime | None:
    """Parse une date ISO 8601 en datetime UTC."""
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _tokenize_keywords(text: str) -> set[str]:
    """Extrait les mots-clés significatifs (hors stopwords) en minuscules."""
    tokens = re.findall(r"[a-zà-öø-ÿ0-9]{3,}", str(text or "").lower())
    return {t for t in tokens if t not in STOPWORDS_FR}


def _are_same_location(fact_a: dict[str, Any], fact_b: dict[str, Any]) -> bool:
    """Vérifie si deux faits se situent au même endroit (~120 km max)."""
    loc_a = str(fact_a.get("location") or "").strip().lower()
    loc_b = str(fact_b.get("location") or "").strip().lower()
    if loc_a and loc_b and (loc_a == loc_b or loc_a in loc_b or loc_b in loc_a):
        return True
    try:
        lat_a = float(fact_a.get("lat"))
        lon_a = float(fact_a.get("lon"))
        lat_b = float(fact_b.get("lat"))
        lon_b = float(fact_b.get("lon"))
        return ((lat_a - lat_b) ** 2 + (lon_a - lon_b) ** 2) ** 0.5 < 1.1
    except (TypeError, ValueError):
        return False


def fetch_rss_items(feeds: dict[str, str], limit_per_feed: int = 8) -> list[dict[str, str]]:
    """Collecte les dépêches RSS depuis un dictionnaire source -> URL."""
    items: list[dict[str, str]] = []
    for source_name, url in feeds.items():
        try:
            parsed = feedparser.parse(url)
            for entry in parsed.entries[:limit_per_feed]:
                title = str(entry.get("title") or "").strip()
                link = str(entry.get("link") or "").strip()
                summary = re.sub(r"<[^>]+>", " ", str(entry.get("summary") or "")).strip()
                summary = re.sub(r"\s+", " ", summary)[:350]
                published = str(entry.get("published") or entry.get("updated") or "").strip()
                if title:
                    items.append({
                        "source": source_name,
                        "title": title,
                        "summary": summary,
                        "published": published,
                        "url": link,
                    })
        except Exception as exc:
            print(f"[RSS] Erreur sur {source_name}: {exc}")
    return items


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
    # Gemini 4 Hydrogen ignore les paramètres d'échantillonnage personnalisés (temperature)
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
    Appelle CONFLICT_MODEL_NAME (gemini-4-hydrogen) en respectant le délai anti-429,
    sans outil google_search, avec repli automatique sur MODEL_NAME (gemini-3.5-flash-lite).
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


def sanitize_conflict_zones(items: Any) -> list[dict[str, Any]]:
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
        if not country or not isinstance(poly, dict):
            continue

        timeline = _clean_timeline(item.get("timeline"), 10)
        recent_raw = item.get("recent_timeline")
        if not recent_raw:
            recent_raw = item.get("recent_events")
        recent_timeline = _clean_timeline(recent_raw, 5)

        wiki_url = str(item.get("wikipedia_url") or "").strip()
        country_key = country.lower()
        if not wiki_url or "wikipedia.org/wiki/" not in wiki_url or wiki_url.endswith(f"/{country}"):
            wiki_url = CONFLICT_WIKI_FALLBACKS.get(country_key, wiki_url)

        try:
            lat = float(item.get("lat") or 0.0)
            lon = float(item.get("lon") or 0.0)
            if not (math.isfinite(lat) and math.isfinite(lon)):
                lat, lon = 0.0, 0.0
        except (TypeError, ValueError):
            lat, lon = 0.0, 0.0

        cleaned.append({
            "iso_n3": str(item.get("iso_n3") or "").strip(),
            "country": country,
            "zone_label": str(item.get("zone_label") or country).strip().upper(),
            "type": ctype,
            "intensity_rank": parse_score(item.get("intensity_rank", 3)),
            "lat": lat,
            "lon": lon,
            "zone_polygon": poly,
            "belligerents": str(item.get("belligerents") or "").strip(),
            "since": str(item.get("since") or "").strip(),
            "status": str(item.get("status") or "Actif").strip(),
            "summary": str(item.get("summary") or "").strip(),
            "wikipedia_url": wiki_url,
            "timeline": timeline,
            "recent_timeline": recent_timeline,
            "source": str(item.get("source") or "").strip(),
            "url": str(item.get("url") or "").strip(),
        })
    return reindex_ids(cleaned)


def merge_conflict_zones(
    existing_zones: list[dict[str, Any]],
    new_zones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Fusionne les zones de conflit existantes et nouvelles, préserve les descriptions
    et chronologies les plus complètes, puis trie par intensity_rank décroissant.
    """
    def zone_key(z: dict[str, Any]) -> str:
        iso = str(z.get("iso_n3") or "").strip()
        country = str(z.get("country") or "").strip().lower()
        return f"{iso}|{country}" if iso else country

    pool: dict[str, dict[str, Any]] = {}
    for z in existing_zones:
        if isinstance(z, dict) and z.get("country"):
            pool[zone_key(z)] = dict(z)

    for z in new_zones:
        if not isinstance(z, dict) or not z.get("country"):
            continue
        k = zone_key(z)
        if k in pool:
            old = pool[k]
            merged = dict(old)
            merged.update(z)

            if len(z.get("timeline") or []) < len(old.get("timeline") or []) and old.get("timeline"):
                merged["timeline"] = old["timeline"]

            new_recent = z.get("recent_timeline") or []
            old_recent = old.get("recent_timeline") or []
            if len(new_recent) < len(old_recent) and len(new_recent) < 5 and old_recent:
                merged["recent_timeline"] = old_recent

            new_summary = str(z.get("summary") or "").strip()
            old_summary = str(old.get("summary") or "").strip()
            if len(new_summary) < len(old_summary) and len(new_summary) < 350:
                merged["summary"] = old_summary

            if not z.get("wikipedia_url") and old.get("wikipedia_url"):
                merged["wikipedia_url"] = old["wikipedia_url"]
            pool[k] = merged
        else:
            pool[k] = dict(z)

    result = list(pool.values())
    result.sort(
        key=lambda x: (parse_score(x.get("intensity_rank", 3)), x.get("country", "")),
        reverse=True,
    )
    return reindex_ids(result)


def enrich_incomplete_conflicts(
    client: genai.Client,
    zones: list[dict[str, Any]],
    world_items: list[dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """
    Passe dédiée légère (sans polygones GeoJSON ni google_search) pour compléter
    les zones dont la description (< 350 car.), timeline (< 6) ou recent_timeline (< 5)
    est incomplète. Lots de 5 pour limiter le nombre de requêtes.
    """
    now_dt = datetime.now(timezone.utc)
    six_months_ago_dt = now_dt - timedelta(days=183)
    window_start = _format_month_fr(six_months_ago_dt)
    window_end = _format_month_fr(now_dt)

    incomplete = [
        z for z in zones
        if len(str(z.get("summary") or "").strip()) < 350
        or len(z.get("recent_timeline") or []) < 5
        or len(z.get("timeline") or []) < 6
    ]
    if not incomplete:
        return zones

    print(f"[Gemini Conflits] Enrichissement ciblé de {len(incomplete)} zone(s)...")
    by_country = {str(z.get("country") or "").strip().lower(): z for z in zones}

    for i in range(0, len(incomplete), 5):
        batch = incomplete[i : i + 5]
        light_batch = []
        for z in batch:
            country_name = str(z.get("country") or "").strip()
            country_low = country_name.lower()
            related_rss: list[dict[str, str]] = []
            if world_items and country_low:
                for rss in world_items:
                    hay = f"{rss.get('title', '')} {rss.get('summary', '')}".lower()
                    if country_low in hay:
                        related_rss.append({
                            "title": rss.get("title", ""),
                            "published": rss.get("published", ""),
                            "source": rss.get("source", ""),
                        })
                        if len(related_rss) >= 5:
                            break
            light_batch.append({
                "country": country_name,
                "zone_label": z.get("zone_label"),
                "since": z.get("since"),
                "belligerents": z.get("belligerents"),
                "recent_rss": related_rss,
            })

        enrich_prompt = f"""
Tu es un analyste géopolitique francophone. Nous sommes en {window_end}.
Pour CHACUN des conflits suivants (utilise aussi les titres "recent_rss" s'ils sont présents) :
{json.dumps(light_batch, ensure_ascii=False)}

Retourne UNIQUEMENT un tableau JSON contenant pour chaque conflit :
- "country" : exactement le même nom que ci-dessus
- "summary" : 5 à 7 phrases complètes et détaillées en français (minimum 450 caractères) couvrant origines, acteurs, zones de combat, enjeux humanitaires/stratégiques et situation actuelle.
- "timeline" : entre 6 et 10 tournants historiques majeurs [{{"date": "Fév. 2022", "event": "Description"}}]
- "recent_timeline" : EXACTEMENT 5 événements marquants sur la période {window_start} à {window_end} (du plus ancien au plus récent) [{{"date": "{window_end}", "event": "Description"}}]
"""
        res = None
        try:
            res = call_conflict_model_with_fallback(client, enrich_prompt, "Enrich Conflits")
        except Exception as exc:
            print(f"[Enrich Conflits] Échec complet du lot : {exc}")

        if not isinstance(res, list):
            continue

        for item in res:
            if not isinstance(item, dict):
                continue
            key = str(item.get("country") or "").strip().lower()
            target = by_country.get(key)
            if not target:
                continue

            new_sum = str(item.get("summary") or "").strip()
            if len(new_sum) > len(str(target.get("summary") or "").strip()):
                target["summary"] = new_sum

            new_tl = _clean_timeline(item.get("timeline"), 10)
            if len(new_tl) > len(target.get("timeline") or []):
                target["timeline"] = new_tl

            new_rec = _clean_timeline(
                item.get("recent_timeline") or item.get("recent_events"), 5
            )
            if len(new_rec) >= len(target.get("recent_timeline") or []) and new_rec:
                target["recent_timeline"] = new_rec

    return reindex_ids(zones)


def is_same_topic(fact_a: dict[str, Any], fact_b: dict[str, Any]) -> bool:
    """Détermine si deux dépêches traitent du même événement (même à deux endroits différents)."""
    title_a = _tokenize_keywords(str(fact_a.get("title") or ""))
    title_b = _tokenize_keywords(str(fact_b.get("title") or ""))
    if not title_a or not title_b:
        return False

    common_title = title_a & title_b
    min_title = min(len(title_a), len(title_b))
    union_title = title_a | title_b
    if len(common_title) >= 3 and (len(common_title) / max(1, min_title)) >= 0.45:
        return True
    if len(union_title) > 0 and (len(common_title) / len(union_title)) >= 0.35:
        return True

    full_a = _tokenize_keywords(
        f"{fact_a.get('title', '')} {fact_a.get('analysis', fact_a.get('summary', ''))}"
    )
    full_b = _tokenize_keywords(
        f"{fact_b.get('title', '')} {fact_b.get('analysis', fact_b.get('summary', ''))}"
    )
    common_full = full_a & full_b
    union_full = full_a | full_b
    if len(common_full) >= 6 and len(union_full) > 0 and (len(common_full) / len(union_full)) >= 0.30:
        return True

    same_domain = str(fact_a.get("domain") or "") == str(fact_b.get("domain") or "")
    if _are_same_location(fact_a, fact_b) and same_domain:
        if len(common_title) >= 2 and (len(common_title) / max(1, min_title)) >= 0.30:
            return True
        if len(common_full) >= 4:
            return True

    return False


def _merge_sources(src_a: Any, src_b: Any) -> str:
    """Fusionne proprement les noms de sources sans doublons."""
    parts: list[str] = []
    for raw in (src_a, src_b):
        for p in str(raw or "").split(","):
            name = p.strip()
            if name and name.lower() not in {x.lower() for x in parts}:
                parts.append(name)
    return ", ".join(parts)


def _normalize_world_region(fact: dict[str, Any]) -> str:
    """
    Corrige la région d'un fait Monde à partir de sa localisation d'origine (location, lat, lon),
    jamais depuis la cible (target_location) ou un pays mentionné dans le titre.
    """
    raw_region = str(fact.get("region") or "").strip()
    loc = str(fact.get("location") or "").strip().lower()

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
        if any(re.search(rf"\b{re.escape(kw)}\b", loc) for kw in keywords):
            if region_name == "Moyen-Orient" and raw_region == "Afrique" and "caire" in loc:
                return raw_region
            return region_name

    try:
        lat = float(fact.get("lat"))
        lon = float(fact.get("lon"))
    except (TypeError, ValueError):
        return raw_region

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
        if not isinstance(fact, dict):
            continue
        if not str(fact.get("title") or "").strip() or not str(fact.get("analysis") or "").strip():
            continue
        dt = parse_iso_utc(fact.get("published_at"))
        age_hours = (now - dt).total_seconds() / 3600 if dt else 0.0
        if age_hours > 48.0:
            continue
        copy = dict(fact)
        copy["region"] = _normalize_world_region(copy)
        copy["is_new"] = False
        copy["_score_num"] = parse_score(copy.get("score"))
        copy["_ts"] = dt.timestamp() if dt else now.timestamp()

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
        if not isinstance(fact, dict):
            continue
        if not str(fact.get("title") or "").strip() or not str(fact.get("analysis") or "").strip():
            print(f"[Monde Garde-fou] Ignoré (titre ou analysis vide) : {fact.get('title')!r}")
            continue
        dt = parse_iso_utc(fact.get("published_at"))
        age_hours = (now - dt).total_seconds() / 3600 if dt else 0.0
        if age_hours > 48.0:
            continue
        copy = dict(fact)
        copy["region"] = _normalize_world_region(copy)
        copy["_score_num"] = parse_score(copy.get("score"))
        copy["_ts"] = dt.timestamp() if dt else now.timestamp()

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
    """Détecte si un fait France se situe hors de France métropolitaine."""
    if fact.get("is_abroad") is True:
        return True
    try:
        lat = float(fact.get("lat"))
        lon = float(fact.get("lon"))
        return lat < 41.2 or lat > 51.3 or lon < -5.3 or lon > 9.7
    except (TypeError, ValueError):
        return False


def _has_direct_france_link(fact: dict[str, Any]) -> bool:
    """
    Vérifie qu'un fait situé à l'étranger mentionne explicitement un lien direct
    avec la France (france, français, quai d'orsay, paris, outre-mer, etc.).
    """
    text = f"{fact.get('title', '')} {fact.get('summary', '')} {fact.get('location', '')}".lower()
    return any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in FRANCE_ABROAD_LINK_KEYWORDS)


def _is_faits_divers_only_source(sources_raw: Any) -> bool:
    """Retourne True si toutes les sources proviennent uniquement de Midi Libre / L'Indépendant."""
    source_parts = [p.strip() for p in str(sources_raw or "").lower().split(",") if p.strip()]
    return bool(source_parts) and all(s in FAITS_DIVERS_ONLY_SOURCES for s in source_parts)


def _has_security_priority(fact: dict[str, Any]) -> bool:
    """Retourne True si le fait relève de la sécurité nationale / terrorisme / DGSI."""
    text = f"{fact.get('title', '')} {fact.get('summary', '')}".lower()
    return any(kw in text for kw in SECURITY_PRIORITY_KEYWORDS)


def _normalize_france_category(fact: dict[str, Any]) -> str:
    """
    Applique les règles strictes de classement France :
    - Attentat déjoué / DGSI / terrorisme / sécurité nationale -> toujours 'importante'
    - L'Indépendant / Midi Libre -> exclusivement 'fait_divers'
    - Autres mots-clés politiques/institutionnels -> 'importante'
    """
    if _has_security_priority(fact):
        return "importante"

    if _is_faits_divers_only_source(fact.get("sources")):
        return "fait_divers"

    text = f"{fact.get('title', '')} {fact.get('summary', '')}".lower()
    if any(kw in text for kw in IMPORTANT_FRANCE_KEYWORDS):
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
        dt = parse_iso_utc(fact.get("published_at"))
        age_hours = (now - dt).total_seconds() / 3600 if dt else 0.0
        if age_hours > 24.0:
            return None

        copy = dict(fact)
        abroad = _is_france_fact_abroad(copy)
        if abroad and not _has_direct_france_link(copy):
            print(f"[France Garde-fou] Exclu (étranger sans lien France) : {title}")
            return None

        copy["is_abroad"] = abroad
        copy["category"] = _normalize_france_category(copy)
        if force_not_new:
            copy["is_new"] = False
        copy["_ts"] = dt.timestamp() if dt else now.timestamp()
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

    # 1. Monde : non vide, quotas régionaux et analysis non vide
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
        region = str(f.get("region") or "").strip()
        if region not in REGION_QUOTAS:
            errors.append(f"daily_facts[{idx}] : region invalide ({region!r}).")
        else:
            region_counts[region] += 1
        try:
            lat = float(f.get("lat"))
            lon = float(f.get("lon"))
            if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                errors.append(f"daily_facts[{idx}] : coordonnées hors limites.")
        except (TypeError, ValueError):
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

    # 3. Conflits 2D : summary non vide et structure minimale valide
    if len(conflicts) == 0:
        warnings.append("conflict_zones est vide.")
    for idx, z in enumerate(conflicts, start=1):
        if not isinstance(z, dict):
            errors.append(f"conflict_zones[{idx}] n'est pas un objet.")
            continue
        country = str(z.get("country") or "").strip()
        summary = str(z.get("summary") or "").strip()
        if not country:
            errors.append(f"conflict_zones[{idx}] : country vide.")
        if not summary:
            errors.append(f"conflict_zones[{idx}] ({country}) : summary vide.")
        elif len(summary) < 350:
            warnings.append(f"conflict_zones[{idx}] ({country}) : summary court ({len(summary)} car.).")
        if len(z.get("recent_timeline") or []) < 5:
            warnings.append(
                f"conflict_zones[{idx}] ({country}) : recent_timeline incomplète "
                f"({len(z.get('recent_timeline') or [])}/5)."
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
    world_items = fetch_rss_items(WORLD_FEEDS, limit_per_feed=8)
    france_items = fetch_rss_items(FRANCE_FEEDS, limit_per_feed=6)

    france_national_items = [
        item for item in france_items
        if item["source"].strip().lower() not in FAITS_DIVERS_ONLY_SOURCES
    ]
    france_local_fd_items = [
        item for item in france_items
        if item["source"].strip().lower() in FAITS_DIVERS_ONLY_SOURCES
    ]

    print(f"2/3 Analyse géopolitique mondiale & France via {MODEL_NAME}...")
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    window_start = _format_month_fr(now_dt - timedelta(days=183))
    window_end = _format_month_fr(now_dt)

    # --- Appel 1 : Monde ---
    world_prompt = f"""
Tu es un analyste géopolitique francophone.
À partir des dépêches suivantes (format JSON) :
{json.dumps(world_items[:50], ensure_ascii=False)}

RÈGLE ANTI-DOUBLON STRICTE :
- Ne crée JAMAIS deux faits distincts pour le même événement ou la même annonce (par exemple, un embargo des États-Unis sur les puces IA vers la Chine doit être représenté par UN SEUL point à Washington, avec "target_location": "Pékin" pour l'arc, et PAS un deuxième point à Washington ou en Chine sur le même sujet).
- Regroupe les dépêches qui parlent du même événement en un seul fait complet et cite les différentes sources dans "sources".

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
   - "title" (string)
   - "location" (ville ou détroit précis, string)
   - "region" : exactement une valeur parmi ["Europe", "Afrique", "Amérique latine", "Amérique du Nord", "Moyen-Orient", "Asie-Pacifique", "Océanie"]
   - "lat" (float), "lon" (float)
   - "domain" : exactement une valeur parmi ["Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"]
   - "score" : note d'importance de "1/5" à "5/5"
   - "is_new" (bool : true par défaut, le script Python recalculera selon l'historique)
   - "published_at" (string ISO 8601, défaut "{now_iso}")
   - "analysis" (synthèse neutre de 2-3 phrases en français)
   - "sources" (string)
   - "url" (string)
   - optionnel si le fait implique une relation bilatérale claire : "target_location" (capitale/ville cible), "target_lat" (float), "target_lon" (float).
2. "weekly_facts" : tableau de 3 à 5 tendances géopolitiques de la semaine. Chaque élément : "title", "tag" (ex: "Diplomatie · 4/5"), "analysis".
"""
    daily_facts = existing.get("daily_facts", [])
    weekly_facts = existing.get("weekly_facts", [])
    try:
        world_res = call_gemini_json(client, world_prompt)
        if isinstance(world_res, dict):
            new_daily = world_res.get("daily_facts") if isinstance(world_res.get("daily_facts"), list) else []
            daily_facts = merge_world_facts_48h(existing.get("daily_facts", []), new_daily)
            if isinstance(world_res.get("weekly_facts"), list) and world_res["weekly_facts"]:
                weekly_facts = reindex_ids(world_res["weekly_facts"])
    except Exception as exc:
        print(f"[Gemini World] Erreur : {exc}")

    # --- Appel 2 : France ---
    france_prompt = f"""
Tu es un journaliste francophone.
Voici DEUX listes distinctes de dépêches France (format JSON) :

LISTE A — Sources nationales (à utiliser pour les 8 infos "importante") :
{json.dumps(france_national_items[:36], ensure_ascii=False)}

LISTE B — Sources locales Midi Libre et L'Indépendant (à utiliser EXCLUSIVEMENT pour les 4 "fait_divers") :
{json.dumps(france_local_fd_items[:12], ensure_ascii=False)}

RÈGLES STRICTES :
1. QUOTAS EXACTS : retourne EXACTEMENT 12 actualités au total :
   - EXACTEMENT 8 actualités avec "category": "importante" (tirées de la LISTE A uniquement).
   - EXACTEMENT 4 actualités avec "category": "fait_divers" (tirées en priorité de la LISTE B — Midi Libre et L'Indépendant ; complète avec un fait divers de la LISTE A seulement si la LISTE B n'en fournit pas 4).
2. RÈGLE DE CLASSEMENT :
   - "Midi Libre" et "L'Indépendant" servent EXCLUSIVEMENT aux "fait_divers", JAMAIS aux infos "importante".
   - Ne mets JAMAIS un événement de sécurité nationale, terrorisme ou attentat déjoué (ex: DGSI) dans "fait_divers" : ces sujets doivent venir de la LISTE A et être classés "importante".
3. ANTI-DOUBLON : regroupe les dépêches qui parlent du même événement en une seule actualité.
4. FILTRE GÉOGRAPHIQUE ÉTRANGER : EXCLUE totalement toute actualité internationale qui n'a AUCUN lien direct avec la France ou des ressortissants français. Si un fait est à l'étranger, mentionne explicitement ce lien dans "title" ou "summary".

Retourne UNIQUEMENT un tableau JSON de 12 objets. Chaque objet doit avoir :
- "category" : "importante" ou "fait_divers"
- "title" (string)
- "location" (ville ou pays si à l'étranger)
- "lat" (float), "lon" (float)
- "is_abroad" (bool : true si hors France métropolitaine)
- "is_new" (bool : le script Python recalculera selon l'historique)
- "published_at" (string ISO 8601, défaut "{now_iso}")
- "summary" (2 phrases en français, jamais vide)
- "sources" (string)
- "url" (string)
"""
    france_facts = existing.get("france_facts", [])
    try:
        fr_res = call_gemini_json(client, france_prompt)
        if isinstance(fr_res, list) and fr_res:
            france_facts = merge_france_facts_24h(existing.get("france_facts", []), fr_res)
    except Exception as exc:
        print(f"[Gemini France] Erreur : {exc}")

    # --- Appel 3 : Conflits armés 2D (JSON direct sans google_search pour éviter les 429) ---
    print(f"3/3 Mise à jour des zones de conflit via {CONFLICT_MODEL_NAME} (sans google_search, repli {MODEL_NAME})...")
    conflict_prompt = f"""
Tu es un cartographe géopolitique. Nous sommes en {window_end}.
Voici les 48 dépêches mondiales du jour :
{json.dumps(world_items[:48], ensure_ascii=False)}

Identifie entre 6 et 10 zones de conflits armés MAJEURS actuellement ACTIFS dans le monde (incluant à la fois ceux présents dans l'actualité récente ET les conflits de longue durée toujours en cours comme l'Ukraine, le Soudan, l'Est de la RDC, la Birmanie/Myanmar, etc.).

Pour chaque zone, fournis un champ "zone_polygon" au format GeoJSON Polygon représentant la FORME GÉOGRAPHIQUE RÉELLE du théâtre d'opérations (front, région insurgée, couloir de combat), PAS un simple carré ou rectangle de 4 points.
Contraintes strictes :
- Entre 8 et 16 sommets [longitude, latitude] formant une boucle fermée (premier point == dernier point).
- Respecter strictement la géographie réelle (ne pas couvrir tout un pays si le conflit est localisé).
- Utiliser des coordonnées décimales précises à 1 ou 2 décimales.
Pour chaque zone, fournis aussi DEUX chronologies distinctes :
1. "timeline" : les **10 tournants historiques majeurs** de toute l'histoire du conflit (déclenchement, offensives majeures, accords, bascules stratégiques), et PAS simplement les derniers événements récents. Pour tout conflit long (ex: Birmanie/Myanmar depuis 2021, Mali, Libye, Ukraine, Soudan, RDC), fournis OBLIGATOIREMENT entre 6 et 10 points (jamais 0 ou 3).
2. "recent_timeline" : EXACTEMENT 5 événements les plus marquants survenus entre {window_start} et {window_end} (classés du plus ancien au plus récent), en t'appuyant sur les dépêches RSS ci-dessus pour les faits les plus récents.

Retourne UNIQUEMENT un tableau JSON. Chaque objet doit contenir :
- "iso_n3" (string code ISO numérique 3 chiffres du pays principal)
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
- "wikipedia_url" (URL exacte de la page Wikipédia en français du CONFLIT, et pas simplement du pays, ex: "https://fr.wikipedia.org/wiki/Guerre_civile_en_Birmanie_(depuis_2021)")
- "timeline" : tableau de max 10 objets {{"date": "Fév. 2022", "event": "Description courte du tournant majeur"}}
- "recent_timeline" : tableau de 5 objets {{"date": "{window_end}", "event": "Description courte du fait marquant entre {window_start} et {window_end}"}}
- "source" (string)
- "url" (string)
"""
    conflict_zones = existing.get("conflict_zones", [])
    try:
        conf_res = call_conflict_model_with_fallback(client, conflict_prompt, "Gemini Conflits")
        sanitized = sanitize_conflict_zones(conf_res)
        if sanitized:
            conflict_zones = merge_conflict_zones(conflict_zones, sanitized)
            print(f"[Gemini Conflits] {len(conflict_zones)} zones actives après fusion.")
    except Exception as exc:
        print(f"[Gemini Conflits] Échec complet : {exc}")

    # Enrichissement ciblé des descriptions courtes ou chronologies incomplètes
    if conflict_zones:
        conflict_zones = enrich_incomplete_conflicts(client, conflict_zones, world_items)
        for z in conflict_zones:
            print(
                f"  · {z.get('country')}: summary={len(str(z.get('summary') or ''))} car., "
                f"timeline={len(z.get('timeline') or [])}, recent={len(z.get('recent_timeline') or [])}"
            )

    daily_facts = daily_facts if isinstance(daily_facts, list) else []
    weekly_facts = weekly_facts if isinstance(weekly_facts, list) else []
    france_facts = france_facts if isinstance(france_facts, list) else []
    conflict_zones = conflict_zones if isinstance(conflict_zones, list) else []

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
        f"Terminé : {DATA_PATH} mis à jour "
        f"({len(daily_facts)} faits monde, {len(france_facts)} France "
        f"[{n_imp} importantes / {n_fd} faits divers], {len(conflict_zones)} conflits)."
    )


if __name__ == "__main__":
    main()
