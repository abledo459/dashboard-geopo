import os
import json
import datetime
import feedparser
from google import genai
from google.genai import types

# 1. Connexion à l'API Gemini via le Secret GitHub
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
today_str = datetime.date.today().strftime("%d/%m/%Y")

# 2. Flux RSS gratuits de vrais médias internationaux
RSS_FEEDS = [
    ("Le Monde", "https://www.lemonde.fr/international/rss_full.xml"),
    ("France 24", "https://www.france24.com/fr/monde/rss"),
    ("BBC World", "http://feeds.bbci.co.uk/news/world/rss.xml"),
    ("The Guardian", "https://www.theguardian.com/world/rss"),
]

articles = []
for source_name, url in RSS_FEEDS:
    feed = feedparser.parse(url)
    for entry in feed.entries[:10]:  # 10 derniers titres par média
        title = getattr(entry, "title", "").strip()
        link = getattr(entry, "link", "").strip()
        summary = getattr(entry, "summary", "").strip()
        if title and link.startswith("http"):
            articles.append(
                f"- [{source_name}] {title} | Lien: {link} | Résumé: {summary[:200]}"
            )

news_block = "\n".join(articles)

prompt = f"""
Tu es un analyste géopolitique senior.
Voici les VRAIES dépêches d'actualité du jour ({today_str}) récupérées via flux RSS :

{news_block}

Sélectionne les 10 faits géopolitiques du jour les plus importants (en les géolocalisant précisément) et synthétise 5 faits marquants de la semaine à partir de ces mêmes sources.

Retourne UNIQUEMENT un objet JSON valide (sans texte avant ni après, sans balises markdown) avec cette structure exacte :
{{
  "updated_at": "{today_str}",
  "daily_facts": [
    {{
      "id": 1,
      "title": "Titre court en français",
      "location": "Ville",
      "lat": 48.86,
      "lon": 2.35,
      "domain": "Securite",
      "score": "5/5",
      "analysis": "Analyse concise de 3 à 5 lignes en français.",
      "sources": "Nom(s) du média issu des flux RSS.",
      "url": "COPIE_EXACTE_DU_LIEN_RSS"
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
- EXACTEMENT 10 éléments dans "daily_facts" et 5 dans "weekly_facts".
- "domain" doit être UNIQUEMENT l'une de ces 5 valeurs exactes : "Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat".
- Coordonnées lat/lon réelles et précises.
- Chaque "url" doit être copiée EXACTEMENT depuis la liste fournie (aucune URL inventée).
"""

# Appel gratuit (sans google_search) avec Gemini 3.5 Flash Lite
response = client.models.generate_content(
    model="gemini-3.5-flash-lite",
    contents=prompt,
    config=types.GenerateContentConfig(
        temperature=0.2,
    ),
)

raw = response.text.strip()
if raw.startswith("```"):
    raw = raw.split("\n", 1)[1]
if raw.endswith("```"):
    raw = raw.rsplit("```", 1)[0]
raw = raw.strip()

data = json.loads(raw)

with open("data.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print(f"Mise à jour réussie : {len(data.get('daily_facts', []))} faits du jour.")
