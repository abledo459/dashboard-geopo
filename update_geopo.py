import os
import json
import time
import datetime
import urllib.request
import feedparser
from google import genai
from google.genai import types

# 1. Connexion à l'API Gemini via le Secret GitHub
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])


def generate_with_retry(prompt_text, temperature=0.2, retries=3):
    models = ["gemini-3.5-flash-lite", "gemini-2.5-flash"]
    last_err = None
    for model_name in models:
        for attempt in range(1, retries + 1):
            try:
                return client.models.generate_content(
                    model=model_name,
                    contents=prompt_text,
                    config=types.GenerateContentConfig(temperature=temperature),
                )
            except Exception as e:
                last_err = e
                print(f"[{model_name}] Tentative {attempt}/{retries} échouée : {e}")
                if attempt < retries:
                    time.sleep(5 * attempt)
    raise last_err


def parse_json_response(raw_text):
    raw = (raw_text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1]
    if raw.endswith("```"):
        raw = raw.rsplit("```", 1)[0]
    return json.loads(raw.strip())


def fetch_feed(url, timeout=10):
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "BriefingMondialBot/1.0 (+[https://github.com](https://github.com))"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
        return feedparser.parse(payload)
    except Exception:
        return feedparser.parse(url)


def reindex_ids(items):
    for idx, item in enumerate(items, start=1):
        if isinstance(item, dict):
            item["id"] = idx
    return items


# 2. Horodatage & purge des news existantes
paris_tz = datetime.timezone(datetime.timedelta(hours=1))
now_utc = datetime.datetime.now(datetime.timezone.utc)
now_iso = now_utc.isoformat()
updated_at_str = now_utc.astimezone(paris_tz).strftime("%d %b %Y à %H:%M")

existing_daily = []
existing_france = []
existing_weekly = []

try:
    with open("data.json", "r", encoding="utf-8") as f:
        old_data = json.load(f)

    if isinstance(old_data.get("weekly_facts"), list):
        existing_weekly = old_data["weekly_facts"]

    # --- Filtrage Monde : 48h max ---
    for fact in old_data.get("daily_facts", []):
        if not isinstance(fact, dict):
            continue
        pub_str = fact.get("published_at") or fact.get("published_at_iso")
        if pub_str:
            try:
                pub_dt = datetime.datetime.fromisoformat(pub_str)
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=datetime.timezone.utc)
                age_hours = (now_utc - pub_dt).total_seconds() / 3600.0
                if age_hours <= 48:
                    fact["is_new"] = False
                    existing_daily.append(fact)
                continue
            except Exception:
                pass
        fact["published_at"] = now_iso
        fact["is_new"] = False
        existing_daily.append(fact)

    # --- Filtrage France : 24h max ---
    for fact in old_data.get("france_facts", []):
        if not isinstance(fact, dict):
            continue
        pub_str = fact.get("published_at_iso") or fact.get("published_at")
        if pub_str:
            try:
                pub_dt = datetime.datetime.fromisoformat(pub_str)
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=datetime.timezone.utc)
                age_hours = (now_utc - pub_dt).total_seconds() / 3600.0
                if age_hours <= 24:
                    fact["is_new"] = False
                    existing_france.append(fact)
                continue
            except Exception:
                pass
        fact["is_new"] = False
        existing_france.append(fact)
except Exception as e:
    print(f"Avertissement lecture data.json : {e}")

print(f"News Monde valides (< 48h) : {len(existing_daily)}")
print(f"News France valides (< 24h) : {len(existing_france)}")

# 3. Flux RSS Monde (généralistes + régionaux, sans doublons)
RSS_FEEDS = [
    ("Le Monde", "[https://www.lemonde.fr/international/rss_full.xml](https://www.lemonde.fr/international/rss_full.xml)"),
    ("France 24 Monde", "[https://www.france24.com/fr/monde/rss](https://www.france24.com/fr/monde/rss)"),
    ("France 24 Europe", "[https://www.france24.com/fr/europe/rss](https://www.france24.com/fr/europe/rss)"),
    ("France 24 Afrique", "[https://www.france24.com/fr/afrique/rss](https://www.france24.com/fr/afrique/rss)"),
    ("France 24 Amériques", "[https://www.france24.com/fr/am%C3%A9riques/rss](https://www.france24.com/fr/am%C3%A9riques/rss)"),
    ("France 24 Moyen-Orient", "[https://www.france24.com/fr/moyen-orient/rss](https://www.france24.com/fr/moyen-orient/rss)"),
    ("France 24 Asie-Pacifique", "[https://www.france24.com/fr/asie-pacifique/rss](https://www.france24.com/fr/asie-pacifique/rss)"),
    ("BBC World", "[http://feeds.bbci.co.uk/news/world/rss.xml](http://feeds.bbci.co.uk/news/world/rss.xml)"),
    ("The Guardian", "[https://www.theguardian.com/world/rss](https://www.theguardian.com/world/rss)"),

    # Amérique latine
    ("BBC Latin America", "[https://feeds.bbci.co.uk/news/world/latin_america/rss.xml](https://feeds.bbci.co.uk/news/world/latin_america/rss.xml)"),
    ("The Guardian Americas", "[https://www.theguardian.com/world/americas/rss](https://www.theguardian.com/world/americas/rss)"),
    ("MercoPress", "[https://en.mercopress.com/rss/](https://en.mercopress.com/rss/)"),

    # Asie
    ("BBC Asia", "[https://feeds.bbci.co.uk/news/world/asia/rss.xml](https://feeds.bbci.co.uk/news/world/asia/rss.xml)"),
    ("The Guardian Asia Pacific", "[https://www.theguardian.com/world/asia-pacific/rss](https://www.theguardian.com/world/asia-pacific/rss)"),
    ("NHK World", "[https://www3.nhk.or.jp/rss/news/cat6.xml](https://www3.nhk.or.jp/rss/news/cat6.xml)"),
]

articles = []
seen_links = set()
for source_name, url in RSS_FEEDS:
    feed = fetch_feed(url)
    for entry in feed.entries[:8]:
        title = getattr(entry, "title", "").strip()
        link = getattr(entry, "link", "").strip()
        summary = getattr(entry, "summary", "").strip()
        if title and link.startswith("http") and link not in seen_links:
            seen_links.add(link)
            articles.append(
                f"- [{source_name}] {title} | Lien: {link} | Résumé: {summary[:180]}"
            )

news_block = "\n".join(articles)
existing_block = json.dumps(existing_daily, ensure_ascii=False, indent=2)

# 4. PREMIER APPEL GEMINI : MONDE
prompt = f"""
Tu es un analyste géopolitique senior.
Date et heure actuelles : {updated_at_str} (ISO: {now_iso}).

### 1. News ACTUELLEMENT affichées sur la carte (toutes < 48h, déjà purgées des > 48h) :
{existing_block}

### 2. Nouvelles dépêches RSS fraîchement récupérées :
{news_block}

### TA MISSION :
Construis la nouvelle liste `"daily_facts"` en respectant STRICTEMENT ces quotas par région :
- "Europe" : EXACTEMENT 4 news
- "Afrique" : EXACTEMENT 4 news
- "Amérique du Nord" : EXACTEMENT 3 news
- "Amérique du Sud" : EXACTEMENT 3 news
- "Moyen-Orient" : EXACTEMENT 3 news
- "Asie" : EXACTEMENT 3 news
- "Océanie" : 0 ou 1 news (UNIQUEMENT s'il y a un événement majeur de score >= 3/5)

### ÉCHELLE D'IMPORTANCE (score) :
- 5/5 (Critique) : conflit armé majeur, attaque/frappe, coup d'État, crise nucléaire, décision d'un chef d'État à impact mondial.
- 4/5 (Majeur) : élection nationale majeure, sanctions économiques lourdes, accord/traité international, crise énergétique ou climatique d'ampleur.
- 3/5 (Significatif) : tension diplomatique bilatérale, décision commerciale/tech structurante, mouvement social national important.
- 1/5 à 2/5 (Secondaire) : faits politiques locaux à remplacer dès qu'un sujet >= 3/5 arrive dans la même région.

### RÈGLE DE REMPLACEMENT & BADGE NOUVEAU (`"is_new"`) :
- Pour chaque région, conserve en priorité les news existantes (< 48h) si elles sont toujours d'actualité.
- Une nouvelle dépêche RSS ne remplace une news existante de la même région QUE si son score d'importance est **supérieur ou égal** à celle qu'elle remplace (ou pour combler un slot vide suite à une purge de 48h).
- Si tu **conserves** une news existante : garde EXACTEMENT son champ `"published_at"` d'origine et mets `"is_new": false`.
- Si tu **ajoutes** une nouvelle news issue des RSS : mets `"published_at": "{now_iso}"` et `"is_new": true`.

Synthétise aussi 5 faits marquants de la semaine dans `"weekly_facts"`.

Retourne UNIQUEMENT un objet JSON valide (sans texte avant ni après, sans balises markdown) avec cette structure exacte :
{{
  "updated_at": "{updated_at_str}",
  "daily_facts": [
    {{
      "id": 1,
      "title": "Titre court en français",
      "location": "Ville",
      "region": "Europe",
      "lat": 48.86,
      "lon": 2.35,
      "domain": "Securite",
      "score": "5/5",
      "is_new": true,
      "target_location": "Capitale cible (optionnel, si bilatéral)",
      "target_lat": 55.75,
      "target_lon": 37.62,
      "targets": [
        {{
          "location": "Capitale",
          "lat": 38.90,
          "lon": -77.04
        }}
      ],
      "analysis": "Analyse concise de 3 à 5 lignes en français.",
      "sources": "Nom(s) du média issu des flux RSS.",
      "url": "COPIE_EXACTE_DU_LIEN_RSS",
      "published_at": "{now_iso}"
    }}
  ],
  "weekly_facts": [
    {{
      "id": 1,
      "title": "Titre du fait marquant de la semaine",
      "tag": "Diplomatie · 5/5",
      "analysis": "Analyse concise de 3 à 5 lignes en français."
    }}
  ]
}}

Règles strictes :
- `"region"` doit être UNIQUEMENT l'une de ces valeurs exactes : "Europe", "Afrique", "Amérique du Nord", "Amérique du Sud", "Moyen-Orient", "Asie", "Océanie".
- Classe chaque news dans sa **vraie région géographique** selon le pays et les coordonnées GPS (`lat`/`lon`), et **JAMAIS** selon la nationalité du média RSS (ex. Iran, Israël, Liban, Syrie, Arabie saoudite, Yémen = toujours `"Moyen-Orient"`).
- `"domain"` doit être UNIQUEMENT l'une de ces 5 valeurs exactes : "Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat".
- **Arcs géopolitiques (`target_*` et `targets`) — optionnels** :
  - Si la news est clairement **bilatérale** (ex. frappe de drone russe en Ukraine, accord États-Unis / Chine), renseigne `"target_location"`, `"target_lat"`, `"target_lon"` avec la **capitale** du pays lié (ex. Moscou, Pékin).
  - Si la news implique **plusieurs pays** (ex. sommet du G7, réunion de 4 pays), renseigne `"targets"` avec la liste des **capitales** concernées (`location`, `lat`, `lon`).
  - **LIMITE STRICTE : 8 liaisons maximum.** Si la news impliquerait plus de 8 pays/liaisons (ex. vote à l'ONU, sommet de l'OTAN ou de l'UE à 27), **ne fais aucune liaison** : omets `target_*` et mets `"targets": []`.
- Coordonnées lat/lon réelles et précises.
- Chaque `"url"` doit être copiée EXACTEMENT depuis la liste RSS ou depuis l'existant (aucune URL inventée).
- Numérote `"id"` de 1 à N sans doublon.
"""

try:
    response = generate_with_retry(prompt, temperature=0.2)
    data = parse_json_response(response.text)
    if not isinstance(data, dict) or not isinstance(data.get("daily_facts"), list) or not data["daily_facts"]:
        raise ValueError("Réponse Monde invalide ou daily_facts vide")
    data["updated_at"] = updated_at_str
    data["daily_facts"] = reindex_ids(data["daily_facts"])
    if isinstance(data.get("weekly_facts"), list):
        data["weekly_facts"] = reindex_ids(data["weekly_facts"])
    else:
        data["weekly_facts"] = existing_weekly
except Exception as e:
    print(f"Avertissement mise à jour Monde : {e}")
    data = {
        "updated_at": updated_at_str,
        "daily_facts": reindex_ids(existing_daily),
        "weekly_facts": existing_weekly,
    }

# 5. Flux RSS France (médias français)
FRANCE_RSS_FEEDS = [
    ("Le Monde", "[https://www.lemonde.fr/rss/une.xml](https://www.lemonde.fr/rss/une.xml)"),
    ("Le Monde France", "[https://www.lemonde.fr/france/rss_full.xml](https://www.lemonde.fr/france/rss_full.xml)"),
    ("Midi Libre", "[https://www.midilibre.fr/rss.xml](https://www.midilibre.fr/rss.xml)"),
    ("Mediapart", "[https://www.mediapart.fr/articles/feed](https://www.mediapart.fr/articles/feed)"),
    ("Le Figaro", "[https://www.lefigaro.fr/rss/figaro_actualites.xml](https://www.lefigaro.fr/rss/figaro_actualites.xml)"),
    ("Le Figaro France", "[https://www.lefigaro.fr/rss/figaro_france.xml](https://www.lefigaro.fr/rss/figaro_france.xml)"),
    ("L'Humanité", "[https://www.humanite.fr/feed](https://www.humanite.fr/feed)"),
    ("L'Indépendant", "[https://www.lindependant.fr/rss.xml](https://www.lindependant.fr/rss.xml)"),
    ("Sud Ouest", "[https://www.sudouest.fr/rss.xml](https://www.sudouest.fr/rss.xml)"),
    ("Le Parisien", "[https://feeds.leparisien.fr/leparisien/rss](https://feeds.leparisien.fr/leparisien/rss)"),
    ("Libération", "[https://www.liberation.fr/arc/outboundfeeds/rss-all/](https://www.liberation.fr/arc/outboundfeeds/rss-all/)"),
]

france_articles = []
seen_france_links = set()
for source_name, url in FRANCE_RSS_FEEDS:
    feed = fetch_feed(url)
    for entry in feed.entries[:6]:
        title = getattr(entry, "title", "").strip()
        link = getattr(entry, "link", "").strip()
        summary = getattr(entry, "summary", "").strip()
        if title and link.startswith("http") and link not in seen_france_links:
            seen_france_links.add(link)
            france_articles.append(
                f"- [{source_name}] {title} | Lien: {link} | Résumé: {summary[:180]}"
            )

france_news_block = "\n".join(france_articles)
existing_france_block = json.dumps(existing_france, ensure_ascii=False, indent=2)

# 6. DEUXIÈME APPEL GEMINI : FRANCE (8 importantes + 4 faits divers, 24h max, anti-bug France, is_new)
france_prompt = f"""
Tu es un éditeur de veille d'actualité française.
Date et heure actuelles : {updated_at_str} (ISO: {now_iso}).

### 1. News France existantes (< 24h) :
{existing_france_block}

### 2. Nouvelles dépêches RSS françaises fraîchement récupérées :
{france_news_block}

### TA MISSION :
Construis une liste JSON d'EXACTEMENT 12 actualités françaises (< 24h) :
- 8 news IMPORTANTES (`"category": "importante"`) d'envergure nationale ou régionale majeure (politique, économie, société, justice, climat, transports, énergie, diplomatie française, sport français), notées de `"1/5"` à `"5/5"` dans `"score"`.
- 4 FAITS DIVERS (`"category": "fait_divers"`) locaux, insolites ou du quotidien en France, STRICTEMENT notés `"1/5"` ou `"2/5"` dans `"score"`.

### RÈGLE ANTI-BUG ABSOLUE :
- **Chaque news DOIT obligatoirement concerner directement la France, une ville/région française, une institution/entreprise française, ou des Français / une équipe de France.**
- **INTERDICTION STRICTE** de sélectionner une news purement étrangère (ex. élection ou fait divers aux États-Unis, conflit sans implication française directe, catastrophe à l'étranger sans Français concernés). Si un article ne mentionne pas clairement la France ou des Français, ignore-le immédiatement.

### RÈGLE BADGE NOUVEAU (`"is_new"`) :
- Si tu **conserves** une news existante : mets `"is_new": false` et garde son `"published_at_iso"` d'origine.
- Si tu **ajoutes** une nouvelle news issue des RSS : mets `"is_new": true` et `"published_at_iso": "{now_iso}"`.

### RÈGLE GÉOGRAPHIQUE (`"is_abroad"`) :
- Si l'événement se déroule en **France métropolitaine ou Corse** : `"is_abroad": false` et `lat`/`lon` de la VRAIE ville ou commune française concernée.
- Si l'événement concerne directement la France / des Français mais se déroule **hors de France métropolitaine** (ex. Emmanuel Macron à Beyrouth, équipe de France à Katowice, etc.) : `"is_abroad": true` et `lat`/`lon` de la VRAIE ville étrangère concernée.

Autres règles strictes :
- Chaque `"url"` doit être copiée EXACTEMENT depuis la liste RSS ou l'existant (aucune URL inventée).
- `"published_at"` : date et heure lisible en français (ex: "{updated_at_str}").
- `"published_at_iso"` : date ISO (`"{now_iso}"` pour une nouvelle news, ou celle d'origine si conservée).
- Numérote `"id"` de 1 à 12.
- Retourne UNIQUEMENT une liste JSON valide (sans texte avant ni après, sans balises markdown) avec cette structure :
[
  {{
    "id": 1,
    "category": "importante",
    "title": "Titre court en français",
    "location": "Ville",
    "lat": 48.8566,
    "lon": 2.3522,
    "is_abroad": false,
    "is_new": true,
    "published_at": "{updated_at_str}",
    "published_at_iso": "{now_iso}",
    "score": "4/5",
    "summary": "Résumé concis de 2 à 3 phrases en français.",
    "sources": "Nom du média",
    "url": "COPIE_EXACTE_DU_LIEN_RSS"
  }}
]
"""

try:
    france_response = generate_with_retry(france_prompt, temperature=0.2)
    france_facts = parse_json_response(france_response.text)
    if not isinstance(france_facts, list) or not france_facts:
        raise ValueError("Réponse France invalide ou vide")
    data["france_facts"] = reindex_ids(france_facts)
    print(f"News France mises à jour : {len(data['france_facts'])} faits.")
except Exception as e:
    print(f"Avertissement mise à jour France : {e}")
    data["france_facts"] = reindex_ids(existing_france)

# 7. Sauvegarde finale dans data.json
with open("data.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print(f"Mise à jour réussie ({updated_at_str}) : {len(data.get('daily_facts', []))} faits Monde, {len(data.get('france_facts', []))} faits France.")
