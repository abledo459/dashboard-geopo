import os
import json
import datetime
import feedparser
from google import genai
from google.genai import types

# 1. Connexion à l'API Gemini via le Secret GitHub
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

now_utc = datetime.datetime.now(datetime.timezone.utc)
now_paris = now_utc + datetime.timedelta(hours=1)  # CET (UTC+1) ; +2 en été
updated_at_str = now_paris.strftime("%d/%m/%Y à %H:%M")
now_iso = now_utc.isoformat()

# 2. Charger l'existant (data.json) et purger : Monde > 48h, France > 24h
existing_daily = []
existing_weekly = []
existing_france = []
if os.path.exists("data.json"):
    try:
        with open("data.json", "r", encoding="utf-8") as f:
            old_data = json.load(f)
        existing_weekly = old_data.get("weekly_facts", [])

        # --- Filtrage Monde : 48h max ---
        for fact in old_data.get("daily_facts", []):
            pub_str = fact.get("published_at")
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
    ("Le Monde", "https://www.lemonde.fr/international/rss_full.xml"),
    ("France 24 Monde", "https://www.france24.com/fr/monde/rss"),
    ("France 24 Europe", "https://www.france24.com/fr/europe/rss"),
    ("France 24 Afrique", "https://www.france24.com/fr/afrique/rss"),
    ("France 24 Amériques", "https://www.france24.com/fr/am%C3%A9riques/rss"),
    ("France 24 Moyen-Orient", "https://www.france24.com/fr/moyen-orient/rss"),
    ("France 24 Asie-Pacifique", "https://www.france24.com/fr/asie-pacifique/rss"),
    ("BBC World", "http://feeds.bbci.co.uk/news/world/rss.xml"),
    ("The Guardian", "https://www.theguardian.com/world/rss"),

    # Amérique latine
    ("BBC Latin America", "https://feeds.bbci.co.uk/news/world/latin_america/rss.xml"),
    ("The Guardian Americas", "https://www.theguardian.com/world/americas/rss"),
    ("MercoPress", "https://en.mercopress.com/rss/"),

    # Asie
    ("BBC Asia", "https://feeds.bbci.co.uk/news/world/asia/rss.xml"),
    ("The Guardian Asia Pacific", "https://www.theguardian.com/world/asia-pacific/rss"),
    ("NHK World", "https://www3.nhk.or.jp/rss/news/cat6.xml"),
]

articles = []
seen_links = set()
for source_name, url in RSS_FEEDS:
    feed = feedparser.parse(url)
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

response = client.models.generate_content(
    model="gemini-3.5-flash-lite",
    contents=prompt,
    config=types.GenerateContentConfig(temperature=0.2),
)

raw = response.text.strip()
if raw.startswith("```"):
    raw = raw.split("\n", 1)[1]
if raw.endswith("```"):
    raw = raw.rsplit("```", 1)[0]
raw = raw.strip()

data = json.loads(raw)

# 5. Flux RSS France (9 médias français)
FRANCE_RSS_FEEDS = [
    ("Le Monde", "https://www.lemonde.fr/rss/une.xml"),
    ("Le Monde France", "https://www.lemonde.fr/france/rss_full.xml"),
    ("Midi Libre", "https://www.midilibre.fr/rss.xml"),
    ("Mediapart", "https://www.mediapart.fr/articles/feed"),
    ("Le Figaro", "https://www.lefigaro.fr/rss/figaro_actualites.xml"),
    ("Le Figaro France", "https://www.lefigaro.fr/rss/figaro_france.xml"),
    ("L'Humanité", "https://www.humanite.fr/feed"),
    ("L'Indépendant", "https://www.lindependant.fr/rss.xml"),
    ("Sud Ouest", "https://www.sudouest.fr/rss.xml"),
    ("Le Parisien", "https://feeds.leparisien.fr/leparisien/rss"),
    ("Libération", "https://www.liberation.fr/arc/outboundfeeds/rss-all/"),
]

france_articles = []
seen_france_links = set()
for source_name, url in FRANCE_RSS_FEEDS:
    feed = feedparser.parse(url)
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
    france_response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=france_prompt,
        config=types.GenerateContentConfig(temperature=0.2),
    )
    france_raw = france_response.text.strip()
    if france_raw.startswith("```"):
        france_raw = france_raw.split("\n", 1)[1]
    if france_raw.endswith("```"):
        france_raw = france_raw.rsplit("```", 1)[0]
    france_raw = france_raw.strip()
    data["france_facts"] = json.loads(france_raw)
    print(f"News France mises à jour : {len(data['france_facts'])} faits.")
except Exception as e:
    print(f"Avertissement mise à jour France : {e}")
    data["france_facts"] = existing_france

# 7. Sauvegarde finale dans data.json
with open("data.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print(f"Mise à jour réussie ({updated_at_str}) : {len(data.get('daily_facts', []))} faits Monde, {len(data.get('france_facts', []))} faits France.")
