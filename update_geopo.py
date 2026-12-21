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

REGION_QUOTAS = {
    "Europe": 4,
    "Afrique": 4,
    "Amérique latine": 3,
    "Amérique du Nord": 3,
    "Moyen-Orient": 3,
    "Asie-Pacifique": 4,
    "Océanie": 1,  # 0 ou 1 uniquement si score >= 3
}

def reindex_ids(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Réattribue des identifiants séquentiels à partir de 1."""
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
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_score(raw: Any) -> int:
    """Extrait la note numérique d'importance (1 à 5) depuis '4/5' ou 4."""
    m = re.search(r"([1-5])", str(raw or "3"))
    return int(m.group(1)) if m else 3


def merge_world_facts_48h(
    existing_facts: list[dict[str, Any]],
    new_facts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Conserve les faits Monde < 48h, déduplique, puis applique les quotas régionaux par importance (1-5)."""
    now = datetime.now(timezone.utc)
    candidates: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    for fact in new_facts + existing_facts:
        if not isinstance(fact, dict):
            continue
        title_key = re.sub(r"\W+", " ", str(fact.get("title") or "").lower()).strip()
        if not title_key or title_key in seen_titles:
            continue
        dt = parse_iso_utc(fact.get("published_at"))
        age_hours = (now - dt).total_seconds() / 3600 if dt else 0.0
        if age_hours > 48.0:
            continue
        seen_titles.add(title_key)
        copy = dict(fact)
        copy["_score_num"] = parse_score(copy.get("score"))
        copy["_ts"] = dt.timestamp() if dt else now.timestamp()
        candidates.append(copy)

    selected: list[dict[str, Any]] = []
    for region, quota in REGION_QUOTAS.items():
        reg_items = [c for c in candidates if str(c.get("region") or "").strip() == region]
        if region == "Océanie":
            reg_items = [c for c in reg_items if c["_score_num"] >= 3]
        # Tri : importance décroissante (5 -> 1), puis fraîcheur décroissante
        reg_items.sort(key=lambda x: (x["_score_num"], x["_ts"]), reverse=True)
        for item in reg_items[:quota]:
            clean_item = {k: v for k, v in item.items() if not k.startswith("_")}
            selected.append(clean_item)

    return reindex_ids(selected)


def merge_france_facts_24h(
    existing_facts: list[dict[str, Any]],
    new_facts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Conserve les actualités France < 24h en dédupliquant et en priorisant les plus récentes."""
    now = datetime.now(timezone.utc)
    merged: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    for fact in new_facts + existing_facts:
        if not isinstance(fact, dict):
            continue
        title_key = re.sub(r"\W+", " ", str(fact.get("title") or "").lower()).strip()
        if not title_key or title_key in seen_titles:
            continue
        dt = parse_iso_utc(fact.get("published_at"))
        age_hours = (now - dt).total_seconds() / 3600 if dt else 0.0
        if age_hours > 24.0:
            continue
        seen_titles.add(title_key)
        copy = dict(fact)
        copy["_ts"] = dt.timestamp() if dt else now.timestamp()
        merged.append(copy)

    merged.sort(key=lambda x: x["_ts"], reverse=True)
    return reindex_ids([{k: v for k, v in item.items() if not k.startswith("_")} for item in merged[:14]])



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
{json.dumps(world_items[:50], ensure_ascii=False)}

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
            new_daily = world_res.get("daily_facts") if isinstance(world_res.get("daily_facts"), list) else []
            daily_facts = merge_world_facts_48h(existing.get("daily_facts", []), new_daily)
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
            france_facts = merge_france_facts_24h(existing.get("france_facts", []), fr_res)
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
