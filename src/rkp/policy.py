"""Deterministic controls that sit outside the model.

Input validation, per-client rate limiting, a per-project daily budget with a
circuit breaker, and the answer cache. None of these depend on a model
behaving well.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import unicodedata
from collections import defaultdict, deque
from datetime import date
from pathlib import Path

from .config import LimitsConfig

MIN_QUESTION_CHARS = 3


class InvalidQuestion(ValueError):
    pass


def clean_question(raw: object, limits: LimitsConfig) -> str:
    if not isinstance(raw, str):
        raise InvalidQuestion("question must be text")
    text = unicodedata.normalize("NFC", raw)
    # Drop control and invisible formatting characters (zero-width, bidi
    # overrides) that are used to hide instructions from a human reader.
    text = "".join(
        ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs")
    )
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) < MIN_QUESTION_CHARS:
        raise InvalidQuestion("question is too short")
    if len(text) > limits.max_question_chars:
        raise InvalidQuestion("question is too long")
    return text


class RateLimiter:
    """Sliding one-minute window per key, in memory."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, per_minute: int, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            events = self._events[key]
            while events and now - events[0] >= 60:
                events.popleft()
            if len(events) >= per_minute:
                return False
            events.append(now)
            return True


class StateStore:
    """Usage counters and cached answers in one small SQLite file."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS usage ("
                "project TEXT, day TEXT, requests INTEGER, cost_usd REAL, "
                "PRIMARY KEY (project, day))"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, payload TEXT)"
            )

    # -- budget -----------------------------------------------------------

    def usage_today(self, project: str) -> tuple[int, float]:
        with self._lock:
            row = self._db.execute(
                "SELECT requests, cost_usd FROM usage WHERE project = ? AND day = ?",
                (project, date.today().isoformat()),
            ).fetchone()
        return (row[0], row[1]) if row else (0, 0.0)

    def reserve(self, project: str, limits: LimitsConfig, estimate_usd: float) -> bool:
        """Claim one request and its worst-case cost, or refuse.

        The check and the claim happen in one step, so requests arriving
        together cannot all pass a check made before any of them is counted.
        Call ``settle`` afterwards with what the request really cost.
        """
        day = date.today().isoformat()
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT requests, cost_usd FROM usage WHERE project = ? AND day = ?", (project, day)
            ).fetchone()
            requests, cost = row if row else (0, 0.0)
            if requests >= limits.daily_requests or cost + estimate_usd > limits.daily_budget_usd:
                return False
            self._db.execute(
                "INSERT INTO usage (project, day, requests, cost_usd) VALUES (?, ?, 1, ?) "
                "ON CONFLICT (project, day) DO UPDATE SET "
                "requests = requests + 1, cost_usd = cost_usd + excluded.cost_usd",
                (project, day, estimate_usd),
            )
            return True

    def settle(self, project: str, estimate_usd: float, actual_usd: float) -> None:
        """Replace a reservation's estimate with the real cost."""
        with self._lock, self._db:
            self._db.execute(
                "UPDATE usage SET cost_usd = MAX(0, cost_usd + ?) WHERE project = ? AND day = ?",
                (actual_usd - estimate_usd, project, date.today().isoformat()),
            )

    # -- answer cache -----------------------------------------------------

    @staticmethod
    def cache_key(project: str, sha: str, model: str, language: str, question: str) -> str:
        normalized = re.sub(r"\s+", " ", question.casefold()).strip(" ?¿!¡.")
        raw = "\x1f".join((project, sha, model, language, normalized))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get_answer(self, key: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT payload FROM answers WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put_answer(self, key: str, payload: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO answers (key, payload) VALUES (?, ?)",
                (key, json.dumps(payload, ensure_ascii=False)),
            )
