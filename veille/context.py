"""Repères historiques locaux, distincts des sources d'actualité."""

import json
from functools import lru_cache
from pathlib import Path

from .geography import COUNTRIES


@lru_cache(maxsize=1)
def historical_documents():
    data = json.loads((Path(__file__).with_name("data") / "history.json").read_text(encoding="utf-8"))
    by_num = {str(c["isonumeric"]).zfill(3): cc for cc, c in COUNTRIES.items() if c.get("isonumeric")}
    out = {}
    for iso, rows in data.items():
        if iso not in by_num:
            continue
        for i, row in enumerate(rows):
            key = f"H{iso}-{i + 1}"
            out[key] = dict(
                rss_id=key,
                title=row["event"],
                summary=f"{row['published_at']} : {row['event']}",
                source=row["source"],
                url=row["url"],
                published_iso=row["published_at"],
                date_kind="historical",
                context_only=True,
                country_code=by_num[iso],
            )
    return out
