import os
from dataclasses import dataclass
from pathlib import Path

# Durée avant suppression d'un conflit qui n'est plus signalé comme actif (jours)
CONFLICT_RETENTION_DAYS = 7

REGION_QUOTAS = {
    "Europe": 4,
    "Afrique": 4,
    "Amérique latine": 3,
    "Amérique du Nord": 3,
    "Moyen-Orient": 3,
    "Asie-Pacifique": 4,
    "Océanie": 1,  # 0 ou 1 uniquement si score >= 3
}

FRANCE_IMPORTANT_QUOTA = 8
FRANCE_FAITS_DIVERS_QUOTA = 4

WORLD_FEEDS = {
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "France 24": "https://www.france24.com/fr/monde/rss",
    "Le Monde International": "https://www.lemonde.fr/international/rss_full.xml",
    "The Guardian World": "https://www.theguardian.com/world/rss",
    "NY Times": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
    "Al Jazeera": "https://www.aljazeera.com/xml/rss/all.xml",
}

FRANCE_FEEDS = {
    "franceinfo France": "https://www.franceinfo.fr/france.rss",
    "franceinfo Faits divers": "https://www.franceinfo.fr/faits-divers.rss",
    "franceinfo Politique": "https://www.franceinfo.fr/politique.rss",
    "RFI France": "https://www.rfi.fr/fr/france/rss",
    "BFMTV Police Justice": "https://www.bfmtv.com/rss/police-justice/",
    "Le Monde Société": "https://www.lemonde.fr/societe/rss_full.xml",
    "Le Monde Police Justice": "https://www.lemonde.fr/police-justice/rss_full.xml",
    "Le Monde Politique": "https://www.lemonde.fr/politique/rss_full.xml",
    "France 24 France": "https://www.france24.com/fr/france/rss",
    "Le Parisien": "https://feeds.leparisien.fr/leparisien/rss",
    "Midi Libre": "https://www.midilibre.fr/rss.xml",
    "L'Indépendant": "https://www.lindependant.fr/rss.xml",
    "L'Humanité": "https://www.humanite.fr/feed",
    "Le Figaro": "https://www.lefigaro.fr/rss/figaro_actualites.xml",
    "Sud Ouest": "https://www.sudouest.fr/rss.xml",
}

# Sources locales réservées EXCLUSIVEMENT aux faits divers (apostrophe normalisée)
FAITS_DIVERS_ONLY_SOURCES = {"midi libre", "l'indépendant", "l'independant"}

# Mots-clés de sécurité nationale imposant toujours 'importante' (priorité absolue)
SECURITY_PRIORITY_KEYWORDS = (
    "dgsi",
    "attentat",
    "attentats",
    "terrorisme",
    "terroriste",
    "terroristes",
    "état d'urgence",
    "etat d'urgence",
    "sécurité nationale",
    "securite nationale",
)

# Autres mots-clés imposant 'importante' (pour les sources nationales)
IMPORTANT_FRANCE_KEYWORDS = (
    "élysée",
    "elysée",
    "elysee",
    "matignon",
    "assemblée nationale",
    "assemblee nationale",
    "sénat",
    "senat",
    "défense",
    "defense",
    "ministre",
    "ministres",
    "président",
    "president",
    "gouvernement",
    "loi",
    "lois",
    "réforme",
    "reforme",
    "décret",
    "decret",
)

# URLs Wikipédia FR de référence pour fiabiliser les liens et illustrations
CONFLICT_WIKI_FALLBACKS = {
    "804": "https://fr.wikipedia.org/wiki/Guerre_russo-ukrainienne",
    "729": "https://fr.wikipedia.org/wiki/Guerre_civile_soudanaise_(depuis_2023)",
    "180": "https://fr.wikipedia.org/wiki/Guerre_du_Kivu",
    "104": "https://fr.wikipedia.org/wiki/Guerre_civile_en_Birmanie_(depuis_2021)",
    "466": "https://fr.wikipedia.org/wiki/Guerre_du_Mali",
    "434": "https://fr.wikipedia.org/wiki/Deuxi%C3%A8me_guerre_civile_libyenne",
    "887": "https://fr.wikipedia.org/wiki/Guerre_civile_y%C3%A9m%C3%A9nite",
    "760": "https://fr.wikipedia.org/wiki/Guerre_civile_syrienne",
    "275": "https://fr.wikipedia.org/wiki/Guerre_entre_Isra%C3%ABl_et_le_Hamas_(depuis_2023)",
    "376": "https://fr.wikipedia.org/wiki/Conflit_isra%C3%A9lo-palestinien",
    "422": "https://fr.wikipedia.org/wiki/Conflit_entre_Isra%C3%ABl_et_le_Liban",
}

STOPWORDS_FR = {
    "les",
    "des",
    "une",
    "dans",
    "pour",
    "par",
    "sur",
    "avec",
    "sans",
    "plus",
    "moins",
    "entre",
    "vers",
    "chez",
    "sous",
    "depuis",
    "avant",
    "après",
    "apres",
    "cette",
    "cet",
    "ces",
    "son",
    "ses",
    "leur",
    "leurs",
    "nous",
    "vous",
    "ils",
    "elles",
    "est",
    "sont",
    "ont",
    "fait",
    "être",
    "etre",
    "avoir",
    "aux",
    "qui",
    "que",
    "quoi",
    "dont",
    "mais",
    "donc",
    "car",
    "comme",
    "aussi",
    "tout",
    "tous",
    "toute",
    "toutes",
    "nouveau",
    "nouvelle",
    "nouveaux",
    "nouvelles",
    "contre",
    "face",
    "pays",
    "gouvernement",
    "président",
    "president",
    "ministre",
    "selon",
}

# Mots génériques de presse / faits divers exclus de la comparaison anti-doublon
GENERIC_NEWS_STOPWORDS = {
    "homme",
    "femme",
    "jeune",
    "personne",
    "personnes",
    "victime",
    "victimes",
    "suspect",
    "suspects",
    "individu",
    "individus",
    "auteur",
    "auteurs",
    "mineur",
    "enfant",
    "majeur",
    "automobiliste",
    "conducteur",
    "chauffeur",
    "passant",
    "interpellé",
    "interpelle",
    "interpellée",
    "interpellation",
    "arrêté",
    "arrete",
    "arrêtée",
    "arrestation",
    "placé",
    "place",
    "placée",
    "garde",
    "vue",
    "mis",
    "mise",
    "examen",
    "condamné",
    "condamne",
    "jugé",
    "juge",
    "poursuivi",
    "écroué",
    "ecroue",
    "enquête",
    "enquete",
    "ouverte",
    "plainte",
    "police",
    "gendarmerie",
    "gendarmes",
    "policiers",
    "pompiers",
    "secours",
    "justice",
    "tribunal",
    "procureur",
    "parquet",
    "mort",
    "morts",
    "tué",
    "tue",
    "blessé",
    "blesse",
    "blessés",
    "blesses",
    "décédé",
    "decede",
    "retrouvé",
    "retrouve",
    "découvert",
    "decouvert",
    "près",
    "pres",
    "hier",
    "soir",
    "matin",
    "nuit",
    "jour",
    "jours",
    "ans",
    "mois",
    "semaine",
    "semaines",
    "france",
    "annonce",
    "annoncé",
    "annoncee",
    "deux",
    "trois",
    "quatre",
    "cinq",
    "info",
    "direct",
}

FR_MONTHS = [
    "Janv.",
    "Févr.",
    "Mars",
    "Avr.",
    "Mai",
    "Juin",
    "Juil.",
    "Août",
    "Sept.",
    "Oct.",
    "Nov.",
    "Déc.",
]

VALID_DOMAINS = {"Securite", "Diplomatie", "Commerce/Tech", "Energie", "Climat"}


@dataclass(frozen=True)
class Limit:
    name: str
    rpm: int
    tpm: int
    rpd: int
    used: int
    minute_used: int
    tokens_used: int


def limits():
    flash = Limit(
        os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        15,
        250000,
        500,
        int(os.getenv("FLASH_USED", "84")),
        10,
        43650,
    )
    hydrogen = Limit(
        os.getenv("CONFLICT_GEMINI_MODEL", "gemini-4-hydrogen"),
        5,
        250000,
        20,
        int(os.getenv("HYDROGEN_USED", "21")),
        4,
        15410,
    )
    if flash.name == hydrogen.name:
        raise ValueError(
            "Utiliser deux identifiants distincts. Pour Flash seul, régler HYDROGEN_ENABLED=0."
        )
    return flash, hydrogen


def data_paths():
    dest = Path(os.getenv("DATA_PATH", "data.json")).expanduser().resolve()
    db = Path(os.getenv("QUOTA_DB", str(dest.parent / ".veille.sqlite3"))).expanduser().resolve()
    if dest == db:
        raise ValueError("DATA_PATH et QUOTA_DB doivent être distincts.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    db.parent.mkdir(parents=True, exist_ok=True)
    return dest, db


# Les rubriques orientent la collecte. Le pays vérifié détermine seul le classement.
REGIONAL = {}
for area, bbc, guardian, fr in [
    ("Europe", "europe", None, "europe"),
    ("Afrique", "africa", "world/africa", "afrique"),
    ("Amérique latine", "latin_america", "world/americas", "am%C3%A9riques"),
    ("Amérique du Nord", "us_and_canada", "us-news", None),
    ("Moyen-Orient", "middle_east", "world/middleeast", "moyen-orient"),
    ("Asie-Pacifique", "asia", "world/asia", "asie-pacifique"),
    ("Océanie", None, "australia-news", None),
]:
    channels = {}
    if bbc:
        channels["BBC"] = f"https://feeds.bbci.co.uk/news/world/{bbc}/rss.xml"
    if guardian:
        channels["The Guardian"] = f"https://www.theguardian.com/{guardian}/rss"
    if fr:
        channels["RFI"] = f"https://www.rfi.fr/fr/{fr}/rss"
        if area != "Amérique latine":
            channels["France 24"] = f"https://www.france24.com/fr/{fr}/rss"
    if area == "Amérique latine":
        channels.update(
            {
                "MercoPress": "https://en.mercopress.com/rss",
                "Buenos Aires Times": "https://www.batimes.com.ar/feed",
            }
        )
    for channel, feed_url in channels.items():
        key = f"{channel} · {area}"
        WORLD_FEEDS[key] = feed_url
        REGIONAL[key] = area


def detailed(value):
    return isinstance(value, str) and len(" ".join(value.split())) >= 450
