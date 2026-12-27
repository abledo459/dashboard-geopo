"""Point d'entrée. Lancer python main.py --help pour les options."""

import argparse
import json
import logging
import os
import sqlite3
import sys
from dataclasses import replace
from datetime import datetime, timezone

import httpx
from filelock import FileLock, Timeout

from veille.config import data_paths, limits
from veille.gemini import Gemini
from veille.pipeline import run
from veille.quota import Ledger
from veille.rss import fetch
from veille.storage import load, validate


def main():
    parser = argparse.ArgumentParser(description="Veille RSS et Gemini")
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--quotas", action="store_true", help="Compteurs locaux sans requête réseau")
    flags.add_argument("--check", action="store_true", help="Valider le JSON v2 hors ligne")
    flags.add_argument(
        "--rss-only", action="store_true", help="Tester seulement les flux sans écrire data.json"
    )
    flags.add_argument(
        "--force", action="store_true", help="Ignorer le cache et le délai entre lots, jamais les quotas"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    dest, db = data_paths()
    flash, hydrogen = limits()
    flash = replace(flash, rpm=min(flash.rpm, 12), tpm=min(flash.tpm, 220000))
    if args.check:
        validate(load(dest), datetime.now(timezone.utc))
        print("JSON v2 valide")
        return
    if args.quotas:
        ledger = Ledger(db)
        try:
            print(json.dumps([ledger.status(m) for m in (flash, hydrogen)], indent=2))
        finally:
            ledger.close()
        return
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not args.rss_only and not key:
        raise ValueError("Variable GEMINI_API_KEY manquante")
    with (
        FileLock(str(dest) + ".lock", timeout=1),
        httpx.Client(headers={"User-Agent": "VeilleRSS/2.0"}) as client,
    ):
        if not args.rss_only:
            load(dest)
        items = fetch(client, datetime.now(timezone.utc))
        print(f"{len(items)} dépêches datées, dont {sum(r['rss_id'].startswith('W') for r in items)} Monde")
        if args.rss_only:
            return
        ledger = Ledger(db)
        api = Gemini(client, key, ledger, flash, hydrogen)
        api.enable_globe()
        try:
            written = run(dest, ledger, api, items, datetime.now(timezone.utc), force=args.force)
            print("Publication effectuée" if written else "Aucun changement publié")
        finally:
            print("Répartition des appels", dict(api.counts))
            print(f"Tentatives Gemini de cette exécution = {api.used}")
            ledger.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, sqlite3.Error, Timeout) as exc:
        print(f"Erreur — {exc}", file=sys.stderr)
        sys.exit(1)
