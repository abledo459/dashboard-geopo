"""Lecture prudente des anciennes versions et publication atomique dans le même dossier."""

import json
import os
import tempfile
from collections import Counter
from pathlib import Path

from .config import FRANCE_FAITS_DIVERS_QUOTA, FRANCE_IMPORTANT_QUOTA, REGION_QUOTAS, detailed
from .conflicts import timeline
from .context import historical_documents
from .geography import COUNTRIES, norm, region, valid_point, valid_zone
from .merge import parse_score, urls
from .rss import canonical, parse_date, recent
from .schemas import SECTIONS

HOURS = {"daily_facts": 48, "weekly_facts": 168, "france_facts": 24, "conflict_zones": 168}


def load(path):
    if not path.exists():
        return {s: [] for s in SECTIONS}
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict) or any(not isinstance(obj.get(k), list) for k in SECTIONS):
        raise ValueError("Fichier existant non reconnu, écriture annulée.")
    return obj


def valid_item(section, f, now):
    if not isinstance(f, dict) or f.get("verification") != "rss_reviewed":
        return False
    if not recent(f.get("published_at"), now, HOURS[section]):
        return False
    refs = f.get("source_refs")
    if not isinstance(refs, list) or not refs:
        return False
    if not all(
        isinstance(r, dict)
        and canonical(r.get("url"))
        and r.get("source")
        and recent(r.get("published_at"), now, 24 * 183)
        for r in refs
    ):
        return False
    if f.get("url") != refs[0]["url"] or f["published_at"] != refs[0]["published_at"]:
        return False
    if section == "conflict_zones":
        hr = f.get("history_refs", [])
        authorized = [
            dict(source=h["source"], url=h["url"], published_at=h["published_iso"])
            for h in historical_documents().values()
            if h["country_code"] == f.get("country_code") and parse_date(h["published_iso"], now)
        ]
        if not isinstance(hr, list) or any(r not in authorized for r in hr):
            return False
        return bool(
            valid_zone(f)
            and f.get("geometry_kind") in ("admin1", "country_point")
            and detailed(f.get("summary"))
            and f.get("country")
            and f.get("iso_n3")
            and f.get("last_seen_at") == f["published_at"]
            and parse_score(f.get("intensity_rank"))
            and isinstance(f.get("timeline"), list)
            and isinstance(f.get("recent_timeline"), list)
            and len(f["timeline"]) <= 10
            and all(
                isinstance(s, dict)
                and s.get("event")
                and s.get("source")
                and canonical(s.get("url"))
                and parse_date(s.get("published_at"), now)
                for s in f["timeline"]
            )
            and len(f["recent_timeline"]) <= 5
            and all(
                isinstance(s, dict)
                and canonical(s.get("url"))
                and s.get("event")
                and recent(s.get("published_at"), now, 24 * 183)
                for s in f["recent_timeline"]
            )
        )
    if not f.get("title"):
        return False
    if section == "weekly_facts":
        return bool(
            f.get("analysis")
            and f.get("tag")
            and len({r["url"] for r in refs}) >= 2
            and all(recent(r["published_at"], now, 168) for r in refs)
        )
    if not valid_point(f) or not f.get("location"):
        return False
    if section == "france_facts":
        return bool(f.get("summary") and f.get("category") in ("importante", "fait_divers"))
    if f.get("primary_url") and f["primary_url"] not in [r["url"] for r in refs]:
        return False
    if f.get("editorial_mode") == "fusion" and not (
        400 <= len(f.get("analysis", "")) <= 650 and len(refs) >= 2
    ):
        return False
    score = parse_score(f.get("score"))
    if f.get("target_location") and not valid_point(
        {"lat": f.get("target_lat"), "lon": f.get("target_lon")}
    ):
        return False
    return bool(
        f.get("analysis")
        and f.get("region") in REGION_QUOTAS
        and f.get("country_code") in COUNTRIES
        and region(f["country_code"]) == f["region"]
        and score
        and (f["region"] != "Océanie" or score >= 3)
    )


def previous(obj, now):
    result = {s: [] for s in SECTIONS}
    for section in SECTIONS:
        for i, raw in enumerate(obj.get(section, [])):
            if not isinstance(raw, dict):
                continue
            item = dict(raw, _id=f"old-{section[0]}-{i}")
            if section == "conflict_zones" and isinstance(item.get("recent_timeline"), list):
                item["recent_timeline"] = timeline(item["recent_timeline"], now)
            if valid_item(section, item, now):
                result[section].append(item)
    return result


def deficits(rows):
    counts = Counter(f["region"] for f in rows)
    return {
        area: n - counts[area]
        for area, n in REGION_QUOTAS.items()
        if area != "Océanie" and counts[area] < n
    }


def validate(obj, now):
    if not obj.get("daily_facts"):
        raise ValueError("Aucune actualité mondiale valide. Fichier conservé.")
    for s in SECTIONS:
        if not isinstance(obj.get(s), list) or any(not valid_item(s, f, now) for f in obj[s]):
            raise ValueError("Rubrique invalide " + s)
    for s, field, limits in [
        ("daily_facts", "region", REGION_QUOTAS),
        (
            "france_facts",
            "category",
            dict(importante=FRANCE_IMPORTANT_QUOTA, fait_divers=FRANCE_FAITS_DIVERS_QUOTA),
        ),
    ]:
        for key, n in Counter(f[field] for f in obj[s]).items():
            if n > limits[key]:
                raise ValueError("Quota dépassé " + key)
    rows = obj["daily_facts"]
    if deficits(rows) or len(rows) not in (21, 22):
        raise ValueError(
            f"Globe incomplet ({len(rows)}). Manques par région {deficits(rows)}. Fichier conservé."
        )
    seen = set()
    titles = set()
    for f in rows:
        if seen & urls(f) or norm(f["title"]) in titles:
            raise ValueError("Doublon sur le globe")
        seen.update(urls(f))
        titles.add(norm(f["title"]))
    if len(obj["weekly_facts"]) > 5:
        raise ValueError("Trop de tendances")
    codes = [z["iso_n3"] for z in obj["conflict_zones"]]
    if len(set(codes)) != len(codes):
        raise ValueError("Zones en double")


def atomic(path, content):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix="." + path.name, delete=False
        ) as f:
            tmp = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            tmp.chmod(path.stat().st_mode & 0o777)
        else:
            tmp.chmod(0o644)
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def publish(path, obj, now):
    txt = json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    validate(json.loads(txt), now)
    if path.exists() and load(path).get("schema_version") != 2:
        backup = path.with_name(path.name + ".avant-v2.bak")
        content = path.read_text(encoding="utf-8")
        version = 1
        while backup.exists() and backup.read_text(encoding="utf-8") != content:
            version += 1
            backup = path.with_name(path.name + f".avant-v2.{version}.bak")
        if not backup.exists():
            atomic(backup, content)
    atomic(path, txt)
