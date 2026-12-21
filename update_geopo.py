import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Dépendances : pip install feedparser google-genai
import feedparser
from google import genai
from google.genai import types

DATA_PATH = Path("data.json")
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

WORLD_FEEDS = {
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "France 24": "https://www.france24.com/fr/rss",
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
    "L'Humanité": "https://www.humanite.fr/rss/actu.xml",
    "Le Figaro": "https://www.lefigaro.fr/rss/figaro_actualites.xml",
    "Sud Ouest": "https://www.sudouest.fr/rss.xml",
}

VALID_DOMAINS = {"Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"}
VALID_CONFLICT_TYPES = {"international", "intra_national", "insurrection"}


def fetch_rss_items(feeds: dict[str, str], limit_per_feed: int = 8) -> list[dict[str, str]]:
    """Collecte les dernières dépêches RSS."""
    items: list[dict[str, str]] = []
    for source_name, url in feeds.items():
        try:
            parsed = feedparser.parse(url)
            for entry in parsed.entries[:limit_per_feed]:
                title = (entry.get("title") or "").strip()
                link = (entry.get("link") or "").strip()
                summary = re.sub(r"<[^>]+>", "", entry.get("summary") or "").strip()
                published = entry.get("published") or entry.get("updated") or ""
                if title:
                    items.append({
                        "source": source_name,
                        "title": title,
                        "summary": summary[:400],
                        "url": link,
                        "published": published,
                    })
        except Exception as exc:
            print(f"[RSS] Erreur sur {source_name}: {exc}")
    return items


def extract_json_payload(text: str) -> Any:
    """Extrait proprement un bloc JSON depuis la réponse texte de Gemini."""
    cleaned = text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
        return json.loads(cleaned)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Repli si Gemini ajoute du texte explicatif autour du JSON (ex. avec google_search)
        obj_start, obj_end = cleaned.find("{"), cleaned.rfind("}")
        arr_start, arr_end = cleaned.find("["), cleaned.rfind("]")
        candidates = []
        if arr_start != -1 and arr_end > arr_start:
            candidates.append((arr_start, cleaned[arr_start : arr_end + 1]))
        if obj_start != -1 and obj_end > obj_start:
            candidates.append((obj_start, cleaned[obj_start : obj_end + 1]))
        candidates.sort(key=lambda x: x[0])
        for _, snippet in candidates:
            try:
                return json.loads(snippet)
            except json.JSONDecodeError:
                continue
        raise


def reindex_ids(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Réindexe proprement les identifiants à partir de 1."""
    return [{**item, "id": idx} for idx, item in enumerate(items, start=1) if isinstance(item, dict)]


def sanitize_conflict_zones(
    items: list[dict[str, Any]],
    fallback_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Valide et normalise les zones de conflit et leurs polygones GeoJSON."""
    valid: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        ctype = item.get("type")
        if ctype not in VALID_CONFLICT_TYPES:
            ctype = "insurrection"

        lat = item.get("lat")
        lon = item.get("lon")
        poly = item.get("zone_polygon")

        is_valid_poly = (
            isinstance(poly, dict)
            and poly.get("type") in {"Polygon", "MultiPolygon"}
            and isinstance(poly.get("coordinates"), list)
            and len(poly["coordinates"]) > 0
        )

        # Vérifie qu'un Polygon simple a au moins 5 points (boucle fermée)
        if is_valid_poly and poly["type"] == "Polygon":
            ring = poly["coordinates"][0]
            if not (isinstance(ring, list) and len(ring) >= 5):
                is_valid_poly = False
            elif ring[0] != ring[-1]:
                ring.append(ring[0])

        if not is_valid_poly:
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                poly = {
                    "type": "Polygon",
                    "coordinates": [[
                        [round(lon - 3.5, 2), round(lat - 2.5, 2)],
                        [round(lon - 3.5, 2), round(lat + 2.5, 2)],
                        [round(lon + 3.5, 2), round(lat + 2.5, 2)],
                        [round(lon + 3.5, 2), round(lat - 2.5, 2)],
                        [round(lon - 3.5, 2), round(lat - 2.5, 2)],
                    ]],
                }
            else:
                poly = None

        valid.append({
            "id": idx,
            "iso_n3": str(item.get("iso_n3", "")).zfill(3) if item.get("iso_n3") else "",
            "country": str(item.get("country", "")).strip(),
            "zone_label": str(item.get("zone_label") or item.get("country") or "").strip().upper(),
            "type": ctype,
            "lat": float(lat) if isinstance(lat, (int, float)) else None,
            "lon": float(lon) if isinstance(lon, (int, float)) else None,
            "zone_polygon": poly,
            "belligerents": str(item.get("belligerents", "")).strip(),
            "since": str(item.get("since", "")).strip(),
            "status": str(item.get("status", "Actif")).strip(),
            "summary": str(item.get("summary", "")).strip(),
            "source": str(item.get("source", "")).strip(),
            "url": str(item.get("url", "")).strip(),
        })
    return valid if valid else reindex_ids(fallback_items)


def load_existing_data() -> dict[str, Any]:
    """Charge l'ancien data.json s'il existe pour servir de repli."""
    if DATA_PATH.exists():
        try:
            return json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "daily_facts": [],
        "weekly_facts": [],
        "france_facts": [],
        "conflict_zones": [],
    }


def call_gemini_json(client: genai.Client, prompt: str, use_search: bool = False) -> Any:
    """Appelle Gemini en demandant une sortie JSON stricte, avec recherche web optionnelle."""
    config = (
        types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())])
        if use_search
        else None
    )
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config=config,
    )
    return extract_json_payload(response.text or "")


def main() -> None:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Variable d'environnement GEMINI_API_KEY manquante.")

    client = genai.Client(api_key=api_key)
    existing = load_existing_data()
    now_iso = datetime.now(timezone.utc).isoformat()
    now_label = datetime.now(timezone.utc).strftime("%d/%m/%Y à %H:%M UTC")

    print("1/3 Collecte des flux RSS...")
    world_news = fetch_rss_items(WORLD_FEEDS)
    france_news = fetch_rss_items(FRANCE_FEEDS)

    # --- Appel 1 : Faits mondiaux & semaine ---
    print("2/3 Analyse géopolitique mondiale & France via Gemini...")
    world_prompt = f"""
Tu es analyste géopolitique. À partir de ces dépêches RSS (en JSON), sélectionne les 8 à 12 faits internationaux les plus importants et génère un JSON strict avec deux clés : "daily_facts" et "weekly_facts".

Dépêches :
{json.dumps(world_news, ensure_ascii=False)}

Schéma attendu :
{{
  "daily_facts": [
    {{
      "id": 1,
      "title": "Titre concis en français",
      "location": "Ville ou détroit précis",
      "region": "Europe | Moyen-Orient | Asie | Afrique | Amérique du Nord | Amérique du Sud | Océanie",
      "lat": 48.85,
      "lon": 2.35,
      "domain": "Securite | Diplomatie | Commerce/Tech | Energie | Climat",
      "score": "1/5 à 5/5",
      "is_new": true,
      "published_at": "{now_iso}",
      "analysis": "Analyse factuelle de 2-3 phrases.",
      "targets": [
        {{"location": "Capitale ou ville cible liée", "lat": 52.52, "lon": 13.40}}
      ],
      "sources": "Source(s)",
      "url": "URL d'origine"
    }}
  ],
  "weekly_facts": [
    {{
      "id": 1,
      "title": "Tendance de la semaine",
      "tag": "Domaine · 4/5",
      "analysis": "Synthèse en 2 phrases."
    }}
  ]
}}
Réponds UNIQUEMENT en JSON valide.
"""
    daily_facts = existing.get("daily_facts", [])
    weekly_facts = existing.get("weekly_facts", [])
    try:
        world_data = call_gemini_json(client, world_prompt)
        if isinstance(world_data.get("daily_facts"), list) and world_data["daily_facts"]:
            daily_facts = [
                {
                    **f,
                    "domain": f.get("domain") if f.get("domain") in VALID_DOMAINS else "Diplomatie",
                }
                for f in world_data["daily_facts"]
                if isinstance(f, dict)
            ]
            daily_facts = reindex_ids(daily_facts)
        if isinstance(world_data.get("weekly_facts"), list) and world_data["weekly_facts"]:
            weekly_facts = reindex_ids(world_data["weekly_facts"])
    except Exception as exc:
        print(f"[Gemini World] Erreur : {exc}")

    # --- Appel 2 : Focus France ---
    france_prompt = f"""
À partir de ces dépêches RSS sur la France, sélectionne 5 à 8 actualités françaises (mix de "importante" et "fait_divers") et renvoie UNIQUEMENT un tableau JSON :
[
  {{
    "id": 1,
    "category": "importante | fait_divers",
    "title": "Titre en français",
    "location": "Ville",
    "lat": 48.8566,
    "lon": 2.3522,
    "is_abroad": false,
    "is_new": true,
    "published_at": "{now_iso}",
    "summary": "Résumé factuel en 2 phrases.",
    "sources": "Source",
    "url": "URL d'origine"
  }}
]

Dépêches :
{json.dumps(france_news, ensure_ascii=False)}
"""
    france_facts = existing.get("france_facts", [])
    try:
        fr_data = call_gemini_json(client, france_prompt)
        if isinstance(fr_data, list) and fr_data:
            france_facts = reindex_ids(fr_data)
    except Exception as exc:
        print(f"[Gemini France] Erreur : {exc}")

    # --- Appel 3 : Zones de conflit 2D (polygones GeoJSON précis multi-sommets + recherche web) ---
    print("3/3 Mise à jour des zones de conflit (dépêches + recherche web active)...")
    conflict_prompt = f"""
Tu es cartographe géopolitique. Liste les principaux conflits armés ACTUELLEMENT actifs dans le monde (entre 6 et 10 zones) en combinant :
1. Ces 20 dépêches RSS récentes :
{json.dumps(world_news[:20], ensure_ascii=False)}
2. Une recherche web à jour des conflits armés débutés il y a longtemps mais toujours en cours (ex. Birmanie/Myanmar, Soudan, Est de la RDC, Ukraine, Yémen, Sahel/Mali, etc.) afin de n'oublier aucun foyer actif majeur.

Pour chaque zone de conflit, fournis un champ "zone_polygon" au format GeoJSON Polygon représentant la FORME GÉOGRAPHIQUE RÉELLE du théâtre d'opérations (front, région insurgée, couloir de combat), PAS un simple carré ou rectangle de 4 points.
Contraintes strictes :
- Entre 8 et 16 sommets [longitude, latitude] formant une boucle fermée (premier point == dernier point).
- Respecter strictement la géographie réelle (ne pas couvrir tout un pays si le conflit est localisé, ex. pour la RDC uniquement le couloir Est Ituri / Nord-Kivu / Sud-Kivu ; pour l'Ukraine l'arc Est & Sud le long de la ligne de front).
- Utiliser des coordonnées décimales précises à 1 ou 2 décimales.
- "type" doit être exactement : "international", "intra_national" ou "insurrection".

Renvoie UNIQUEMENT un tableau JSON au format :
[
  {{
    "id": 1,
    "iso_n3": "804",
    "country": "Ukraine",
    "zone_label": "EST & SUD UKRAINE",
    "type": "international",
    "lat": 48.1,
    "lon": 36.8,
    "zone_polygon": {{
      "type": "Polygon",
      "coordinates": [[[lon1, lat1], [lon2, lat2], [lon3, lat3], [lon4, lat4], [lon5, lat5], [lon6, lat6], [lon7, lat7], [lon8, lat8], [lon1, lat1]]]
    }},
    "belligerents": "Ukraine vs Russie",
    "since": "2022",
    "status": "Actif — haute intensité",
    "summary": "Résumé factuel en 1-2 phrases.",
    "source": "BBC World",
    "url": "https://www.bbc.com/news/world-europe"
  }}
]
"""
    conflict_zones = existing.get("conflict_zones", [])
    try:
        raw_conflicts = call_gemini_json(client, conflict_prompt, use_search=True)
        if isinstance(raw_conflicts, list) and raw_conflicts:
            conflict_zones = sanitize_conflict_zones(raw_conflicts, conflict_zones)
            print(f"[Gemini Conflits] {len(conflict_zones)} zones récupérées en direct.")
        else:
            print("[Gemini Conflits] Réponse vide ou invalide, conservation des anciennes zones.")
    except Exception as exc:
        print(f"[Gemini Conflits] Erreur (use_search=True) : {exc}")
        try:
            raw_conflicts = call_gemini_json(client, conflict_prompt, use_search=False)
            if isinstance(raw_conflicts, list) and raw_conflicts:
                conflict_zones = sanitize_conflict_zones(raw_conflicts, conflict_zones)
                print(f"[Gemini Conflits] {len(conflict_zones)} zones récupérées (repli sans search).")
        except Exception as exc2:
            print(f"[Gemini Conflits] Échec repli : {exc2}")

    output = {
        "updated_at": now_label,
        "daily_facts": daily_facts,
        "weekly_facts": weekly_facts,
        "france_facts": france_facts,
        "conflict_zones": conflict_zones,
    }
    DATA_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Terminé : {DATA_PATH} mis à jour ({len(daily_facts)} faits monde, {len(france_facts)} France, {len(conflict_zones)} conflits).")


if __name__ == "__main__":
    main()
