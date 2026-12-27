"""Registre local. Toute tentative sortante doit être réservée avant le POST."""

import os
import sqlite3
import time
from datetime import date, datetime, timedelta
from datetime import time as midnight
from zoneinfo import ZoneInfo

from .config import Limit

PACIFIC = ZoneInfo("America/Los_Angeles")


def day(t):
    return datetime.fromtimestamp(t, PACIFIC).date()


def reset_time(t):
    return datetime.combine(day(t) + timedelta(days=1), midnight(), PACIFIC).timestamp()


class Blocked(RuntimeError):
    def __init__(self, reason, until):
        super().__init__(reason)
        self.until = until


class Ledger:
    def __init__(self, path, clock=time.time):
        self.now = clock
        self.snapshot = date.fromisoformat(os.getenv("QUOTA_SNAPSHOT_DAY", "2026-12-26"))
        self.db = sqlite3.connect(path, timeout=10)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS calls(
            model TEXT, ts REAL, n INTEGER, tokens INTEGER);
        CREATE INDEX IF NOT EXISTS by_window ON calls(model,ts);
        CREATE TABLE IF NOT EXISTS pauses(model TEXT PRIMARY KEY, until REAL);
        CREATE TABLE IF NOT EXISTS floors(model TEXT, day TEXT, used INTEGER,
            PRIMARY KEY(model,day));
        CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, val TEXT);
        """)
        with self.db:
            self.db.execute("DELETE FROM calls WHERE ts < ?", (self.now() - 3 * 86400,))

    def close(self):
        self.db.close()

    def get(self, k):
        r = self.db.execute("SELECT val FROM state WHERE k=?", (k,)).fetchone()
        return r[0] if r else None

    def put(self, k, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (k, value))

    def _usage(self, m, t):
        today = day(t)
        start = datetime.combine(today, midnight(), PACIFIC).timestamp()
        seed = max(0, m.used) if today == self.snapshot else 0
        row = self.db.execute(
            "SELECT used FROM floors WHERE model=? AND day=?", (m.name, str(today))
        ).fetchone()
        if row is None:
            self.db.execute("INSERT INTO floors VALUES(?,?,?)", (m.name, str(today), seed))
            if today == self.snapshot:
                self.db.execute(
                    "INSERT INTO calls VALUES(?,?,?,?)", (m.name, t, m.minute_used, m.tokens_used)
                )
        else:
            seed = max(row[0], seed)
            self.db.execute("UPDATE floors SET used=? WHERE model=? AND day=?", (seed, m.name, str(today)))
        # Une ligne n=1 est une tentative. La mesure minute initiale ne s'ajoute pas au total journalier.
        n = self.db.execute(
            "SELECT COUNT(*) FROM calls WHERE model=? AND ts>=? AND n=1", (m.name, start)
        ).fetchone()[0]
        window = self.db.execute(
            "SELECT ts,n,tokens FROM calls WHERE model=? AND ts>? ORDER BY ts", (m.name, t - 60.05)
        ).fetchall()
        pause = self.db.execute("SELECT until FROM pauses WHERE model=?", (m.name,)).fetchone()
        return seed + n, window, pause[0] if pause else 0

    def _check(self, m: Limit, t, reserve, tokens=0, keep=0, spacing=0):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            used, win, pause = self._usage(m, t)
            rpm = sum(r[1] for r in win)
            tpm = sum(r[2] for r in win)
            if not reserve:
                return dict(
                    model=m.name,
                    rpd=used,
                    remaining=max(0, m.rpd - used),
                    rpm=rpm,
                    tpm=tpm,
                    pause_until=pause if pause > t else None,
                    reset=datetime.fromtimestamp(reset_time(t), PACIFIC).isoformat(),
                )
            if used + keep >= m.rpd:
                return Blocked("Plafond quotidien ou réserve de vérification", reset_time(t))
            if pause > t:
                return Blocked("Modèle temporairement indisponible", pause)
            if tokens > m.tpm:
                return Blocked("Requête trop volumineuse", float("inf"))
            if rpm >= m.rpm or tpm + tokens > m.tpm:
                return Blocked("Fenêtre RPM/TPM pleine", win[0][0] + 60.1)
            if spacing and win and t < win[-1][0] + spacing:
                return Blocked("Espacement des appels", win[-1][0] + spacing)
            cur = self.db.execute("INSERT INTO calls VALUES(?,?,1,?)", (m.name, t, tokens))
            return cur.lastrowid

    def status(self, m):
        return self._check(m, self.now(), False)

    def reserve(self, m, tokens, keep=0, spacing=0):
        result = self._check(m, self.now(), True, tokens, keep, spacing)
        if isinstance(result, Blocked):
            raise result
        return result

    def actual(self, row, tokens):
        if type(tokens) is int and tokens > 0:
            with self.db:
                self.db.execute("UPDATE calls SET tokens=? WHERE rowid=?", (tokens, row))

    def pause(self, m, seconds=None):
        t = self.now()
        until = reset_time(t) if seconds is None else t + seconds
        with self.db:
            self.db.execute(
                """INSERT INTO pauses VALUES(?,?) ON CONFLICT(model)
             DO UPDATE SET until=max(until,excluded.until)""",
                (m.name, until),
            )
