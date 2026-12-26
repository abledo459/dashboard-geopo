"""Un foyer principal par pays, chronologies constituées à partir de publications vérifiées."""

import json
from pathlib import Path

from .config import CONFLICT_RETENTION_DAYS, FR_MONTHS, detailed
from .geography import norm, valid_zone
from .merge import indexed
from .rss import canonical, parse_date, recent


def timeline(steps, now, *, limit=5, days=183):
    out = []
    seen_urls = set()
    seen_titles = set()
    for s in sorted(
        (e for e in steps if isinstance(e, dict)), key=lambda e: str(e.get("published_at")), reverse=True
    ):
        event = str(s.get("event") or "").strip()
        url = canonical(s.get("url"))
        dt = parse_date(s.get("published_at"), now)
        if not dt or not url or not event or not s.get("source"):
            continue
        if days and not recent(s["published_at"], now, 24 * days):
            continue
        if url in seen_urls or norm(event) in seen_titles:
            continue
        seen_urls.add(url)
        seen_titles.add(norm(event))
        out.append(
            dict(
                date=f"{FR_MONTHS[dt.month - 1]} {dt.year}",
                event=event,
                source=s["source"],
                url=s["url"],
                published_at=dt.isoformat(),
            )
        )
        if len(out) == limit:
            break
    return out[::-1]


def reference_history():
    source = Path(__file__).with_name("data") / "history.json"
    return json.loads(source.read_text(encoding="utf-8"))


def merge_zones(old, new, now, history):
    references = reference_history()
    zones = {}
    for z in sorted(old + new, key=lambda z: (z["published_at"], z["intensity_rank"], z["url"])):
        if (
            not detailed(z.get("summary"))
            or not recent(z.get("last_seen_at"), now, 24 * CONFLICT_RETENTION_DAYS)
            or not valid_zone(z)
        ):
            continue
        iso = z["iso_n3"]
        previous = zones.get(iso, {})
        row = dict(z)
        steps = history.get(iso, []) + previous.get("recent_timeline", []) + row.get("recent_timeline", [])
        if event := row.pop("event", None):
            steps.append(
                dict(
                    event=event,
                    source=row["source_refs"][0]["source"],
                    url=row["url"],
                    published_at=row["published_at"],
                )
            )
        row["recent_timeline"] = timeline(steps, now)
        # Les repères historiques sont distincts des nouvelles des 183 derniers jours.
        history[iso] = timeline(steps, now, limit=500, days=None)
        older = [s for s in history[iso] if not recent(s["published_at"], now, 24 * 183)]
        earlier = references.get(iso, []) + previous.get("timeline", []) + row.get("timeline", [])
        row["timeline"] = timeline(earlier + older, now, limit=10, days=None)
        zones[iso] = row
    return indexed(
        sorted(zones.values(), key=lambda z: (z["intensity_rank"], z["published_at"]), reverse=True)[:10]
    )
