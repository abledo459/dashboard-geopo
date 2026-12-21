import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any

import feedparser
from google import genai
from google.genai import types

DATA_PATH = os.environ.get("DATA_PATH", "data.json")
MODEL_NAME = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

WORLD_FEEDS = [
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("France 24", "https://www.france24.com/fr/monde/rss"),
    ("Le Monde International", "https://www.lemonde.fr/international/rss_full.xml"),
    ("The Guardian World", "https://www.theguardian.com/world/rss"),
    ("NY Times World", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml"),
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
]

FRANCE_FEEDS = [
    ("Le Monde Politique", "https://www.lemonde.fr/politique/rss_full.xml"),
    ("France 24 France", "https://www.france24.com/fr/france/rss"),
    ("Le Parisien", "https://feeds.leparisien.fr/leparisien/rss"),
    ("Midi Libre", "https://www.midilibre.fr/rss.xml"),
    ("L'Indépendant", "https://www.lindependant.fr/rss.xml"),
    ("L'Humanité", "https://www.humanite.fr/rss"),
    ("Le Figaro", "https://www.lefigaro.fr/rss/figaro_actualites.xml"),
    ("Sud Ouest", "https://www.sudouest.fr/rss.xml"),
]


def fetch_rss_items(feeds: list[tuple[str, str]], limit_per_feed: int = 8) -> list[dict[str, str]]:
    """Collecte les entrées récentes depuis une liste de flux RSS."""
    items: list[dict[str, str]] = []
    for source_name, url in feeds:
        try:
            parsed = feedparser.parse(url)
            for entry in parsed.entries[:limit_per_feed]:
                title = (getattr(entry, "title", "") or "").strip()
                link = (getattr(entry, "link", "") or "").strip()
                summary = re.sub(r"<[^>]+>", " ", (getattr(entry, "summary", "") or "")).strip()
                summary = re.sub(r"\s+", " ", summary)[:350]
                published = (getattr(entry, "published", "") or "").strip()
                if title:
                    items.append(
                        {
                            "source": source_name,
                            "title": title,
                            "url": link,
                            "summary": summary,
                            "published": published,
                        }
                    )
        except Exception as exc:
            print(f"[RSS] Erreur sur {source_name}: {exc}")
    return items


def extract_json_payload(text: str) -> Any:
    """Extrait proprement un JSON (objet ou tableau) même entouré de texte ou de backticks."""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Recherche d'un tableau JSON [...] ou d'un objet {...}
    for start_char, end_char in (("{", "}"), ("[", "]")):
        start_idx = cleaned.find(start_char)
        end_idx = cleaned.rfind(end_char)
        if start_idx != -1 and end_idx > start_idx:
            candidate = cleaned[start_idx : end_idx + 1]
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue

    raise ValueError(f"Impossible d'extraire un JSON valide de la réponse : {cleaned[:200]}")


def call_gemini_json(
    client: genai.Client,
    prompt: str,
    use_search: bool = False,
    max_retries: int = 3,
) -> Any:
    """Appelle Gemini en demandant une sortie JSON stricte, avec retry sur 503 et recherche web optionnelle."""
    config = (
        types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())])
        if use_search
        else None
    )
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=prompt,
                config=config,
            )
            return extract_json_payload(response.text or "")
        except Exception as exc:
            last_exc = exc
            err_msg = str(exc)
            # Retry uniquement sur les surcharges temporaires (503 / UNAVAILABLE)
            if ("503" in err_msg or "UNAVAILABLE" in err_msg) and attempt < max_retries:
                wait_s = 5 * (2 ** (attempt - 1))
                print(
                    f"[Gemini] 503 temporaire (tentative {attempt}/{max_retries}), "
                    f"nouvelle tentative dans {wait_s}s..."
                )
                time.sleep(wait_s)
                continue
            raise
    if last_exc:
        raise last_exc


def reindex_ids(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Réattribue des identifiants séquentiels à partir de 1."""
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if isinstance(item, dict):
            copy = dict(item)
            copy["id"] = idx
            out.append(copy)
    return out


def sanitize_conflict_zones(items: Any) -> list[dict[str, Any]]:
    """Valide et nettoie les zones de conflit GeoJSON retournées par Gemini."""
    if not isinstance(items, list):
        return []
    valid_types = {"international", "intra_national", "insurrection"}
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        country = str(item.get("country") or "").strip()
        if not country:
            continue
        c_type = str(item.get("type") or "insurrection").strip().lower()
        if c_type not in valid_types:
            c_type = "insurrection"

        lat = item.get("lat")
        lon = item.get("lon")
        try:
            lat_f = float(lat)
            lon_f = float(lon)
        except (TypeError, ValueError):
            continue

        poly = item.get("zone_polygon")
        valid_poly = None
        if isinstance(poly, dict) and poly.get("type") == "Polygon":
            coords = poly.get("coordinates")
            if (
                isinstance(coords, list)
                and len(coords) >= 1
                and isinstance(coords[0], list)
                and len(coords[0]) >= 4
            ):
                ring = coords[0]
                if ring[0] != ring[-1]:
                    ring.append(ring[0])
                valid_poly = {"type": "Polygon", "coordinates": [ring]}

        cleaned.append(
            {
                "id": idx,
                "iso_n3": str(item.get("iso_n3") or ""),
                "country": country,
                "zone_label": str(item.get("zone_label") or country).upper(),
                "type": c_type,
                "lat": round(lat_f, 3),
                "lon": round(lon_f, 3),
                "zone_polygon": valid_poly,
                "belligerents": str(item.get("belligerents") or ""),
                "since": str(item.get("since") or ""),
                "status": str(item.get("status") or "Actif"),
                "summary": str(item.get("summary") or ""),
                "source": str(item.get("source") or "Presse internationale"),
                "url": str(item.get("url") or ""),
            }
        )
    return cleaned


def load_existing_data() -> dict[str, Any]:
    """Charge l'ancien data.json s'il existe afin de servir de repli en cas d'erreur."""
    if not os.path.exists(DATA_PATH):
        return {
            "daily_facts": [],
            "weekly_facts": [],
            "france_facts": [],
            "conflict_zones": [],
        }
    try:
        with open(DATA_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {
        "daily_facts": [],
        "weekly_facts": [],
        "france_facts": [],
        "conflict_zones": [],
    }


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("La variable d'environnement GEMINI_API_KEY est manquante.")

    client = genai.Client(api_key=api_key)
    existing = load_existing_data()

    print("1/3 Collecte des flux RSS...")
    world_items = fetch_rss_items(WORLD_FEEDS, limit_per_feed=8)
    france_items = fetch_rss_items(FRANCE_FEEDS, limit_per_feed=6)

    print("2/3 Analyse géopolitique mondiale & France via Gemini...")
    now_iso = datetime.now(timezone.utc).isoformat()

    # --- Appel 1 : Monde ---
    world_prompt = f"""
Tu es un analyste géopolitique francophone.
À partir des dépêches suivantes (format JSON) :
{json.dumps(world_items[:30], ensure_ascii=False)}

Retourne UNIQUEMENT un objet JSON valide avec deux clés :
1. "daily_facts" : tableau de 10 à 14 faits majeurs en français. Chaque élément doit avoir :
   - "title" (string)
   - "location" (ville ou détroit précis, string)
   - "region" (ex: Europe, Moyen-Orient, Asie-Pacifique, Afrique, Amériques)
   - "lat" (float), "lon" (float)
   - "domain" : exactement une valeur parmi ["Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"]
   - "score" (ex: "4/5" ou "5/5")
   - "is_new" (bool)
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
        world_res = call_gemini_json(client, world_prompt, use_search=False)
        if isinstance(world_res, dict):
            if isinstance(world_res.get("daily_facts"), list) and world_res["daily_facts"]:
                daily_facts = reindex_ids(world_res["daily_facts"])
            if isinstance(world_res.get("weekly_facts"), list) and world_res["weekly_facts"]:
                weekly_facts = reindex_ids(world_res["weekly_facts"])
    except Exception as exc:
        print(f"[Gemini World] Erreur : {exc}")

    # --- Appel 2 : France ---
    france_prompt = f"""
Tu es un journaliste francophone.
À partir des dépêches France suivantes (JSON) :
{json.dumps(france_items[:28], ensure_ascii=False)}

Retourne UNIQUEMENT un tableau JSON de 8 à 12 actualités France pertinentes. Chaque élément doit avoir :
- "category" : "importante" ou "fait_divers"
- "title" (string)
- "location" (ville ou pays si à l'étranger)
- "lat" (float), "lon" (float)
- "is_abroad" (bool : true si hors France métropolitaine)
- "is_new" (bool)
- "published_at" (string ISO 8601, défaut "{now_iso}")
- "summary" (2 phrases en français)
- "sources" (string)
- "url" (string)
"""
    france_facts = existing.get("france_facts", [])
    try:
        fr_res = call_gemini_json(client, france_prompt, use_search=False)
        if isinstance(fr_res, list) and fr_res:
            france_facts = reindex_ids(fr_res)
    except Exception as exc:
        print(f"[Gemini France] Erreur : {exc}")

    # --- Appel 3 : Conflits armés 2D ---
    print("3/3 Mise à jour des zones de conflit (dépêches + recherche web active)...")
    conflict_prompt = f"""
Tu es un cartographe géopolitique.
Voici les 20 premières dépêches mondiales du jour :
{json.dumps(world_items[:20], ensure_ascii=False)}

Identifie entre 6 et 10 zones de conflits armés MAJEURS actuellement ACTIFS dans le monde (incluant à la fois ceux présents dans l'actualité récente ET les conflits de longue durée toujours en cours comme l'Ukraine, le Soudan, l'Est de la RDC, la Birmanie/Myanmar, etc.).

Pour chaque zone, fournis un champ "zone_polygon" au format GeoJSON Polygon représentant la FORME GÉOGRAPHIQUE RÉELLE du théâtre d'opérations (front, région insurgée, couloir de combat), PAS un simple carré ou rectangle de 4 points.
Contraintes strictes :
- Entre 8 et 16 sommets [longitude, latitude] formant une boucle fermée (premier point == dernier point).
- Respecter strictement la géographie réelle (ne pas couvrir tout un pays si le conflit est localisé).
- Utiliser des coordonnées décimales précises à 1 ou 2 décimales.

Retourne UNIQUEMENT un tableau JSON. Chaque objet doit contenir :
- "iso_n3" (string code ISO numérique 3 chiffres du pays principal)
- "country" (string en français)
- "zone_label" (string court en MAJUSCULES)
- "type" : exactement une valeur parmi ["international", "intra_national", "insurrection"]
- "lat" (float centre), "lon" (float centre)
- "zone_polygon" : {{"type": "Polygon", "coordinates": [[[lon1, lat1], ..., [lon1, lat1]]]}}
- "belligerents" (string)
- "since" (année string)
- "status" (string court)
- "summary" (1-2 phrases en français)
- "source" (string)
- "url" (string)
"""
    conflict_zones = existing.get("conflict_zones", [])
    try:
        conf_res = call_gemini_json(client, conflict_prompt, use_search=True)
        sanitized = sanitize_conflict_zones(conf_res)
        if sanitized:
            conflict_zones = sanitized
            print(f"[Gemini Conflits] {len(conflict_zones)} zones récupérées en direct (recherche web).")
    except Exception as exc:
        print(f"[Gemini Conflits] Erreur (use_search=True) : {exc}")
        try:
            conf_res = call_gemini_json(client, conflict_prompt, use_search=False)
            sanitized = sanitize_conflict_zones(conf_res)
            if sanitized:
                conflict_zones = sanitized
                print(f"[Gemini Conflits] {len(conflict_zones)} zones récupérées en repli.")
        except Exception as exc2:
            print(f"[Gemini Conflits] Échec repli : {exc2}")

    updated_at_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    payload = {
        "updated_at": updated_at_str,
        "daily_facts": daily_facts,
        "weekly_facts": weekly_facts,
        "france_facts": france_facts,
        "conflict_zones": conflict_zones,
    }

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(
        f"Terminé : {DATA_PATH} mis à jour "
        f"({len(daily_facts)} faits monde, {len(france_facts)} France, {len(conflict_zones)} conflits)."
    )


if __name__ == "__main__":
    main()
