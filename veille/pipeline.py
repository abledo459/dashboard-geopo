"""Orchestration des rubriques et gestion du cache entre exécutions."""

import hashlib
import json
import logging
import os
from collections import Counter
from datetime import datetime, timezone

from . import editorial as ed
from . import storage
from .config import FRANCE_FAITS_DIVERS_QUOTA, FRANCE_IMPORTANT_QUOTA, REGION_QUOTAS
from .conflicts import merge_zones
from .context import historical_documents
from .extractive import proposals
from .fusion import Editor
from .geography import CREDIT
from .merge import indexed, merge_news, urls
from .rss import canonical, recent
from .schemas import SECTIONS, FrenchBatch, GlobalBatch, ZoneBatch
from .selection import country_mentions, hints, regional_lot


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
        limit = 30 if recent(e["published_iso"], now, 48) else 12
        if e["rss_id"] not in current_ids and daily_count.get(date, 0) < limit:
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
        ed.WORLD_PROMPT
        + "\nUn seul sujet pour un événement et ses réactions directes, même de domaines différents. Deux actions opposées réalisées par des acteurs différents contre des cibles différentes restent deux faits distincts.\n"
        + focus,
        dict(
            daily=list(map(ed.public_article, daily)),
            archive=list(map(ed.public_article, archive)),
            include_weekly=name == "world",
        ),
        {
            "daily_facts": {e["rss_id"]: e for e in daily},
            "weekly_facts": {e["rss_id"]: e for e in daily + archive},
        },
    )


def as_map(entries):
    return {e["rss_id"]: e for e in entries}


def zone_job(armed, *, name="zones", exclude=()):
    # Les repères historiques sont explicitement séparés des dépêches récentes.
    history = historical_documents()
    if not armed:
        return None
    return (
        name,
        ZoneBatch,
        ed.ZONE_PROMPT
        + "\nVise 4 à 6 pays distincts si documentés. Les nombres doivent être présents dans les pièces citées. Priorité aux faits récents et au contexte vérifiable.",
        dict(
            articles=list(map(ed.public_article, armed)),
            contexte_historique=list(map(ed.public_article, history.values())),
            exclus=list(exclude),
        ),
        {"conflict_zones": {**as_map(armed), **history}},
    )


def conflict_lot(armed, offset=0, excluded_codes=()):
    # Regrouper les dépêches documentant un même pays afin de donner à Gemini
    # suffisamment de matière pour un dossier de 450 caractères, puis diversifier.
    by_country = {}
    for e in latest(armed, len(armed)):
        for cc in country_mentions(e["title"], e["summary"]):
            if cc not in excluded_codes:
                by_country.setdefault(cc, []).append(e)
    # Favoriser les dossiers avec plusieurs pièces et au moins un article récent.
    ordered = sorted(
        by_country,
        key=lambda cc: (
            len(by_country[cc]) >= 2,
            len({r["source"] for r in by_country[cc]}),
            by_country[cc][0]["published_iso"],
            cc,
        ),
        reverse=True,
    )
    used = set()
    out = []
    for cc in ordered[:12]:
        # Ne pas saturer le corpus avec les quatre mêmes articles internationaux.
        candidates = [e for e in by_country[cc] if e["rss_id"] not in used]
        for e in candidates[:4]:
            out.append(e)
            used.add(e["rss_id"])
        if len(out) >= 40:
            break
    rest = [
        e
        for e in armed
        if e["rss_id"] not in used
        and not (
            country_mentions(e["title"], e["summary"])
            and country_mentions(e["title"], e["summary"]) <= set(excluded_codes)
        )
    ]
    out += latest(rest, 60)[offset : offset + max(0, 48 - len(out))]
    return out[:48]


def jobs(world, france, past, now):
    fresh = [r for r in world if recent(r["published_iso"], now, 48)]
    if fresh:
        general = [e for e in fresh if not hints(e)]
        daily = latest(general or fresh, 32)
        older = latest([e for e in world + past if e not in fresh], 16)
        yield global_job(
            "world",
            "Propose 10 à 15 sujets majeurs répartis entre les continents et 3 à 5 tendances si documentées.",
            daily,
            list({e["rss_id"]: e for e in older + past[:8]}.values()),
        )
        for area in REGION_QUOTAS:
            if area == "Océanie":
                continue
            batch = regional_lot(fresh, area, 24)
            extra = ""
            if area == "Asie-Pacifique":
                batch += [e for e in regional_lot(fresh, "Océanie", 6) if e not in batch]
                extra = " Ajoute un fait en Océanie si score au moins 3."
            if batch:
                yield global_job(
                    "region." + area,
                    f"weekly_facts vide. Propose 6 à 8 événements distincts dont le lieu est en {area}. Ne déduis pas le lieu de la rubrique du journal."
                    + extra,
                    batch,
                    [],
                )
    if france:
        france = latest(france, 48)
        yield (
            "france",
            FrenchBatch,
            ed.FR_PROMPT,
            [dict(ed.public_article(e), local=ed.local(e["source"])) for e in france],
            {"france_facts": as_map(france)},
        )
    armed = list(
        as_map(
            [e for e in world + past if ed.armed_report(e) and recent(e["published_iso"], now, 168)]
        ).values()
    )
    if armed and os.getenv("ATLAS_SEPARE") != "1":
        yield zone_job(conflict_lot(armed))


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
    baseline = list(old["daily_facts"])
    world = [e for e in items if e["rss_id"].startswith("W") and recent(e["published_iso"], now, 168)]
    france = [e for e in items if e["rss_id"].startswith("F") and recent(e["published_iso"], now, 24)]
    enhanced = getattr(api, "globe35", False)
    live_world = any(recent(e["published_iso"], now, 48) for e in world)
    ev = json.loads(ledger.get("proofs35") or "[]") if enhanced else []
    past = archive_world(ledger, world, now)
    # Les archives RSS encore fraîches peuvent compléter un fil indisponible.
    world = list(as_map(past + world).values())
    editor = None
    if enhanced:
        evidence = {canonical(e["url"]): e for e in ev + world if recent(e["published_iso"], now, 48)}
        editor = Editor(ledger, api, list(evidence.values()), now)
    if not world and not france:
        raise ValueError("Aucune dépêche datée et exploitable. Fichier conservé.")
    first = bool(storage.deficits(old["daily_facts"]))
    staged = storage.previous(json.loads(ledger.get("draft3") or "{}"), now)
    for section in SECTIONS:
        for i, row in enumerate(staged[section]):
            row["_id"] = f"draft-{section}-{i}"
    saved_reserve = storage.previous({"daily_facts": json.loads(ledger.get("reserve32") or "[]")}, now)[
        "daily_facts"
    ]
    already = {canonical(f["url"]) for f in old["daily_facts"] + staged["daily_facts"]}
    saved_reserve = [f for f in saved_reserve if canonical(f["url"]) not in already]
    for i, row in enumerate(saved_reserve):
        row["_id"] = f"reserve-{i}"
    staged["daily_facts"] += saved_reserve
    previous = {k: old[k] + staged[k] for k in SECTIONS}
    approved = {k: list(staged[k]) for k in SECTIONS}
    pending_review = []
    serial = 0
    attempted = False
    world_cached = False
    accepted_count = Counter()
    now_s = now.timestamp()

    def refresh_now():
        nonlocal now
        now = max(now, datetime.fromtimestamp(ledger.now(), timezone.utc))

    history = json.loads(ledger.get("history") or "{}")
    cache_pending = {}
    fresh = [r for r in world if recent(r["published_iso"], now, 48)]

    def world_rows():
        return merge_news(old["daily_facts"], approved["daily_facts"], now)

    def france_rows():
        return merge_news(old["france_facts"], approved["france_facts"], now, france=True)

    def zone_rows():
        return merge_zones(old["conflict_zones"], approved["conflict_zones"], now, history)

    def remaining():
        return storage.deficits(world_rows())

    def review_entries(entries, limit):
        nonlocal serial
        for start in range(0, len(entries), 22):
            group = entries[start : start + 22]
            if api.used >= limit:
                pending_review.extend(group)
                continue
            for section, row, model in group:
                serial += 1
                row["_id"] = f"R{serial}"
            # Versions exactes des documents attachés à la génération. Si un
            # RSS a changé entre deux lots, traiter les versions séparément.
            materials = {}
            consistent = []
            for entry in group:
                _, row, _ = entry
                evidence = row["_materials"]
                if any(k in materials and materials[k] != v for k, v in evidence.items()):
                    pending_review.append(entry)
                    continue
                materials.update(evidence)
                consistent.append(entry)
            chunk = ed.review(api, consistent, previous, materials, unresolved=pending_review, limit=limit)
            refresh_now()
            for section, rows in chunk.items():
                approved[section].extend(rows)
                previous[section].extend(rows)
                accepted_count[section] += len(rows)
            for _, row, _ in group:
                if row.get("_batch") and any(row is r for rows in chunk.values() for r in rows):
                    key, digest = row["_batch"]
                    cache_pending[key] = digest

    def generate(job, limit, *, retry=False):
        nonlocal attempted, world_cached
        name, kind, prompt, docs, allowed = job
        digest = fingerprint(["3.5" if enhanced else "3.2", prompt, docs])
        cache_key = "batch." + name
        if not (force or retry):
            if not first and ledger.get(cache_key) == digest:
                world_cached |= kind is GlobalBatch
                return []
            last = float(ledger.get("attempt.32." + name) or 0)
            if now_s - last < (7200 if name == "zones" else 900):
                return []
        if kind in api.disabled_kinds:
            return []
        status = ledger.status(api.flash)
        if status["remaining"] <= 1 or api.used + 2 > limit:
            return []
        if status["pause_until"] and status["pause_until"] - ledger.now() > min(65, api.wait_budget):
            logging.warning("Flash Lite suspendu ; lot %s reporté", name)
            api.failed = True
            return []
        if enhanced:
            api.phase = (
                "france"
                if name.startswith("france")
                else "complement"
                if name.startswith("rescue")
                else "monde"
            )
        attempted = True
        ledger.put("attempt.32." + name, str(now_s))
        logging.info("Lot %s", name)
        resp = api.call(kind, prompt, docs, conflicts=(kind is ZoneBatch), limit=limit)
        refresh_now()
        if not resp:
            return []
        batch = []
        for section, evidence in allowed.items():
            if (name.startswith("region.") or name.startswith("rescue")) and section == "weekly_facts":
                continue
            rows = ed.candidates(section, resp.get(section), evidence, now)
            raw = resp.get(section)
            logging.info(
                "%s · %s · %d fiches recevables sur %s",
                name,
                section,
                len(rows),
                len(raw) if isinstance(raw, list) else "tableau absent",
            )
            for _, row, model in rows:
                row["_batch"] = (cache_key, digest)
                ids = {p.source_id for p in model.evidence} | set(getattr(model, "history_ids", []))
                row["_materials"] = {k: evidence[k] for k in ids}
            batch.extend(rows)
        return batch

    # Les contenus non relus (429, 503 ou limite) ne sont jamais publiables.
    # Les relire avant de demander à Gemini de les recréer.
    saved = json.loads(ledger.get("pending31") or "{}")
    replay = []
    for pack in saved.get("entries", []):
        section = pack.get("section")
        if section not in SECTIONS or (section == "conflict_zones" and os.getenv("ATLAS_SEPARE") == "1"):
            continue
        evidence = pack.get("articles", {})
        rows = ed.candidates(section, [pack.get("model")], evidence, now)
        if rows:
            for _, row, model in rows:
                ids = {p.source_id for p in model.evidence} | set(getattr(model, "history_ids", []))
                row["_materials"] = {k: evidence[k] for k in ids}
            replay.extend(rows)
    if replay:
        logging.info("Reprise de %d fiches en attente de relecture", len(replay))
        review_entries(replay, min(api.max_calls, 3))

    all_jobs = list(jobs(world, france, past, now))
    batches = []
    # Réserve des appels pour les autres rubriques et les compléments post-fusion.
    initial_limit = max(0, api.max_calls - 12)
    initial_review_limit = max(0, api.max_calls - 9)
    partial = first and bool(staged["daily_facts"] or approved["daily_facts"])
    missing = remaining()
    for job in all_jobs:
        name = job[0]
        if name != "world" and not name.startswith("region."):
            continue
        if partial and (
            (name.startswith("region.") and name[7:] not in missing)
            or (name == "world" and len(staged["weekly_facts"]) >= 3)
        ):
            continue
        batches += generate(job, initial_limit)
    review_entries(batches, initial_review_limit)

    zones = next((j for j in all_jobs if j[0] == "zones"), None)
    fr = next((j for j in all_jobs if j[0] == "france"), None)
    if fr:
        review_entries(generate(fr, api.max_calls - 6), api.max_calls - 6)
    if zones:
        review_entries(generate(zones, api.max_calls - 4), api.max_calls - 4)

    def reconcile():
        if editor is None:
            return
        refresh_now()
        if not hasattr(editor, "initial_selection"):
            editor.initial_selection = world_rows()
        editor.run(old["daily_facts"], approved["daily_facts"], now)
        refresh_now()
        previous["daily_facts"] = old["daily_facts"] + approved["daily_facts"]

    reconcile()
    # Comble les déficits réellement constatés APRÈS fusion.
    # Chaque appel vise une région précise (ou deux s'il ne reste qu'un créneau).
    offsets = Counter()
    tried_urls = set()
    extractive_tried = set()

    def try_extract(limit):
        if api.used >= limit:
            return
        current = world_rows()
        missing = storage.deficits(current)
        if not missing:
            return
        batch = proposals(fresh, missing, current, now, extractive_tried)
        if batch:
            extractive_tried.update(canonical(r["url"]) for _, r, _ in batch)
            logging.info("Complément RSS · %d candidats à relire · %s", len(batch), missing)
            review_entries(batch, limit)
            reconcile()

    rescue = attempted or replay or (editor and (editor.changed or storage.deficits(world_rows())))
    for attempt in range((8 if enhanced else 4) if rescue else 0):
        current = world_rows()
        missing = storage.deficits(current)
        # Garder deux tentatives pour un dossier de conflit détaillé si aucun
        # n'a encore pu être validé et que du matériel source existe.
        reserve = 2 if zones and not zone_rows() else 0
        limit = api.max_calls - reserve
        if attempt == 2:
            try_extract(limit)
            current = world_rows()
            missing = storage.deficits(current)
        if not missing or api.used + 2 > limit:
            break
        used = set().union(*(urls(f) for f in current)) if current else set()
        free = [r for r in fresh if recent(r["published_iso"], now, 48) and canonical(r["url"]) not in used]
        focus = []
        selected = sorted(missing, key=lambda a: (offsets[a], -missing[a], a))
        selected = selected[:2] if api.max_calls - api.used - reserve < 4 else selected[:1]
        for area in selected:
            pool = [r for r in free if canonical(r["url"]) not in tried_urls]
            lot = regional_lot(pool, area, 18 if len(selected) == 1 else 10)
            if not lot:
                lot = regional_lot(free, area, 18, offsets[area] * 12)
            offsets[area] += 1
            focus += lot
        focus = list(as_map(focus).values())
        if not focus:
            break
        tried_urls.update(canonical(r["url"]) for r in focus)
        demand = {a: missing[a] for a in selected}
        logging.info("Complément Monde · %s · candidats %d", demand, len(focus))
        job = global_job(
            "rescue." + str(sum(offsets.values())),
            f"weekly_facts vide. Manques par région {demand}. Pour chaque région demandée, propose {max(demand.values()) + 3} candidats distincts et documentés. N'utilise pas les sujets exclus. Réponds compact, evidence.source_id obligatoire, quote facultatif.",
            focus,
            [],
        )
        job[3]["exclus"] = [r["title"] for r in current]
        usage = api.used
        review_entries(generate(job, limit, retry=True), limit)
        reconcile()
        if api.used == usage:
            break

    # Une seule relecture compacte peut sauver les faits issus directement
    # des RSS lorsque les générations de texte échouent.
    if rescue:
        try_extract(api.max_calls - (2 if zones and not zone_rows() else 0))
    # Les budgets restants servent aux dossiers français et aux conflits.
    if (attempted or replay) and zones and len(zone_rows()) < 6 and api.used + 2 <= api.max_calls:
        armed = [e for e in world if ed.armed_report(e) and recent(e["published_iso"], now, 168)]
        skip = [z["country"] for z in zone_rows()]
        job = zone_job(
            conflict_lot(armed, offset=6, excluded_codes={z["country_code"] for z in zone_rows()})
            or conflict_lot(armed),
            name="zones.complement",
            exclude=skip,
        )
        if job:
            logging.info("Complément conflits · recherche de dossiers documentés")
            # Reformulation plutôt que suppression automatique de chiffres.
            job = (
                job[0],
                job[1],
                job[2]
                + " Reprends les dossiers incomplets : utilise plusieurs articles, omets les chiffres et dates non présents dans tes pièces. N'utilise les repères historiques que via history_ids. Résumé 450 caractères minimum.",
                job[3],
                job[4],
            )
            review_entries(generate(job, api.max_calls, retry=True), api.max_calls)
    if fr and api.used + 2 <= api.max_calls:
        counts = Counter(f["category"] for f in france_rows())
        need = {
            "importante": FRANCE_IMPORTANT_QUOTA - counts["importante"],
            "fait_divers": FRANCE_FAITS_DIVERS_QUOTA - counts["fait_divers"],
        }
        # Un complément lors d'une vraie génération, pas à chaque passage identique.
        if attempted and any(n > 0 for n in need.values()):
            used = {canonical(r["url"]) for f in france_rows() for r in f["source_refs"]}
            lot = latest([e for e in france if canonical(e["url"]) not in used], 36)
            if lot:
                job = (
                    "france.complement",
                    FrenchBatch,
                    ed.FR_PROMPT + f"\nComplément : {need}. Exclus les événements déjà sélectionnés.",
                    dict(
                        articles=[dict(ed.public_article(e), local=ed.local(e["source"])) for e in lot],
                        exclus=[f["title"] for f in france_rows()],
                    ),
                    {"france_facts": as_map(lot)},
                )
                review_entries(generate(job, api.max_calls, retry=True), api.max_calls)

    # Journaliser et enregistrer les résultats intermédiaires même lorsque les
    # quotas ou le contrôle strict du globe empêchent la publication.
    records = []
    seen = set()
    for section, row, model in pending_review:
        raw = model.model_dump()
        key = fingerprint([section, raw])
        if key in seen:
            continue
        seen.add(key)
        records.append(dict(section=section, model=raw, articles=row["_materials"]))
    ledger.put("pending31", json.dumps({"entries": records[:100]}, ensure_ascii=False))
    refresh_now()
    weekly = next(
        (
            valid
            for group in (
                approved["weekly_facts"][len(staged["weekly_facts"]) :],
                staged["weekly_facts"],
                old["weekly_facts"],
            )
            if (valid := [f for f in group if storage.valid_item("weekly_facts", f, now)])
        ),
        [],
    )
    results = {
        "daily_facts": world_rows(),
        "france_facts": france_rows(),
        "weekly_facts": indexed(weekly[:5]),
        "conflict_zones": zone_rows(),
    }
    reserve_rows = merge_news(old["daily_facts"], approved["daily_facts"], now, reserve=True)
    if editor:
        needed = {url for row in reserve_rows + results["daily_facts"] for url in urls(row)}
        ledger.put(
            "proofs35",
            json.dumps([evidence[k] for k in sorted(needed) if k in evidence], ensure_ascii=False),
        )
    ledger.put("reserve32", json.dumps(reserve_rows, ensure_ascii=False))
    logging.info("Réserve Monde vérifiée · %d candidats au total", len(reserve_rows))
    for section, rows in results.items():
        logging.info(
            "%s · %d nouvelles approuvées · %d publiables après fusion",
            section,
            accepted_count[section],
            len(rows),
        )
    logging.info("Monde par région · %s", dict(Counter(f["region"] for f in results["daily_facts"])))
    if storage.deficits(results["daily_facts"]) or (
        os.getenv("ATLAS_SEPARE") != "1"
        and obj["conflict_zones"]
        and not results["conflict_zones"]
        and any(
            recent(z.get("published_at"), now, 168) for z in obj["conflict_zones"] if isinstance(z, dict)
        )
    ):
        ledger.put("draft3", json.dumps(results, ensure_ascii=False))
        ledger.put("history", json.dumps(history, ensure_ascii=False))
        if storage.deficits(results["daily_facts"]):
            storage.validate(results, now)
        raise ValueError(
            "Aucun dossier de conflit détaillé pour remplacer les fiches courtes encore récentes. Brouillon enregistré, fichier conservé."
        )

    if (
        not (editor and editor.changed)
        and not any(approved.values())
        and (api.failed or attempted and (batches or pending_review))
    ):
        raise ValueError("Aucune fiche approuvée. Fichier et horodatages conservés.")
    stamps = obj.get("section_updated_at") or {}
    updated = {s: stamps.get(s) for s in SECTIONS}
    changed_sections = []
    for s, rows in results.items():
        if s == "daily_facts" and editor:
            modified = changed(baseline, rows) or len(rows) != len(baseline)
        else:
            modified = approved[s] and changed(old[s], rows)
        if modified:
            updated[s] = now.isoformat()
            changed_sections.append(s)
    # Le contrôle d'une édition inchangée n'est pas une nouvelle publication de ses articles.
    checked = (
        enhanced
        and live_world
        and (world_cached or accepted_count["daily_facts"] > 0)
        and not api.failed
        and not pending_review
    )
    if changed_sections or checked:
        payload = dict(
            schema_version=2,
            updated_at=now.strftime("%d/%m/%Y %H:%M UTC") if changed_sections else obj.get("updated_at"),
            section_updated_at=updated,
            geo_attribution=CREDIT,
            **results,
        )
        if enhanced:
            if checked or "daily_facts" in changed_sections:
                payload["globe_checked_at"] = now.isoformat()
            elif obj.get("globe_checked_at"):
                payload["globe_checked_at"] = obj["globe_checked_at"]
        if not changed_sections:
            # Préserver les fiches et dates originales sauf expirations.
            unchanged = storage.previous(obj, now)
            payload = {
                **obj,
                **{s: indexed(unchanged[s]) for s in SECTIONS},
                "globe_checked_at": now.isoformat(),
            }
        storage.publish(dest, payload, now)
        if "daily_facts" in changed_sections and editor and hasattr(editor, "initial_selection"):
            previous_urls = set().union(*(urls(f) for f in editor.initial_selection))
            selected = results["daily_facts"]
            logging.info(
                "Globe publié · %d fiches dont %d synthèses · %d nouvelles places attribuées par rapport à la sélection avant comparaison",
                len(selected),
                sum(f.get("editorial_mode") == "fusion" for f in selected),
                sum(not (urls(f) & previous_urls) for f in selected),
            )
        ledger.put("draft3", "{}")
        ledger.put("history", json.dumps(history, ensure_ascii=False))
        if changed_sections:
            logging.info("Mise à jour de %s", ", ".join(changed_sections))
        else:
            logging.info("Globe contrôlé · édition inchangée, dates des articles conservées")
    for k, digest in cache_pending.items():
        ledger.put(k, digest)
    return bool(changed_sections) or checked or maintain(dest, obj, storage.previous(obj, now), now)
