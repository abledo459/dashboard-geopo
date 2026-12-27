"""Registre autonome de dossiers. Aucun accès à Gemini ni à son cache."""

import argparse
import csv
import io
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import httpx

from .config import CONFLICT_WIKI_FALLBACKS, WORLD_FEEDS
from .geography import contains
from .rss import canonical, fetch_one, recent
from .storage import atomic, valid_item

INDEX = "https://ucdp.uu.se/downloads/"
PATH = Path("conflicts.json")
CAT = Path(__file__).with_name("data") / "dossiers.json"


def catalog():
    return json.loads(CAT.read_text(encoding="utf-8"))


def links(page):
    found = []
    for href in re.findall(r"""href=["']([^"']+)["']""", page, re.I):
        url = urljoin(INDEX, href)
        if re.fullmatch(re.escape(INDEX) + r"candidateged/GEDEvent_v[0-9_]+\.csv", url, re.I):
            found.append(url)
    return list(dict.fromkeys(found))[:3]


def scan(raw, rows, now, url):
    reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff"), newline=""))
    if not set("country side_a side_b adm_1 type_of_violence date_start date_end".split()).issubset(
        reader.fieldnames or []
    ):
        raise ValueError("Format UCDP inconnu")
    found = {}
    for e in reader:
        if e["type_of_violence"] != "1":
            continue
        d = e["date_end"][:10]
        if not recent(d, now, 183 * 24) or e["date_start"][:7] != d[:7]:
            continue
        for row in rows:
            country, actors, *areas = row["ucdp"]
            a = "Government of " + country if row["id"] != "ua" else "Government of Russia (Soviet Union)"
            if e["country"] != country or e["side_a"] != a or e["side_b"] not in actors.split("|"):
                continue
            if areas and not any(contains(e["adm_1"], x) for x in areas[0].split("|")):
                continue
            previous = found.get((row["id"], d[:7]))
            if previous and previous["published_at"] >= d:
                continue
            found[row["id"], d[:7]] = dict(
                date=d[:7],
                published_at=d,
                source="UCDP Candidate · CSV",
                url=url,
                event="UCDP recense une confrontation impliquant ces acteurs durant ce mois (données provisoires).",
                kind="ucdp",
                actors=e["side_a"] + " / " + e["side_b"],
            )
    return found


def matches(row, title):
    return all(any(contains(title, w) for w in row[key].split("|")) for key in ("place", "topic"))


def merge(rows, old, signals, articles, now, legacy=()):
    previous = {z["id"]: z for z in old.get("dossiers", [])}
    result = []
    for row in rows:
        ident = row["id"]
        prior = previous.get(ident, {})
        data = {k: v for k, v in row.items() if k not in ("place", "topic", "ucdp", "notes")}
        history = prior.get("archive", []) + row.get("notes", [])
        for zone in legacy:
            if str(zone.get("iso_n3")) != row["country_code"] or not valid_item(
                "conflict_zones", zone, now
            ):
                continue
            for event in zone.get("recent_timeline", []):
                if (
                    matches(row, event["event"])
                    and event.get("url", "").startswith("https://")
                    and event.get("published_at")
                ):
                    history = history + [dict(event, kind="review", date=event["published_at"][:10])]
        for item in articles:
            if item["date_kind"] == "published" and matches(row, item["title"]):
                history = history + [
                    dict(
                        kind="press",
                        date=item["published_iso"][:10],
                        published_at=item["published_iso"],
                        event=item["title"],
                        source=item["source"],
                        url=item["url"],
                    )
                ]
        history = history + [s for (key, _), s in signals.items() if key == ident]
        by_key = {}
        for s in history:
            url = canonical(s.get("url"))
            if not url or not recent(s["published_at"], now, 24 * 730):
                continue
            k = s["date"] if s["kind"] == "ucdp" else url
            if k not in by_key or s["kind"] != "press":
                by_key[k] = s
        archive = sorted(by_key.values(), key=lambda x: x["published_at"], reverse=True)
        events = [s for s in archive if recent(s["published_at"], now, 183 * 24)]
        last = next((s for s in events if s["kind"] == "ucdp"), None)
        selected = []
        for s in events:
            if any(s["event"] == a["event"] and s["kind"] != "ucdp" for a in selected):
                continue
            if s["kind"] == "ucdp" and any(a["kind"] == "ucdp" for a in selected):
                continue
            if len(selected) < 5:
                selected.append(s)
        if last and last not in selected:
            selected = selected[:4] + [last]
        # Recomposer chaque semaine les repères anciens à partir des seules pièces relues.
        week = now.strftime("%G-%V")
        milestones = prior.get("milestones", [])
        if old.get("week") != week:
            milestones = [
                s
                for s in archive
                if s["kind"] in ("review", "report") and not recent(s["published_at"], now, 183 * 24)
            ]
            milestones = milestones[: max(0, 10 - len(row["timeline"]))]
        data["milestones"] = milestones
        data["timeline"] = row["timeline"] + list(reversed(milestones))[: max(0, 10 - len(row["timeline"]))]
        data.update(
            geometry_kind="country_point",
            wikipedia_url=CONFLICT_WIKI_FALLBACKS.get(row["country_code"], "")
            if ident != "darfur"
            else "https://fr.wikipedia.org/wiki/Darfour",
            archive=archive[:300],
            recent_timeline=selected,
            signal_month=last["date"] if last else None,
            status="Signal UCDP provisoire · " + last["date"]
            if last
            else "Dossier suivi · activité à confirmer",
        )
        result.append(data)
    return dict(version=1, week=now.strftime("%G-%V"), checked_at=now.isoformat(), dossiers=result)


def validate(obj, now):
    rows = obj["dossiers"]
    ids = [r["id"] for r in rows]
    if not datetime.fromisoformat(obj["checked_at"]).tzinfo:
        raise ValueError("Horodatage incomplet")
    if (
        not ids
        or len(ids) != len(set(ids))
        or set(ids) != {r["id"] for r in catalog()}
        or obj["version"] != 1
    ):
        raise ValueError("Registre incomplet")
    for r in rows:
        if not (
            450 <= len(r["summary"].strip()) <= 1200
            and r["belligerents"]
            and r["title"]
            and -90 <= r["lat"] <= 90
            and -180 <= r["lon"] <= 180
            and r["timeline"]
            and r["source_refs"]
            and (not r["parent"] or r["parent"] in ids)
            and len(r["recent_timeline"]) <= 5
        ):
            raise ValueError(r["id"])
        for s in r["source_refs"] + r["timeline"] + r["archive"] + r["recent_timeline"]:
            if not s["source"] or not canonical(s["url"]).startswith("https://"):
                raise ValueError("Source invalide")
            if "published_at" in s and date.fromisoformat(s["published_at"][:10]) > now.date():
                raise ValueError("Date future")


def refresh(client, rows, old, now, legacy):
    signals = {}
    try:
        urls = links(client.get(INDEX).raise_for_status().text)
        if not urls:
            raise ValueError("Aucune publication CSV trouvée")
        for url in urls:
            try:
                content = client.get(url).raise_for_status().content.decode("utf-8-sig", errors="replace")
                parsed = scan(content, rows, now, url)
                signals.update(parsed)
                print(url, len(parsed), "correspondances dossier/mois")
            except Exception as exc:
                logging.warning("CSV ignoré %s · %s", url, exc)
    except Exception as exc:
        logging.warning("UCDP indisponible · %s", exc)
    feeds = {**WORLD_FEEDS, "ONU Info": "https://news.un.org/feed/subscribe/fr/news/all/rss.xml"}
    with ThreadPoolExecutor(max_workers=8) as pool:
        articles = [
            a
            for batch in pool.map(lambda x: fetch_one(client, *x, "W", now), feeds.items())
            for a in batch
            if a["url"].startswith("https://")
        ]
    if not articles and not signals:
        raise RuntimeError("Aucune collecte exploitable, registre conservé")
    return merge(rows, old, signals, articles, now, legacy)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    old = json.loads(PATH.read_text()) if PATH.exists() else {}
    if args.check:
        validate(old, now)
        print(len(old["dossiers"]), "dossiers conformes")
        return
    path = Path("data.json")
    legacy = json.loads(path.read_text()).get("conflict_zones", []) if path.exists() else []
    with httpx.Client(timeout=30, headers={"User-Agent": "BriefingMondial/3.3"}) as client:
        obj = refresh(client, catalog(), old, now, legacy)
    validate(obj, now)
    atomic(PATH, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    for r in obj["dossiers"]:
        print(r["title"], r["status"], len(r["recent_timeline"]), "repères récents")


if __name__ == "__main__":
    main()
