"""Schémas JSON compacts transmis au modèle, distincts des modèles métier."""

from .schemas import FrenchBatch, GlobalBatch


def array_of(fields, required, n):
    return {
        "type": "array",
        "maxItems": n,
        "items": {"type": "object", "properties": fields, "required": required},
    }


def compact_schema(kind, documents):
    string = {"type": "string"}
    score = {"type": "integer", "minimum": 1, "maximum": 5}
    domain = {"type": "string", "enum": ["Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"]}
    sources = {"type": "array", "items": string, "minItems": 1, "maxItems": 4}
    base = {"title": string, "source_ids": sources}
    place = {"location": string, "country_code": string}
    if kind is FrenchBatch:
        return {
            "type": "object",
            "properties": {
                "france_facts": array_of(
                    {
                        **base,
                        **place,
                        "summary": string,
                        "category": {"type": "string", "enum": ["importante", "fait_divers"]},
                    },
                    ["title", "source_ids", "location", "country_code", "summary", "category"],
                    16,
                )
            },
            "required": ["france_facts"],
        }
    if kind is GlobalBatch:
        fields = {
            **base,
            **place,
            "analysis": string,
            "domain": domain,
            "score": score,
            "target_location": string,
            "target_country_code": string,
        }
        properties = {
            "daily_facts": array_of(
                fields,
                ["title", "source_ids", "location", "country_code", "analysis", "domain", "score"],
                26,
            )
        }
        if not isinstance(documents, dict) or documents.get("include_weekly", True):
            properties["weekly_facts"] = array_of(
                {**base, "analysis": string, "domain": domain, "score": score},
                ["title", "source_ids", "analysis", "domain", "score"],
                5,
            )
        return {"type": "object", "properties": properties, "required": list(properties)}
    return None


def normalize(kind, result, expected):
    if isinstance(result, list) and len(expected) == 1:
        result = {expected[0]: result}
    if not isinstance(result, dict):
        raise ValueError("objet JSON requis")
    if not any(isinstance(result.get(k), list) for k in expected):
        raise ValueError("aucun tableau attendu")
    if kind not in (FrenchBatch, GlobalBatch):
        return result
    out = {}
    for section in expected:
        raw = result.get(section)
        if not isinstance(raw, list):
            continue
        rows = []
        for r in raw:
            if not isinstance(r, dict):
                rows.append(r)
                continue
            r = dict(r)
            if "source_ids" in r:
                ids = r.pop("source_ids")
                if "evidence" not in r and isinstance(ids, list) and all(isinstance(v, str) for v in ids):
                    r["evidence"] = [{"source_id": v} for v in ids]
            if section == "daily_facts":
                loc = r.pop("target_location", None)
                code = r.pop("target_country_code", None)
                if "target" not in r and loc and code:
                    r["target"] = {"location": loc, "country_code": code}
            rows.append(r)
        out[section] = rows
    return out
