"""Fusion reproductible. Le contrôle des effectifs définitifs est réalisé dans storage."""

import re
from collections import Counter
from datetime import datetime

from . import config as cfg
from .editorial import category
from .geography import distance_km, norm, valid_point
from .rss import canonical, recent


def parse_score(value):
    if type(value) is int and 1 <= value <= 5:
        return value
    m = re.fullmatch(r"([1-5])(?:\s*/\s*5)?", str(value).strip())
    return int(m[1]) if m else None


def urls(f):
    return {canonical(r["url"]) for r in f["source_refs"] if canonical(r["url"])}


EXCLUDED = {norm(w) for w in cfg.STOPWORDS_FR | cfg.GENERIC_NEWS_STOPWORDS}


def tokens(f):
    excluded = EXCLUDED.copy()
    excluded.update(norm(f.get("location")).split())
    return {w for w in norm(f["title"]).split() if len(w) > 2 and w not in excluded}


def city_key(f):
    name = norm(f.get("location"))
    return f.get("country_code"), {
        "kyiv": "kiev",
        "washington dc": "washington",
        "washington d c": "washington",
    }.get(name, name)


def similarity(a, b):
    # Indices lexicaux pour hiérarchiser les comparaisons, jamais une preuve.
    def terms(text):
        aliases = {
            "frappes": "frappe",
            "bombardements": "frappe",
            "bombardement": "frappe",
            "missiles": "missile",
            "negociations": "negociation",
            "pourparlers": "negociation",
            "russes": "russie",
            "russe": "russie",
            "ukrainienne": "ukraine",
            "ukrainien": "ukraine",
        }
        words = {aliases.get(w, w) for w in norm(text).split() if len(w) > 2 and w not in EXCLUDED}
        # Vocabulaire apparenté, sans assimiler les faits eux-mêmes.
        for topic, vocabulary in {
            "@frappes": {"frappe", "missile", "raid", "pilonnage"},
            "@commerce": {"douane", "douaniers", "tarifs", "importations", "exportations"},
            "@diplomatie": {"negociation", "mediation", "treve", "cessez"},
        }.items():
            if words & vocabulary:
                words.add(topic)
        return words

    def features(f):
        title = f.get("title", "")
        summary = f.get("analysis", "")
        place = set(norm(f.get("location")).split())
        names = terms(" ".join(re.findall(r"\b[A-ZÀ-Þ][^\W_]{2,}", title + " " + summary)))
        return terms(title) - place, terms(summary) - place, names - place

    def overlap(x, y):
        return 2 * len(x & y) / max(1, len(x) + len(y))

    x, y = features(a), features(b)
    hours = (
        abs(
            (
                datetime.fromisoformat(a["published_at"]) - datetime.fromisoformat(b["published_at"])
            ).total_seconds()
        )
        / 3600
    )
    return (
        sum(w * overlap(u, v) for w, u, v in zip((25, 25, 20), x, y, strict=True))
        + 15 * (city_key(a) == city_key(b))
        + 10 * max(0, 1 - hours / 48)
        + 5 * (a.get("domain") == b.get("domain"))
    )


def same_event(a, b):
    # Une ressemblance sémantique ou lexicale ne suffit pas à franchir la barrière géographique.
    if a.get("country_code") != b.get("country_code"):
        return False
    local = "fait_divers" in (a.get("category"), b.get("category"))
    national = not local and "pays" in (a.get("geo_precision"), b.get("geo_precision"))
    if not national and distance_km(a, b) > (12 if local else 95):
        return False
    if local and norm(a.get("location")) != norm(b.get("location")):
        return False
    if urls(a) & urls(b):
        return True
    if a.get("_compared") and b.get("_compared"):
        return False
    if a.get("_same_as") in b["_ids"] or b.get("_same_as") in a["_ids"]:
        return True
    x, y = tokens(a), tokens(b)
    return len(x & y) >= 3 and len(x & y) / len(x | y) >= 0.65


def indexed(items):
    return [
        dict({k: v for k, v in e.items() if not k.startswith("_")}, id=i) for i, e in enumerate(items, 1)
    ]


def sort_key(f):
    return f["published_at"], parse_score(f.get("score")) or 0, f["url"], f.get("title", "")


def combine(a, b):
    chosen = max([a, b], key=sort_key).copy()
    refs = {}
    for e in (a, b):
        for r in e["source_refs"]:
            url = canonical(r["url"])
            if url not in refs or (refs[url]["published_at"], refs[url]["url"]) < (
                r["published_at"],
                r["url"],
            ):
                refs[url] = r
    values = sorted(refs.values(), key=lambda r: (r["published_at"], r["url"]), reverse=True)
    names = list(dict.fromkeys(r["source"] for r in values))
    chosen.update(
        sources=", ".join(names),
        source_refs=values,
        url=values[0]["url"],
        published_at=values[0]["published_at"],
        is_new=a["is_new"] and b["is_new"],
        _ids=a["_ids"] | b["_ids"],
    )
    if "category" in chosen:
        chosen["category"] = category(chosen["title"] + " " + chosen["summary"], names, chosen["category"])
    return chosen


def merge_news(old, new, now, france=False, *, reserve=False):
    hours = 24 if france else 48
    pool = []
    for group, fresh in [(old, False), (new, True)]:
        for i, raw in enumerate(sorted(group, key=sort_key, reverse=True)):
            item = dict(raw, is_new=fresh)
            item["_ids"] = {item.get("_id", f"{fresh}-{i}")}
            if not valid_point(item) or not recent(item.get("published_at"), now, hours):
                continue
            if not france and parse_score(item.get("score")) is None:
                continue
            # Garder les références d'appui tant que la fiche reste visible.
            if not item["source_refs"]:
                continue
            item["sources"] = ", ".join(dict.fromkeys(r["source"] for r in item["source_refs"]))
            if france:
                item["category"] = category(
                    item["title"] + " " + item["summary"], item["sources"].split(", "), item["category"]
                )
                if not item["category"]:
                    continue
            for ix, other in enumerate(pool):
                if same_event(other, item):
                    pool[ix] = combine(other, item)
                    break
            else:
                pool.append(item)
    limits = (
        {"importante": cfg.FRANCE_IMPORTANT_QUOTA, "fait_divers": cfg.FRANCE_FAITS_DIVERS_QUOTA}
        if france
        else cfg.REGION_QUOTAS
    )
    if reserve and not france:
        limits = {k: 2 * v if k != "Océanie" else v for k, v in limits.items()}
    counts = Counter()
    selected = []
    seen_urls = set()
    seen_titles = set()
    ranked = sorted(pool, key=lambda e: (parse_score(e.get("score")) or 0, sort_key(e)), reverse=True)
    if not france:
        # Les régions avec peu de solutions passent en premier si une même dépêche
        # pourrait occuper deux régions. Le rang final reste importance puis date.
        supply = Counter(f["region"] for f in ranked)
        areas = sorted(limits, key=lambda r: (r == "Océanie", supply[r] - limits[r], r))
        ranked = [f for area in areas for f in ranked if f.get("region") == area]
    cities = set()
    countries = Counter()
    exceptional = set()
    for f in ranked:
        group = f.get("category" if france else "region")
        if group not in limits or counts[group] >= limits[group]:
            continue
        if group == "Océanie" and parse_score(f["score"]) < 3:
            continue
        if not france and (seen_urls & urls(f) or norm(f["title"]) in seen_titles):
            continue
        if not france and not reserve:
            cc = f["country_code"]
            city = city_key(f)
            slot = (city, f["domain"])
            if f.get("geo_precision") == "ville" and slot in cities:
                continue
            # Le classement décroissant présente les 5/5 en premier.
            if (
                f.get("geo_precision") == "ville"
                and "_distinct_city" in f
                and any(
                    other.get("geo_precision") == "ville"
                    and city_key(other) == city
                    and other.get("_id") not in f["_distinct_city"]
                    for other in selected
                )
            ):
                continue
            if countries[cc] >= 2 + int(cc in exceptional):
                continue
            if parse_score(f["score"]) == 5:
                exceptional.add(cc)
            countries[cc] += 1
            if f.get("geo_precision") == "ville":
                cities.add(slot)
        seen_urls.update(urls(f))
        seen_titles.add(norm(f["title"]))
        selected.append(f)
        counts[group] += 1
    return indexed(
        sorted(selected, key=lambda e: (parse_score(e.get("score")) or 0, sort_key(e)), reverse=True)
    )
