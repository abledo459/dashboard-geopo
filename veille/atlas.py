"""Publication autonome de la carte. Les coordonnées ne sont jamais fournies par le modèle."""

import argparse
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field
from shapely import Point, Polygon, maximum_inscribed_circle, unary_union

from . import registre
from .config import data_paths, limits
from .gemini import Gemini
from .geography import contains, divisions, norm
from .quota import Ledger, day
from .rss import canonical, recent
from .schemas import Review, Short, Strict
from .storage import atomic

ROOT = Path(".")


def load(name):
    return json.loads((ROOT / (name + ".json")).read_text(encoding="utf8"))


class Update(Strict):
    ref: Short
    event: Short
    date_iso: str
    quote: Short
    region: str
    change: Literal["extension", "retrait", "aucun"]
    origin: str
    ratings: list[int] = Field(min_length=5, max_length=5)


class Batch(Strict):
    updates: list[Update] = Field(max_length=32)


PROMPT = """Pour chaque ref pertinente, extrais en français une évolution du conflit en 180 caractères maximum. Écarte les textes insuffisants, hors sujet et les simples rappels. quote = extrait littéral de 12 à 190 caractères. date_iso = date de l'événement YYYY-MM-DD seulement si attestée, sinon chaîne vide. origin = rédaction originale ou agence identifiée, sinon vide. change = extension ou retrait seulement si le texte atteste une évolution durable de la zone de violences, jamais pour un incident isolé, sinon aucun. region = nom exact d'une division administrative explicitement citée ou vide. ratings = cinq niveaux pour conséquences humanitaires, intensité persistante, implication internationale, régionalisation, effet économique mondial. Pour chaque niveau, -1 si inconnu, 0 si explicitement négligeable, 1 si limité, 2 si majeur documenté. N'attribue aucune note par défaut."""
CHECK = """Pour chaque id retourne supported=true uniquement si le texte source confirme l'intégralité de la proposition, sa pertinence pour le dossier, la date éventuelle, les chiffres et les niveaux autres que -1. Toute extension ou tout retrait exige une évolution géographique durable explicite et une origine éditoriale indépendante identifiée. Rejette les reprises d’agence pour les changements de zone. same_as doit être vide sauf doublon."""


def family(url):
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    for suffix, group in [
        ("rfi.fr", "fmm"),
        ("france24.com", "fmm"),
        ("bbc.co.uk", "bbc"),
        ("bbc.com", "bbc"),
        ("lemonde.fr", "lemonde"),
        ("un.org", "onu"),
    ]:
        if host == suffix or host.endswith("." + suffix):
            return group
    return ".".join(host.split(".")[-2:])


def enrich(obj, state, api, now):
    if not api:
        return
    ledger = api.ledger
    key = "atlas34-" + str(day(ledger.now()))
    api.max_calls = max(0, 7 - int(ledger.get(key) or 0))
    if api.max_calls < 2:
        return
    seen = set(state.get("seen", []))
    pending = []
    for z in obj["dossiers"]:
        for n, s in enumerate(
            [
                s
                for s in z["archive"]
                if s["kind"] == "press"
                and recent(s["published_at"], now, 168)
                and z["id"] + " " + s["url"] not in seen
            ][:4]
        ):
            pending.append((n, z, s))
    pending.sort(key=lambda t: (t[0], not t[1]["core"]))
    docs = {
        str(i): dict(
            ref=str(i),
            dossier=z["title"],
            source=s["source"],
            date_publication=s["date"],
            article=s["event"] + " " + s.get("extract", ""),
        )
        for i, (_, z, s) in enumerate(pending[:32])
    }
    if not docs:
        return
    try:
        result = api.call(Batch, PROMPT, list(docs.values()), conflicts=True)
        if not result:
            return
        items = {}
        for v in result.get("updates", []):
            try:
                u = Update.model_validate(v)
                doc = docs[u.ref]
                if (
                    len(u.quote) < 12
                    or u.quote not in doc["article"]
                    or any(n not in [-1, 0, 1, 2] for n in u.ratings)
                ):
                    continue
                if u.date_iso and (
                    not re.fullmatch(r"\d{4}-\d{2}-\d{2}", u.date_iso)
                    or not recent(u.date_iso, now, 183 * 24)
                    or date.fromisoformat(u.date_iso) > date.fromisoformat(doc["date_publication"])
                ):
                    continue
                if re.search("[<>]", u.event) or not set(re.findall(r"\d+", u.event)) <= set(
                    re.findall(r"\d+", doc["article"])
                ):
                    continue
                items[u.ref] = dict(id=u.ref, document=doc, proposal=u.model_dump())
            except (ValueError, TypeError, KeyError):
                continue
        if not items:
            return
        result = api.call(Review, CHECK, list(items.values()))
        if not result:
            return
        decisions = Review.model_validate(result).decisions
        if len(set(d.id for d in decisions)) != len(decisions):
            return
        seen.update(z["id"] + " " + s["url"] for _, z, s in pending[:32])
        for d in decisions:
            if d.id not in items:
                continue
            _, z, s = pending[int(d.id)]
            seen.add(z["id"] + " " + s["url"])
            if not d.supported or d.same_as:
                continue
            v = items.pop(d.id)["proposal"]
            s.update(
                kind="review",
                event=v["event"],
                date=v["date_iso"] or s["date"],
                event_date=v["date_iso"],
                ratings=v["ratings"],
                origin=v["origin"],
                region=v["region"],
                change=v["change"],
                quote=v["quote"],
            )
        state["seen"] = sorted(
            seen.intersection({z["id"] + " " + s["url"] for z in obj["dossiers"] for s in z["archive"]})
        )
    finally:
        ledger.put(key, str(int(ledger.get(key) or 0) + api.used))


def confirmed(rows, change, now):
    valid = []
    for s in rows:
        if (
            s["kind"] != "review"
            or not s.get("origin")
            or s.get("change") != change
            or not recent(s["published_at"], now, 60 * 24)
        ):
            continue
        if norm(s["origin"]) in ("afp", "reuters", "ap", "associated press", "inconnue", "unknown"):
            continue
        if not contains(s.get("quote"), s.get("region")):
            continue
        if any(
            family(x["url"]) == family(s["url"])
            or norm(x["origin"]) == norm(s["origin"])
            or norm(x["quote"]) == norm(s["quote"])
            for x in valid
        ):
            continue
        valid.append(s)
    if len(valid) < 3:
        return []
    days = sorted(date.fromisoformat(s["published_at"][:10]) for s in valid)
    return valid if (days[-1] - days[0]).days >= (7 if change == "extension" else 30) else []


def redraw(g, z, now):
    old = Polygon(g["points"])
    for region in sorted({norm(s.get("region")) for s in z["archive"]} - {""}):
        group = [
            s
            for s in z["archive"]
            if norm(s.get("region")) == region and s["published_at"][:10] > g["revised"]
        ]
        matches = [
            (cc, names, p) for cc in z["codes"] for names, p in divisions(cc) if region in map(norm, names)
        ]
        if len({(cc, tuple(names)) for cc, names, p in matches}) != 1:
            continue
        boundary = unary_union([p for _, _, p in matches])
        for change in ["extension", "retrait"]:
            evidence = confirmed(group, change, now)
            if not evidence or any(
                s.get("change") in ("extension", "retrait") and s.get("change") != change for s in group
            ):
                continue
            candidate = old.union(boundary) if change == "extension" else old.difference(boundary)
            if candidate.geom_type != "Polygon" or candidate.is_empty or candidate.interiors:
                continue
            ratio = candidate.area / old.area
            if abs(1 - ratio) < 0.1 or not 0.55 <= ratio <= 1.6:
                continue
            options = [candidate.simplify(candidate.area**0.5 * i / 500) for i in range(1, 151)]
            options = [
                q
                for q in options
                if q.is_valid
                and 12 <= len(q.exterior.coords) - 1 <= 20
                and q.symmetric_difference(candidate).area < candidate.area * 0.08
            ]
            if not options:
                continue
            q = min(options, key=lambda q: abs(len(q.exterior.coords) - 17))
            pts = [[round(x, 5), round(y, 5)] for x, y in list(q.exterior.coords)[:-1]]
            q = Polygon(pts)
            if (
                not q.is_valid
                or abs(q.area / old.area - 1) < 0.1
                or (change == "extension") != (q.area > old.area)
            ):
                continue
            g["history"].append(
                dict(
                    points=g["points"],
                    revised=g["revised"],
                    change=change,
                    region=region,
                    sources=[s["url"] for s in evidence],
                )
            )
            g.update(
                points=pts,
                center=list(maximum_inscribed_circle(q).coords[0]),
                revised=now.date().isoformat(),
            )
            return True
    return False


def rank(rows, state, now):
    month = now.strftime("%Y-%m")
    if state.get("month") == month:
        return
    scores = {}
    for z in rows:
        facts = [
            s
            for s in z["archive"]
            if s.get("ratings") and s["kind"] == "review" and recent(s["published_at"], now, 90 * 24)
        ]
        levels = [max((s["ratings"][i] for s in facts), default=-1) for i in range(5)]
        total = None
        if min(levels) >= 0 and len({family(s["url"]) for s in facts}) >= 2:
            total = sum(a * b / 2 for a, b in zip(levels, [30, 25, 20, 15, 10]))
        scores[z["id"]] = dict(total=total, levels=levels, sources=[s["url"] for s in facts])
    choices = [
        z["id"]
        for z in rows
        if not z["core"] and scores[z["id"]]["total"] is not None and scores[z["id"]]["total"] >= 50
    ]
    choices.sort(key=lambda k: -scores[k]["total"])
    chosen = [k for k in state.get("chosen", []) if k in choices]
    streak = {}
    for k in choices:
        if k in chosen:
            continue
        if len(chosen) < 5:
            chosen.append(k)
            continue
        weak = min(chosen, key=lambda j: scores[j]["total"])
        if scores[k]["total"] - scores[weak]["total"] >= 10:
            pair = k + ">" + weak
            streak[pair] = state.get("streak", {}).get(pair, 0) + 1
            if streak[pair] >= 2:
                chosen[chosen.index(weak)] = k
    state.update(month=month, chosen=chosen, scores=scores, streak=streak)


def publish(obj, g, state, now):
    week = now.strftime("%G-%V")
    rank(obj["dossiers"], state, now)
    selected = []
    for z in obj["dossiers"]:
        ident = z["id"]
        geo = g[ident]
        if state.get("week") != week:
            redraw(geo, z, now)
            reviewed = [
                s for s in z["archive"] if s["kind"] == "review" and recent(s["published_at"], now, 90 * 24)
            ]
            if reviewed:
                state.setdefault("context", {})[ident] = reviewed[0]
        if not z["core"] and ident not in state["chosen"]:
            continue
        clean = {k: v for k, v in z.items() if k not in ("archive", "milestones", "codes", "ucdp", "core")}
        steps = []
        for s in z["archive"]:
            if not recent(s["published_at"], now, 183 * 24):
                continue
            if s["kind"] == "ucdp" and any(x["kind"] == "ucdp" for x in steps):
                continue
            if any(x["event"] == s["event"] for x in steps):
                continue
            steps.append(
                {
                    k: s[k]
                    for k in [
                        "kind",
                        "date",
                        "event",
                        "source",
                        "url",
                        "published_at",
                        "actors",
                        "event_date",
                    ]
                    if k in s
                }
            )
        steps.sort(key=lambda s: (s["kind"] != "press", s["date"]), reverse=True)
        clean["recent_timeline"] = steps[:5]
        clean["evolution"] = max(
            (s.get("event_date") or (s["date"] if s["kind"] == "ucdp" else "") for s in steps), default=""
        )
        context = state.get("context", {}).get(ident)
        if context and recent(context["published_at"], now, 90 * 24):
            clean["summary"] += (
                " Le "
                + date.fromisoformat(context["published_at"][:10]).strftime("%d/%m/%Y")
                + ", "
                + context["source"]
                + " a publié cette information. "
                + context["event"]
            )
            clean["source_refs"] = z["source_refs"] + [dict(source=context["source"], url=context["url"])]
        clean.update(
            lon=geo["center"][0],
            lat=geo["center"][1],
            geometry_kind="polygon",
            zone_polygon=dict(type="Polygon", coordinates=[geo["points"] + [geo["points"][0]]]),
            revised=geo["revised"],
        )
        selected.append(clean)
    state["week"] = week
    return dict(version=2, checked_at=obj["checked_at"], dossiers=selected)


def check(out, now):
    catalog = load("conflict_catalog")
    core = {r["id"] for r in catalog if r["core"]}
    rows = out["dossiers"]
    ids = {r["id"] for r in rows}
    if out["version"] != 2 or len(core) != 10 or not core <= ids or not len(rows) == len(ids) <= 15:
        raise ValueError("Sélection incomplète")
    for z in rows:
        p = Polygon(z["zone_polygon"]["coordinates"][0])
        if not (
            p.is_valid
            and p.contains(Point(z["lon"], z["lat"]))
            and 12 <= len(p.exterior.coords) - 1 <= 20
            and len(z["summary"].strip()) >= 450
            and z["type"] in ("international", "intra_national", "insurrection", "regional")
            and date.fromisoformat(z["revised"]) <= now.date()
            and z["source_refs"]
            and all(canonical(r["url"]) for r in z["source_refs"] + z["recent_timeline"])
        ):
            raise ValueError(z["id"])


def run(now, client, api=None, init=False):
    rows = load("conflict_catalog")
    g = load("conflict_geometries")
    state = load("conflict_scores")
    old = state.get("registry") or load("conflicts")
    if init:
        obj = registre.merge(rows, old, {}, [], now)
        obj["checked_at"] = old["checked_at"]
    else:
        obj = registre.refresh(client, rows, old, now, [])
    try:
        enrich(obj, state, api, now)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logging.warning("Analyse non retenue %s", type(exc).__name__)
    # Les extraits RSS ne servent que pendant la relecture.
    for dossier in obj["dossiers"]:
        for entry in dossier["archive"]:
            entry.pop("extract", None)
    state["registry"] = obj
    out = publish(obj, g, state, now)
    check(out, now)
    for name, value in [("conflict_scores", state), ("conflict_geometries", g), ("conflicts", out)]:
        atomic(
            ROOT / (name + ".json"), json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        )
    print(len(out["dossiers"]), "zones publiables")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    now = datetime.now(timezone.utc)
    if args.check:
        check(load("conflicts"), now)
        print("Carte valide")
        return
    _, db = data_paths()
    key = os.getenv("GEMINI_API_KEY")
    ledger = Ledger(db) if key and db.exists() and db.stat().st_size else None
    with httpx.Client(timeout=30, headers={"User-Agent": "BriefingMondial/3.4"}) as client:
        api = Gemini(client, key, ledger, *limits()) if ledger else None
        if not api:
            logging.warning("Clé ou compteurs absents, collecte sans Gemini")
        try:
            run(now, client, api)
        finally:
            if ledger:
                ledger.close()
            print("Tentatives Gemini", api.used if api else 0)


if __name__ == "__main__":
    main()
