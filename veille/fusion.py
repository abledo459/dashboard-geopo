"""Comparer les fiches du globe avant sélection, puis valider les synthèses sur le RSS."""

import hashlib
import json
import logging
import re
from collections import Counter
from itertools import combinations
from typing import Literal

from pydantic import Field, ValidationError

from .editorial import digits, public_article
from .geography import norm
from .merge import city_key, parse_score, similarity, sort_key, urls
from .rss import canonical, recent
from .schemas import Decision, Review, Short, Strict


class Pair(Strict):
    id: Short
    relation: Literal["identique", "complement", "distinct", "incertain"]


class Comparison(Strict):
    pairs: list[Pair] = Field(max_length=15)


class Rewrite(Strict):
    id: Short
    title: Short
    analysis: str = Field(min_length=400, max_length=650)
    primary: Short


class Synthesis(Strict):
    stories: list[Rewrite] = Field(max_length=12)


COMPARE = """Décide pour chaque paire de fiches des dernières 48 h. Renvoie son id exact.
identique = même événement même si deux noms de lieux de précision différente (ville/pays).
complement = même événement ou même séquence explicitement reliée, avec des angles supplémentaires, par exemple la reprise des frappes et une précision attribuée sur les missiles employés lors de cette reprise.
Un retour annoncé et les réactions, protestations ou mesures d'arrestation explicitement liées à ce même retour sont un seul sujet complémentaire, même entre sécurité et diplomatie. Ne transforme pas une intention en fait accompli.
distinct = événements indépendants, même dans une ville ou une guerre commune. Vérifie QUI fait QUOI et envers QUI. Deux actions opposées menées par des acteurs différents contre des cibles différentes restent distinctes, même thème et même vocabulaire. Deux décisions économiques et diplomatiques indépendantes restent distinctes.
Une annonce et sa mise à jour sur le même texte législatif sont complémentaires seulement si l'identité du texte et la chronologie sont établies.
incertain = lien temporel ou factuel insuffisant ou contradiction non résolue.
Deux décisions indépendantes de domaines différents dans la même ville restent distinctes. Un événement unique peut être décrit dans deux domaines différents. Même pays, sujet, acteurs ou date ne suffisent jamais à fusionner deux événements."""
WRITE = """Écris en français une fiche par groupe confirmé. id exact, titre précis, analysis de 400 à 650 caractères, primary = rss_id de la source la plus informative. Seuls les documents RSS fournis sont des preuves. Les angles sont des indications de rédaction. Conserve les précisions complémentaires, les attributions (notamment les accusations) et les réserves. Ne confonds pas publication et événement. N'invente aucun chiffre, contexte, enchaînement ou lien de causalité. Aucun balisage. Omettre le groupe si les preuves ne permettent pas cette longueur sans répétition ou si les événements sont distincts."""
VERIFY = """Seules les pièces RSS sont probantes. Pour chaque id, supported=true uniquement si les pièces concernent le même événement ou une même séquence explicitement établie, si chaque groupe d'origine est représenté, si la synthèse restitue les apports complémentaires, conserve les réserves et les attributions dans le titre et le texte et si chaque affirmation, le lieu et la source principale sont justifiés. Refuse les rapprochements spéculatifs, les chronologies contradictoires et les actions opposées de belligérants différents. same_as vide."""


def signature(f):
    fields = [
        "comparison-v37",
        f["title"],
        f["analysis"],
        f["domain"],
        f["country_code"],
        f["location"],
        f["published_at"],
        sorted(urls(f)),
    ]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()[:24]


def unique(raw, field, kind):
    parsed = []
    if not isinstance(raw, dict) or not isinstance(raw.get(field), list):
        return []
    for value in raw[field]:
        try:
            parsed.append(kind.model_validate(value))
        except ValidationError:
            continue
    counts = Counter(x.id for x in parsed)
    return [x for x in parsed if counts[x.id] == 1]


def best(f):
    return (
        parse_score(f["score"]),
        f["published_at"],
        len(urls(f)),
        f.get("editorial_mode") == "fusion",
        f.get("geo_precision") != "pays",
        sort_key(f),
    )


def pair_key(a, b):
    return ":".join(sorted([signature(a), signature(b)]))


def shared_return(a, b):
    """Un même projet de retour, avec personne nommée et réactions explicites."""
    if a["country_code"] != b["country_code"]:
        return False

    def names(f):
        text = f["title"] + " " + f["analysis"]
        if not re.search(r"\b(retour|revenir|rentrer|rentre|rentrera|rapatriement)\b", norm(text)):
            return set()
        # Deux mots consécutifs de nom propre. Ignorer les titres de fonction.
        return {
            norm(name)
            for name in re.findall(r"(?=\b([A-ZÀ-Þ][a-zà-ÿ-]+ [A-ZÀ-Þ][a-zà-ÿ-]+)\b)", text)
            if norm(name)
            not in {
                "premiere ministre",
                "premier ministre",
                "ancien president",
                "ancienne presidente",
                "assemblee nationale",
                "cour supreme",
                "etats unis",
                "union europeenne",
                "nations unies",
                norm(f["location"]),
            }
        }

    return bool(names(a) & names(b)) and any(
        re.search(
            r"\b(arrestation|arreter|contestations?|manifestations?|protestations?|tensions?|heurts|violences?)\b",
            norm(f["title"] + " " + f["analysis"]),
        )
        for f in (a, b)
    )


def opposing_actions(a, b):
    """Garde-fou sur les titres signalant explicitement des auteurs opposés."""

    def actor(f):
        m = re.search(
            r"\b(?:frappes?|bombardements?|attaques?|raids?) (?:aeriennes? |militaires? )?(russes?|ukrainiennes?|americaines?|iraniennes?|israeliennes?|libanaises?|indiennes?|pakistanaises?|turques?|syriennes?|francaises?|britanniques?|chinoises?|yemenites?)\b",
            norm(f["title"]),
        )
        return m[1].rstrip("s") if m else None

    left, right = actor(a), actor(b)
    return bool(left and right and left != right)


class Editor:
    def __init__(self, ledger, api, world, now):
        self.ledger, self.api = ledger, api
        self.docs = {canonical(e["url"]): e for e in world}
        self.cache = {
            k: v for k, v in json.loads(ledger.get("pairs35") or "{}").items() if recent(v[0], now, 48)
        }
        self.attempted = set()
        self.processed = set()
        self.changed = False

    def compare(self, rows, now):
        selected = {canonical(f["url"]) for f in getattr(self, "initial_selection", [])}
        todo = []
        for i, j in combinations(range(len(rows)), 2):
            a, b = rows[i], rows[j]
            if a["country_code"] != b["country_code"] or urls(a) & urls(b):
                continue
            key = pair_key(a, b)
            if key in self.cache or key in self.attempted:
                continue
            if opposing_actions(a, b):
                continue
            score = similarity(a, b)
            priority = (
                shared_return(a, b),
                canonical(a["url"]) in selected and canonical(b["url"]) in selected,
                score >= 80,
                score >= 50,
                city_key(a) == city_key(b),
                score >= 30,
                score,
                min(parse_score(a["score"]), parse_score(b["score"])),
            )
            todo.append((priority, i, j, key))
        todo.sort(reverse=True)
        valid = Counter()
        batches = 0
        for start in range(0, len(todo), 15):
            if self.api.used + 3 > self.api.max_calls:
                break
            ids = {str(n): (i, j, k) for n, (_, i, j, k) in enumerate(todo[start : start + 15])}
            indices = sorted({n for i, j, _ in ids.values() for n in (i, j)})
            docs = dict(
                fiches={
                    str(n): {
                        k: rows[n][k] for k in ("title", "analysis", "location", "published_at", "domain")
                    }
                    for n in indices
                },
                paires={k: [i, j] for k, (i, j, _) in ids.items()},
            )
            self.api.phase = "comparaison"
            before = self.api.used
            result = self.api.call(Comparison, COMPARE, docs)
            batches += int(self.api.used > before)
            self.attempted.update(k for _, _, k in ids.values())
            try:
                pairs = Comparison.model_validate(result, strict=True).pairs
                if Counter(p.id for p in pairs) != Counter(ids.keys()):
                    raise ValueError("Identifiants incomplets ou répétés")
            except ValueError:
                logging.warning("Lot de comparaison ignoré · %d paires sans décision valide", len(ids))
                if not result:
                    break
                continue
            for decision in pairs:
                valid[decision.relation] += 1
                self.cache[ids[decision.id][2]] = [now.isoformat(), decision.relation]
        missing = len(todo) - sum(valid.values())
        logging.info(
            "Comparaison · %d paires demandées · %d lots envoyés · %d identiques · %d complémentaires · %d distinctes · %d incertaines",
            len(todo),
            batches,
            valid["identique"],
            valid["complement"],
            valid["distinct"],
            valid["incertain"],
        )
        if missing:
            logging.warning("Comparaison incomplète · %d paires sans décision", missing)
            print(
                f"::warning title=Comparaison incomplète::{missing} paires sans décision sur {len(todo)}. Vérifier les réponses Gemini et les quotas."
            )
        self.ledger.put("pairs35", json.dumps(self.cache))

    def relation(self, a, b):
        if a["country_code"] != b["country_code"]:
            return "distinct"
        if opposing_actions(a, b):
            return "distinct"
        if signature(a) == signature(b):
            return "identique"
        if urls(a) & urls(b):
            if urls(a) <= urls(b) or urls(b) <= urls(a):
                return "identique"
            return "complement"
        key = pair_key(a, b)
        if key in self.cache:
            return self.cache[key][1]
        if a.get("_same_as") == b.get("_id") or b.get("_same_as") == a.get("_id"):
            return "identique"
        return "identique" if norm(a["title"]) == norm(b["title"]) else "incertain"

    def rewrite(self, groups, now):
        packs = {}
        drafts = {}
        for i, group in enumerate(groups):
            links = sorted(set().union(*(urls(r) for r in group)))
            if any(set(links) == urls(r) for r in group) or len(links) > 8:
                continue
            articles = [self.docs.get(u) for u in links]
            if not all(e and recent(e["published_iso"], now, 48) for e in articles):
                continue
            key = tuple(links)
            if key in self.processed:
                continue
            self.processed.add(key)
            packs[str(i)] = dict(
                id=str(i), angles=[f["title"] for f in group], pieces=[public_article(e) for e in articles]
            )
        for start in range(0, len(packs), 6):
            if self.api.used + 2 > self.api.max_calls:
                break
            batch = dict(list(packs.items())[start : start + 6])
            self.api.phase = "fusion"
            response = self.api.call(Synthesis, WRITE, list(batch.values()))
            check = {}
            for s in unique(response, "stories", Rewrite):
                if s.id not in batch:
                    continue
                docs = batch[s.id]["pieces"]
                if s.primary not in {e["rss_id"] for e in docs}:
                    continue
                text = s.title + " " + s.analysis
                if (
                    len(s.analysis.strip()) < 400
                    or re.search(r"https?://|[<>]", text, re.I)
                    or not digits(text) <= digits(" ".join(d["title"] + " " + d["summary"] for d in docs))
                ):
                    continue
                group = groups[int(s.id)]
                point = max(group, key=lambda f: (f.get("geo_precision") != "pays", best(f)))
                check[s.id] = dict(**batch[s.id], proposal=s.model_dump(), lieu=point["location"])
            if not check:
                continue
            reviewed = self.api.call(Review, VERIFY, list(check.values()))
            for decision in unique(reviewed, "decisions", Decision):
                if not decision.supported or decision.same_as or decision.id not in check:
                    continue
                pack = check[decision.id]
                proposal = pack["proposal"]
                primary = next(d for d in pack["pieces"] if d["rss_id"] == proposal["primary"])
                drafts[int(decision.id)] = (proposal, primary["rss_id"])
        return drafts

    def run(self, old, new, now):
        rows = [
            dict(f, _ids={f["_id"]}, _was_old=was_old)
            for group, was_old in ((old, True), (new, False))
            for f in group
            if recent(f["published_at"], now, 48)
        ]
        rows.sort(key=best, reverse=True)
        # Éliminer les rééditions strictes avant de payer une comparaison.
        pool = []
        for f in rows:
            same = next(
                (x for x in pool if x["country_code"] == f["country_code"] and urls(f) <= urls(x)), None
            )
            if same is not None:
                same["_was_old"] |= f["_was_old"]
                same["_ids"].update(f["_ids"])
            else:
                pool.append(f)
        self.compare(pool, now)
        groups = []
        for f in pool:
            # Toutes les paires doivent être compatibles, sans fusion transitive A-B-C.
            for group in groups:
                if all(self.relation(f, g) in ("identique", "complement") for g in group):
                    group.append(f)
                    break
            else:
                groups.append([f])
        drafts = self.rewrite(groups, now)
        keep_old, keep_new = [], []
        for i, group in enumerate(groups):
            item = max(group, key=best).copy()
            if i in drafts:
                draft, main = drafts[i]
                point = max(group, key=lambda f: (f.get("geo_precision") != "pays", best(f)))
                refs = {canonical(r["url"]): r for f in group for r in f["source_refs"]}
                sources = sorted(refs.values(), key=lambda r: r["published_at"], reverse=True)
                first = sources[0]
                primary = next(r for k, r in refs.items() if self.docs[k]["rss_id"] == main)
                item = dict(
                    point,
                    title=draft["title"],
                    analysis=draft["analysis"].strip(),
                    source_refs=sources,
                    sources=", ".join(dict.fromkeys(r["source"] for r in sources)),
                    url=first["url"],
                    published_at=first["published_at"],
                    primary_url=primary["url"],
                    score=max(group, key=lambda r: parse_score(r["score"]))["score"],
                    editorial_mode="fusion",
                )
                self.changed = True
            elif len(group) > 1:
                if any(self.relation(a, b) == "complement" for a, b in combinations(group, 2)):
                    # Une synthèse rejetée ne doit pas faire disparaître un angle distinct.
                    for f in group:
                        f["_compared"] = True
                        (keep_old if f["_was_old"] else keep_new).append(f)
                    continue
                self.changed = True
            item["_compared"] = True
            (keep_old if all(f["_was_old"] for f in group) else keep_new).append(item)
        logging.info(
            "Globe · %d candidatures retirées par regroupement", len(rows) - len(keep_old) - len(keep_new)
        )
        # Une synthèse refusée ne doit pas libérer deux places pour un même sujet.
        # Conserver les angles séparés en réserve, avec leurs propres sources.
        for f in keep_old + keep_new:
            f["_distinct_city"] = set()
            f["_linked"] = set()
        for a, b in combinations(keep_old + keep_new, 2):
            if a["country_code"] != b["country_code"]:
                continue
            relation = self.relation(a, b)
            if relation in {"identique", "complement"} or shared_return(a, b):
                a["_linked"].add(b["_id"])
                b["_linked"].add(a["_id"])
            elif city_key(a) == city_key(b) and relation == "distinct":
                a["_distinct_city"].add(b["_id"])
                b["_distinct_city"].add(a["_id"])
        old[:] = keep_old
        new[:] = keep_new
        logging.info(
            "Globe · %d fiches, %d synthèses relues, %d fiches après comparaison",
            len(rows),
            len(drafts),
            len(old) + len(new),
        )
