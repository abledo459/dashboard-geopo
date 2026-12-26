"""Compléments à partir des dépêches elles-mêmes, sans texte inventé.

La sélection locale reste provisoire : toutes les fiches sont soumises à
la même seconde lecture éditoriale que les fiches rédigées par Gemini.
"""

import re

from . import editorial as ed
from .geography import FR, country_cited, norm, region
from .rss import canonical, recent
from .selection import country_mentions

DOMAINS = {
    "Securite": r"\b(guerre|war|armee|army|military|militaire|defense|defence|sanctions?|conflit|conflict|armement|nato|otan|ceasefire|cessez le feu)\b",
    "Commerce/Tech": r"\b(trade|commerce|tariffs?|douane|droits de douane|econom\w*|industrial\w*|industri\w*|technology|technolog\w*|budget|chips|semiconducteurs?|investissements?|investment)\b",
    "Energie": r"\b(petrole|oil|gas|gaz|energie|energy|nuclear|nucleaire|pipeline|electricite)\b",
    "Climat": r"\b(climate|climat|emissions|drought|secheresse|environment|environnement|cop\d*)\b",
    "Diplomatie": r"\b(diplomat\w*|elections?|electoral|election|government|gouvernement|president|parliament|parlement|accord|agreement|treaty|traite|summit|sommet|foreign policy|politique etrangere|congres|congress|legislation|senat|senate)\b",
}


def classify(a):
    title = norm(a["title"])
    text = norm(a["title"] + " " + a["summary"])
    # Le titre est prioritaire pour éviter de classer une anecdote à cause d'un
    # mot isolé dans une longue introduction.
    for k, pattern in DOMAINS.items():
        if re.search(pattern, title):
            return k
    for k, pattern in DOMAINS.items():
        if re.search(pattern, text):
            return k
    return None


def extract(a):
    words = a["summary"].split()
    if not words:
        return "Titre du flux RSS dans sa langue originale. Consulter la dépêche liée."
    snippet = " ".join(words[:20])
    if len(words) > 20:
        snippet += "…"
    return "Extrait RSS dans sa langue originale : " + snippet


def proposals(fresh, missing, existing, now, excluded=()):
    used = {canonical(r["url"]) for f in existing for r in f["source_refs"]} | set(excluded)
    pools = {area: [] for area in missing}
    for a in fresh:
        if canonical(a["url"]) in used or not recent(a["published_iso"], now, 48):
            continue
        if not (12 <= len(a["title"]) <= 200):
            continue
        domain = classify(a)
        if domain is None:
            continue
        # Priorité aux pays explicitement cités dans le titre. Si le titre
        # est implicite, accepter un pays unique et explicite dans le texte
        # complet ; la relecture doit confirmer le rattachement de l'événement.
        headline_countries = country_mentions(a["title"], "")
        all_countries = country_mentions(a["title"], a["summary"])
        for area in missing:
            valid = [
                cc for cc in headline_countries if region(cc) == area and country_cited(cc, a["title"])
            ]
            if not valid and not headline_countries and len(all_countries) == 1:
                valid = [
                    cc
                    for cc in all_countries
                    if region(cc) == area and country_cited(cc, a["title"] + " " + a["summary"])
                ]
            if len(valid) != 1:
                continue
            cc = valid[0]
            raw = dict(
                title=a["title"],
                analysis=extract(a),
                domain=domain,
                score=3,
                country_code=cc,
                location=FR.get(cc, cc),
                evidence=[{"source_id": a["rss_id"]}],
            )
            entries = ed.candidates("daily_facts", [raw], {a["rss_id"]: a}, now)
            if entries:
                section, row, model = entries[0]
                row["_materials"] = {a["rss_id"]: a}
                row["editorial_mode"] = "rss_excerpt"
                pools[area].append((section, row, model))
    out = []
    for area, rows in pools.items():
        # Priorité aux sources francophones et aux articles récents. La note 3
        # reste provisoire tant que la relecture n'a pas confirmé la pertinence.
        rows.sort(
            key=lambda e: (
                any(k in e[1]["sources"].casefold() for k in ("le monde", "france 24", "rfi")),
                e[1]["published_at"],
            ),
            reverse=True,
        )
        seen = set()
        for entry in rows:
            title = norm(entry[1]["title"])
            if title in seen:
                continue
            seen.add(title)
            out.append(entry)
            if len(seen) >= max(5, missing[area] * 3):
                break
    return out[:22]
