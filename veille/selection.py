"""Aide à la sélection des lots. Les indices ne déterminent jamais la région d'une fiche."""

import re
from collections import defaultdict
from functools import lru_cache

from .config import REGIONAL
from .geography import COUNTRIES, COUNTRY_TERMS, FR, norm, region


@lru_cache(maxsize=1)
def aliases():
    terms = defaultdict(set)
    for cc, data in COUNTRIES.items():
        if not region(cc):
            continue
        for name in (data["name"], FR.get(cc, ""), *COUNTRY_TERMS.get(cc, ())):
            key = norm(name)
            if len(key) >= 4 and key not in {"congo", "guinee", "virgin islands", "georgia", "dominica"}:
                terms[key].add(cc)
    return {k: next(iter(v)) for k, v in terms.items() if len(v) == 1}


def hints(article):
    return {REGIONAL[s] for s in article.get("feed_sources", [article["source"]]) if s in REGIONAL}


@lru_cache(maxsize=4096)
def country_mentions(title, summary):
    # Indices de recherche uniquement : la validation de chaque fiche reste
    # à la charge de locate et de la seconde lecture Gemini.
    words = norm(title + " " + summary).split()
    variants = aliases()
    found = {
        variants[key]
        for i in range(len(words))
        for n in range(1, min(6, len(words) - i) + 1)
        if (key := " ".join(words[i : i + n])) in variants
    }
    if re.search(r"(?<![A-Za-z])(?:US|USA|U\.S\.)(?![A-Za-z])", title + " " + summary):
        found.add("US")
    return frozenset(found)


def text_regions(article):
    return {region(cc) for cc in country_mentions(article["title"], article["summary"])}


def regional_lot(rows, area, n=24, offset=0):
    # Priorité au lieu mentionné dans le titre/texte et à la rubrique correspondante.
    scored = []
    for row in rows:
        explicit = area in text_regions(row)
        marked = area in hints(row)
        if not (explicit or marked):
            continue
        scored.append((row, 2 * explicit + marked))
    ranked = sorted(
        scored, key=lambda pair: (pair[1], pair[0]["published_iso"], pair[0]["rss_id"]), reverse=True
    )
    # Panacher les médias : un seul fil ne doit pas saturer le lot.
    counts = defaultdict(int)
    diverse = []
    overflow = []
    for row, _ in ranked:
        source = row["source"].split(" · ")[0]
        if counts[source] >= 8:
            overflow.append(row)
        else:
            counts[source] += 1
            diverse.append(row)
    result = diverse + overflow
    return result[offset : offset + n] or result[:n]
