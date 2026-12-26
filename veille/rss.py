"""Entrées RSS datées, nettoyées et triées de façon reproductible."""

import email.utils
import hashlib
import html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

from .config import FRANCE_FEEDS, WORLD_FEEDS

UTC = timezone.utc


def parse_date(raw, now):
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    try:
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        dt = dt.astimezone(UTC)
        return dt if dt <= now else None
    except (ValueError, TypeError, IndexError, OverflowError, AttributeError):
        return None


def recent(raw, now, hours):
    dt = parse_date(raw, now)
    return bool(dt and dt >= now - timedelta(hours=hours))


def canonical(url):
    try:
        u = urlsplit(str(url).strip())
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return ""
        query = [
            (k, v)
            for k, v in parse_qsl(u.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")
        ]
        return urlunsplit((u.scheme, u.netloc.lower(), u.path.rstrip("/") or "/", urlencode(query), ""))
    except (ValueError, TypeError):
        return ""


def clean(value, n):
    s = html.unescape(str(value or ""))
    s = re.sub(r"<[^>]+>", " ", s)
    return " ".join(s.split())[:n]


def parse_feed(content, source, prefix, now, limit):
    feed = feedparser.parse(content, resolve_relative_uris=False)
    found = {}
    for entry in feed.entries[:150]:
        url = str(entry.get("link") or "").strip()
        normalized = canonical(url)
        title = clean(entry.get("title"), 260)
        published = parse_date(entry.get("published"), now)
        # Une date de publication valide mais ancienne ne peut pas être rajeunie par updated.
        dt = published or parse_date(dict(entry).get("updated"), now)
        if (
            not normalized
            or not title
            or dt is None
            or dt < now - timedelta(hours=168 if prefix == "W" else 24)
        ):
            continue
        key = prefix + hashlib.sha256(normalized.encode()).hexdigest()[:14]
        item = dict(
            rss_id=key,
            source=source,
            title=title,
            summary=clean(entry.get("summary"), 950),
            published_iso=dt.isoformat(),
            url=url,
            date_kind="published" if published else "updated",
        )
        if key not in found or found[key]["published_iso"] < item["published_iso"]:
            found[key] = item
    return sorted(found.values(), key=lambda e: e["published_iso"], reverse=True)[:limit]


def fetch_one(client, source, url, prefix, now):
    try:
        start = time.monotonic()
        buf = bytearray()
        with client.stream("GET", url, timeout=httpx.Timeout(8, connect=5), follow_redirects=True) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_bytes():
                if len(buf) + len(chunk) > 4_000_000 or time.monotonic() - start > 20:
                    raise ValueError("limite de taille ou de temps")
                buf.extend(chunk)
        return parse_feed(bytes(buf), source, prefix, now, 20 if prefix == "W" else 9)
    except httpx.HTTPStatusError as exc:
        logging.warning("Flux ignoré %s (HTTP %d)", source, exc.response.status_code)
        return []
    except Exception as exc:
        logging.warning("Flux ignoré %s (%s)", source, type(exc).__name__)
        return []


def fetch(client, now):
    tasks = [
        (name, url, p)
        for p, feeds in [("W", WORLD_FEEDS), ("F", FRANCE_FEEDS)]
        for name, url in feeds.items()
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = pool.map(lambda args: fetch_one(client, *args, now), tasks)
        items = {}
        for batch in batches:
            for e in batch:
                key = e["rss_id"]
                previous = items.get(key)
                if previous is None:
                    items[key] = dict(e, feed_sources=[e["source"]])
                    continue
                names = sorted(set(previous["feed_sources"] + [e["source"]]))
                # Priorité aux dates de publication explicites, jamais de rajeunissement
                # artificiel par la date de modification d'une autre rubrique.
                chosen = min(
                    [previous, e],
                    key=lambda r: (r["date_kind"] != "published", r["published_iso"], -len(r["summary"])),
                )
                items[key] = dict(chosen, feed_sources=names)
    return sorted(items.values(), key=lambda e: e["rss_id"])
