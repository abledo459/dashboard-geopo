import os
import json
import datetime
from google import genai
from google.genai import types

# 1. Connexion à l'API Gemini via le Secret GitHub
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

today_str = datetime.date.today().strftime("%d/%m/%Y")

prompt = f"""
Tu es un analyste géopolitique senior.
Fais un briefing mondial complet à la date du {today_str} avec recherche web en temps réel.

Retourne UNIQUEMENT un objet JSON valide (sans texte avant ni après, sans balises markdown) avec cette structure exacte :
{{
  "updated_at": "{today_str}",
  "daily_facts": [
    {{
      "id": 1,
      "title": "Titre court",
      "location": "Ville",
      "lat": 48.86,
      "lon": 2.35,
      "domain": "Securite",
      "score": "5/5",
      "analysis": "Analyse concise de 3 à 5 lignes en français.",
      "sources": "Noms des sources recoupées.",
      "url": "https://..."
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
- URLs valides commençant par https://.
"""

# Utilise la dernière version Flash (tu peux vérifier le nom exact dans Google AI Studio)
response = client.models.generate_content(
    model="gemini-3-flash-preview",
    contents=prompt,
    config=types.GenerateContentConfig(
        tools=[types.Tool(google_search=types.GoogleSearch())],
        temperature=0.3,
    ),
)

# Nettoyage au cas où le modèle entourerait le JSON de ```json ... ```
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
