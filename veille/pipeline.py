"""Orchestration des rubriques et gestion du cache entre exécutions."""

import hashlib
import json
import logging
from datetime import datetime

from . import editorial as ed
from . import storage
from .config import REGION_QUOTAS, REGIONAL
from .conflicts import merge_zones
from .geography import CREDIT
from .merge import indexed, merge_news
from .rss import recent
from .schemas import SECTIONS, FrenchBatch, GlobalBatch, ZoneBatch


def fingerprint(value):
    binary = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(binary).hexdigest()


def archive_world(ledger, current, now):
    # Le complément hebdomadaire est un échantillon de la semaine, borné en taille.
    old = json.loads(ledger.get("archive") or "[]")
    combined = {e["rss_id"]: e for e in old + current if recent(e["published_iso"], now, 168)}
    ordered = sorted(combined.values(), key=lambda e: (e["published_iso"], e["rss_id"]), reverse=True)
    daily_count = {}
    selected = []
    current_ids = {e["rss_id"] for e in current}
    for e in ordered:
        date = e["published_iso"][:10]
        if e["rss_id"] not in current_ids and daily_count.get(date, 0) < 5:
            selected.append(e)
            daily_count[date] = daily_count.get(date, 0) + 1
    ledger.put("archive", json.dumps(current + selected, ensure_ascii=False))
    return selected


def latest(rows, n):
    return sorted(rows, key=lambda r: r["published_iso"], reverse=True)[:n]


def global_job(name, focus, daily, archive):
    return (
        name,
        GlobalBatch,
        ed.WORLD_PROMPT + "\n" + focus,
        dict(daily=list(map(ed.public_article, daily)), archive=list(map(ed.public_article, archive))),
        {
            "daily_facts": {e["rss_id"]: e for e in daily},
            "weekly_facts": {e["rss_id"]: e for e in daily + archive},
        },
    )


def as_map(entries):
    return {e["rss_id"]: e for e in entries}


def jobs(world, france, past, now):
    fresh = [r for r in world if recent(r["published_iso"], now, 48)]
    if fresh:
        general = [e for e in fresh if e["source"] not in REGIONAL]
        daily = latest(general or fresh, 38)
        older = latest([e for e in world + past if e not in fresh], 20)
        yield global_job(
            "world",
            "Propose 12 à 18 sujets majeurs répartis entre les continents et 3 à 5 tendances si documentées.",
            daily,
            list({e["rss_id"]: e for e in older + past[:10]}.values()),
        )
        for area in REGION_QUOTAS:
            if area == "Océanie":
                continue
            batch = latest([e for e in fresh if REGIONAL.get(e["source"]) == area], 42)
            extra = ""
            if area == "Asie-Pacifique":
                batch += latest([e for e in fresh if REGIONAL.get(e["source"]) == "Océanie"], 8)
                extra = " Ajoute un fait en Océanie si score au moins 3."
            if batch:
                yield global_job(
                    "region." + area,
                    f"Pour ce lot, weekly_facts vide. Propose 7 à 10 événements distincts en {area}. Ne déduis pas le lieu de la rubrique du journal."
                    + extra,
                    batch,
                    [],
                )
    if france:
        france = latest(france, 60)
        yield (
            "france",
            FrenchBatch,
            ed.FR_PROMPT,
            [dict(ed.public_article(e), local=ed.local(e["source"])) for e in france],
            {"france_facts": as_map(france)},
        )
    armed = [e for e in world + past if ed.armed_report(e) and recent(e["published_iso"], now, 168)]
    if armed:
        armed = latest(armed, 80)
        yield (
            "zones",
            ZoneBatch,
            ed.ZONE_PROMPT,
            list(map(ed.public_article, armed)),
            {"conflict_zones": as_map(armed)},
        )


def changed(prev, rows):
    # Un simple reclassement, la disparition d'une fiche ou le changement de is_new
    # ne prouvent pas qu'une nouvelle information a été publiée.
    def key(r):
        return fingerprint(
            {k: v for k, v in r.items() if not k.startswith("_") and k not in ("id", "is_new", "sources")}
        )

    before = {key(e) for e in prev}
    return any(key(e) not in before for e in rows)


def maintain(dest, obj, old, now):
    # Lors d'un passage sans requête, seules les expirations sont publiées.
    # Les dates de mise à jour restent celles de la dernière vraie publication.
    if not old["daily_facts"] or obj.get("schema_version") != 2:
        return False
    if not any(len(obj[s]) != len(old[s]) for s in SECTIONS) and not any(
        before.get("recent_timeline") != after.get("recent_timeline")
        for before, after in zip(obj["conflict_zones"], old["conflict_zones"])
    ):
        logging.info("Lots identiques ou en attente du prochain créneau.")
        return False
    rows = {s: indexed(old[s]) for s in SECTIONS}
    storage.publish(dest, {**obj, **rows}, now)
    logging.info("Retrait des fiches expirées sans modifier les horodatages.")
    return True


def run(dest, ledger, api, items, now: datetime, *, force=False):
    obj = storage.load(dest)
    old = storage.previous(obj, now)
    world = [e for e in items if e["rss_id"].startswith("W") and recent(e["published_iso"], now, 168)]
    france = [e for e in items if e["rss_id"].startswith("F") and recent(e["published_iso"], now, 24)]
    past = archive_world(ledger, world, now)
    articles = {e["rss_id"]: e for e in past + items}
    if not world and not france:
        raise ValueError("Aucune dépêche datée et exploitable. Fichier conservé.")
    if not old["daily_facts"] and not any(recent(e["published_iso"], now, 48) for e in world):
        raise ValueError("Aucune dépêche mondiale récente. Fichier conservé.")
    first = bool(storage.deficits(old["daily_facts"]))
    staged = storage.previous(json.loads(ledger.get("draft3") or "{}"), now)
    for section in SECTIONS:
        for i, row in enumerate(staged[section]):
            row["_id"] = f"draft-{section}-{i}"
    previous = {k: old[k] + staged[k] for k in SECTIONS}
    serial = 0

    def verify(entries):
        nonlocal serial
        for start in range(0, len(entries), 22):
            group = entries[start : start + 22]
            for section, row, model in group:
                serial += 1
                row["_id"] = f"R{serial}"
            chunk = ed.review(api, group, previous, articles)
            for section, rows in chunk.items():
                approved[section].extend(rows)
                previous[section].extend(rows)

    approved = {k: list(staged[k]) for k in SECTIONS}
    zone_docs = None
    entries = []
    pending = {}
    attempted = False
    now_s = now.timestamp()
    for name, kind, prompt, docs, allowed in jobs(world, france, past, now):
        if (
            first
            and name in ("france", "zones")
            and not staged["daily_facts"]
            and not any(s == "daily_facts" for s, _, _ in entries)
        ):
            raise ValueError(
                "Premier lancement sans fiche Monde recevable. Autres appels annulés et fichier conservé."
            )
        digest = fingerprint(["3", prompt, docs])
        cache_key = "batch." + name
        if not force:
            if not first and ledger.get(cache_key) == digest:
                continue
            last = float(ledger.get("attempt.3." + name) or 0)
            if now_s - last < (7200 if name == "zones" else 900):
                continue
        status = ledger.status(api.flash)
        if not status["remaining"] or status["pause_until"]:
            api.failed = True
            logging.warning("Flash Lite indisponible pour la vérification, arrêt des générations.")
            break
        if name == "zones" and status["remaining"] <= 1 and entries:
            continue
        attempted = True
        ledger.put("attempt.3." + name, str(now_s))
        resp = api.call(kind, prompt, docs, conflicts=(name == "zones"))
        if not resp:
            continue
        if name == "zones":
            zone_docs = (docs, allowed["conflict_zones"])
        batch = []
        for section, evidence in allowed.items():
            if name.startswith("region.") and section == "weekly_facts":
                continue
            rows = ed.candidates(section, resp.get(section), evidence, now)
            raw = resp.get(section)
            logging.info(
                "%s · %d fiches recevables sur %s",
                section,
                len(rows),
                len(raw) if isinstance(raw, list) else "tableau absent",
            )
            batch += rows
        if batch:
            entries += batch
            pending[cache_key] = (digest, tuple(allowed))
        elif all(resp.get(s) == [] for s in allowed) and not first:
            # Aucun résultat ne valide une mise à jour, même sur une réponse HTTP 200.
            ledger.put(cache_key, digest)
    if not attempted:
        if first or api.failed:
            raise ValueError("Aucune mise à jour possible pour le moment. Fichier conservé.")
        return maintain(dest, obj, old, now)
    verify(entries)
    # Relancer les régions déficitaires avec des articles non retenus, toujours relus.
    fresh = [r for r in world if recent(r["published_iso"], now, 48)]
    for attempt in range(2):
        current = merge_news(old["daily_facts"], approved["daily_facts"], now)
        missing = storage.deficits(current)
        if not missing or not entries or api.used + 2 > api.max_calls:
            break
        used = {r["url"] for f in current for r in f["source_refs"]}
        free = [r for r in fresh if r["url"] not in used]
        focus = []
        for area in missing:
            regional = latest([r for r in free if REGIONAL.get(r["source"]) == area], 50)
            width = max(7, 40 // len(missing))
            focus += regional[attempt * width : (attempt + 1) * width] or regional[:width]
        focus += latest([r for r in free if r["source"] not in REGIONAL], 45)[
            attempt * 20 : attempt * 20 + 20
        ]
        if not focus:
            break
        logging.info("Complément Monde · %s", missing)
        _, kind, prompt, docs, evidence = global_job(
            "rescue",
            f"weekly_facts vide. Manques par région {missing}. Propose le double des manques si documenté, 26 maximum. Ne reprends pas les événements déjà sélectionnés dans exclus.",
            focus,
            [],
        )
        docs["exclus"] = [r["title"] for r in current]
        resp = api.call(kind, prompt, docs)
        if resp:
            verify(ed.candidates("daily_facts", resp.get("daily_facts"), evidence["daily_facts"], now))

    if (
        zone_docs
        and len({z["iso_n3"] for z in approved["conflict_zones"]}) < 6
        and api.used + 2 <= api.max_calls
    ):
        docs, allowed = zone_docs
        skip = [z["country"] for z in approved["conflict_zones"]]
        logging.info("Complément conflits · recherche de dossiers documentés")
        resp = api.call(
            ZoneBatch,
            ed.ZONE_PROMPT
            + "\nReprends les dossiers incomplets en croisant plusieurs extraits. Ignore les pays déjà traités dans exclus.",
            dict(exclus=skip, articles=docs),
            conflicts=True,
        )
        if resp:
            verify(ed.candidates("conflict_zones", resp.get("conflict_zones"), allowed, now))
    if first and entries and not approved["daily_facts"]:
        raise ValueError("Aucune fiche approuvée pour le Monde après vérification. Fichier conservé.")
    if not any(approved.values()):
        if api.failed or entries or first:
            raise ValueError("Aucune fiche approuvée. Fichier et horodatages conservés.")
        return maintain(dest, obj, old, now)
    history = json.loads(ledger.get("history") or "{}")
    weekly = (
        approved["weekly_facts"][len(staged["weekly_facts"]) :]
        or staged["weekly_facts"]
        or old["weekly_facts"]
    )
    results = {
        "daily_facts": merge_news(old["daily_facts"], approved["daily_facts"], now),
        "france_facts": merge_news(old["france_facts"], approved["france_facts"], now, france=True),
        "weekly_facts": indexed(weekly),
        "conflict_zones": merge_zones(old["conflict_zones"], approved["conflict_zones"], now, history),
    }
    for section, rows in results.items():
        logging.info(
            "%s · %d approuvées après relecture · %d publiables après fusion",
            section,
            len(approved[section]),
            len(rows),
        )
    if storage.deficits(results["daily_facts"]) or (
        obj["conflict_zones"]
        and not results["conflict_zones"]
        and any(
            recent(z.get("published_at"), now, 168) for z in obj["conflict_zones"] if isinstance(z, dict)
        )
    ):
        ledger.put("draft3", json.dumps(results, ensure_ascii=False))
        if storage.deficits(results["daily_facts"]):
            storage.validate(results, now)
        raise ValueError(
            "Aucun dossier de conflit détaillé pour remplacer les fiches courtes encore récentes. Brouillon enregistré, fichier conservé."
        )
    stamps = obj.get("section_updated_at") or {}
    updated = {s: stamps.get(s) for s in SECTIONS}
    changed_sections = []
    for s, rows in results.items():
        if approved[s] and changed(old[s], rows):
            updated[s] = now.isoformat()
            changed_sections.append(s)
    if changed_sections:
        payload = dict(
            schema_version=2,
            updated_at=now.strftime("%d/%m/%Y %H:%M UTC"),
            section_updated_at=updated,
            geo_attribution=CREDIT,
            **results,
        )
        storage.publish(dest, payload, now)
        ledger.put("draft3", "{}")
        ledger.put("history", json.dumps(history, ensure_ascii=False))
        logging.info("Mise à jour de %s", ", ".join(changed_sections))
    for k, (digest, sections) in pending.items():
        if any(approved[s] for s in sections):
            ledger.put(k, digest)
    return bool(changed_sections) or maintain(dest, obj, old, now)
