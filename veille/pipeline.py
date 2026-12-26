"""Orchestration des rubriques et gestion du cache entre exécutions."""

import hashlib
import json
import logging
from datetime import datetime

from . import editorial as ed
from . import storage
from .conflicts import merge_zones
from .geography import CREDIT
from .merge import indexed, merge_news
from .rss import recent
from .schemas import SECTIONS, FrenchBatch, GlobalBatch, ZoneBatch


def fingerprint(value):
    binary = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(binary).hexdigest()


def archive_world(ledger, current, now):
    # Le complément hebdomadaire est un échantillon de la semaine, borné en taille.
    old = json.loads(ledger.get("archive") or "[]")
    combined = {
        e["rss_id"]: e for e in old + current if recent(e["published_iso"], now, 168)
    }
    ordered = sorted(
        combined.values(), key=lambda e: (e["published_iso"], e["rss_id"]), reverse=True
    )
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


def jobs(world, france, past, now):
    def as_map(entries):
        return {r["rss_id"]: r for r in entries}

    fresh = [r for r in world if recent(r["published_iso"], now, 48)]
    if fresh:
        week = world + past
        supplement = [e for e in week if e not in fresh]
        yield (
            "world",
            GlobalBatch,
            ed.WORLD_PROMPT,
            dict(
                daily=list(map(ed.public_article, fresh)),
                archive=list(map(ed.public_article, supplement)),
            ),
            {"daily_facts": as_map(fresh), "weekly_facts": as_map(week)},
        )
    if france:
        yield (
            "france",
            FrenchBatch,
            ed.FR_PROMPT,
            [dict(ed.public_article(e), local=ed.local(e["source"])) for e in france],
            {"france_facts": as_map(france)},
        )
    armed = [e for e in fresh if ed.armed_report(e)]
    if armed:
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
            {
                k: v
                for k, v in r.items()
                if not k.startswith("_") and k not in ("id", "is_new", "sources")
            }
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
    world = [
        e
        for e in items
        if e["rss_id"].startswith("W") and recent(e["published_iso"], now, 168)
    ]
    france = [
        e
        for e in items
        if e["rss_id"].startswith("F") and recent(e["published_iso"], now, 24)
    ]
    past = archive_world(ledger, world, now)
    articles = {e["rss_id"]: e for e in past + items}
    if not world and not france:
        raise ValueError("Aucune dépêche datée et exploitable. Fichier conservé.")
    if not old["daily_facts"] and not any(
        recent(e["published_iso"], now, 48) for e in world
    ):
        raise ValueError("Aucune dépêche mondiale récente. Fichier conservé.")
    first = not old["daily_facts"]
    entries = []
    pending = {}
    attempted = False
    now_s = now.timestamp()
    for name, kind, prompt, docs, allowed in jobs(world, france, past, now):
        if (
            first
            and name != "world"
            and not any(s == "daily_facts" for s, _, _ in entries)
        ):
            raise ValueError(
                "Premier lancement sans fiche Monde recevable. Autres appels annulés et fichier conservé."
            )
        digest = fingerprint(["2.1", prompt, docs])
        cache_key = "batch." + name
        if not force:
            if not first and ledger.get(cache_key) == digest:
                continue
            last = float(ledger.get("attempt.2.1." + name) or 0)
            if now_s - last < (7200 if name == "zones" else 900):
                continue
        status = ledger.status(api.flash)
        if not status["remaining"] or status["pause_until"]:
            api.failed = True
            logging.warning(
                "Flash Lite indisponible pour la vérification, arrêt des générations."
            )
            break
        if name == "zones" and status["remaining"] <= 1 and entries:
            continue
        attempted = True
        ledger.put("attempt.2.1." + name, str(now_s))
        resp = api.call(kind, prompt, docs, conflicts=(name == "zones"))
        if not resp:
            continue
        batch = []
        for section, evidence in allowed.items():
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
            raise ValueError(
                "Aucune mise à jour possible pour le moment. Fichier conservé."
            )
        return maintain(dest, obj, old, now)
    approved = ed.review(api, entries, old, articles)
    if first and entries and not approved["daily_facts"]:
        raise ValueError(
            "Aucune fiche approuvée pour le Monde après vérification. Fichier conservé."
        )
    if not any(approved.values()):
        if api.failed or entries or first:
            raise ValueError(
                "Aucune fiche approuvée. Fichier et horodatages conservés."
            )
        return maintain(dest, obj, old, now)
    history = json.loads(ledger.get("history") or "{}")
    results = {
        "daily_facts": merge_news(old["daily_facts"], approved["daily_facts"], now),
        "france_facts": merge_news(
            old["france_facts"], approved["france_facts"], now, france=True
        ),
        "weekly_facts": indexed(approved["weekly_facts"] or old["weekly_facts"]),
        "conflict_zones": merge_zones(
            old["conflict_zones"], approved["conflict_zones"], now, history
        ),
    }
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
        ledger.put("history", json.dumps(history, ensure_ascii=False))
        logging.info("Mise à jour de %s", ", ".join(changed_sections))
    for k, (digest, sections) in pending.items():
        if any(approved[s] for s in sections):
            ledger.put(k, digest)
    return bool(changed_sections) or maintain(dest, obj, old, now)
