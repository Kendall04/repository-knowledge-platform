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
    """Usage counters and cached answers in one small SQLite file.

    Right for one process on one machine. A deployment with more than one
    instance uses ``DynamoStateStore``, which offers the same operations.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._limiter = RateLimiter()
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS usage ("
                "project TEXT, day TEXT, requests INTEGER, cost_usd REAL, "
                "PRIMARY KEY (project, day))"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, payload TEXT)"
            )

    # -- rate limit -------------------------------------------------------

    def allow_request(self, key: str, per_minute: int) -> bool:
        return self._limiter.allow(key, per_minute)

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


class DynamoStateStore:
    """The same operations on one DynamoDB table, for a serverless deployment.

    Every limit is a conditional write, so it holds across any number of
    concurrent instances: the check and the increment are one atomic request.
    Items expire through the table's TTL attribute. Amounts are stored in
    whole micro-dollars because DynamoDB numbers and floats do not mix well.
    """

    def __init__(self, table: str, client=None) -> None:
        if client is None:
            import boto3  # only needed where this store is used

            client = boto3.client("dynamodb")
        self._table = table
        self._client = client

    @staticmethod
    def _expires(seconds: int) -> dict:
        return {"N": str(int(time.time()) + seconds)}

    def _conditional_add(self, **request) -> bool:
        try:
            self._client.update_item(TableName=self._table, **request)
        except self._client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    # -- rate limit -------------------------------------------------------

    def allow_request(self, key: str, per_minute: int) -> bool:
        """A fixed one-minute window per key."""
        window = int(time.time() // 60)
        return self._conditional_add(
            Key={"pk": {"S": f"rate#{key}#{window}"}},
            UpdateExpression="ADD #n :one SET #ttl = :ttl",
            ConditionExpression="attribute_not_exists(#n) OR #n < :limit",
            ExpressionAttributeNames={"#n": "requests", "#ttl": "expires"},
            ExpressionAttributeValues={":one": {"N": "1"}, ":limit": {"N": str(per_minute)}, ":ttl": self._expires(300)},
        )

    # -- budget -----------------------------------------------------------

    @staticmethod
    def _usage_key(project: str) -> dict:
        return {"pk": {"S": f"usage#{project}#{date.today().isoformat()}"}}

    def usage_today(self, project: str) -> tuple[int, float]:
        item = self._client.get_item(TableName=self._table, Key=self._usage_key(project), ConsistentRead=True).get("Item")
        if not item:
            return (0, 0.0)
        return (int(item.get("requests", {"N": "0"})["N"]), int(item.get("micro_usd", {"N": "0"})["N"]) / 1_000_000)

    def reserve(self, project: str, limits: LimitsConfig, estimate_usd: float) -> bool:
        estimate = round(estimate_usd * 1_000_000)
        ceiling = round(limits.daily_budget_usd * 1_000_000) - estimate
        return self._conditional_add(
            Key=self._usage_key(project),
            UpdateExpression="ADD #r :one, #c :estimate SET #ttl = :ttl",
            ConditionExpression="(attribute_not_exists(#r) OR #r < :max_requests) AND (attribute_not_exists(#c) OR #c <= :ceiling)",
            ExpressionAttributeNames={"#r": "requests", "#c": "micro_usd", "#ttl": "expires"},
            ExpressionAttributeValues={
                ":one": {"N": "1"},
                ":estimate": {"N": str(estimate)},
                ":max_requests": {"N": str(limits.daily_requests)},
                ":ceiling": {"N": str(ceiling)},
                ":ttl": self._expires(3 * 86400),
            },
        ) if ceiling >= 0 else False

    def settle(self, project: str, estimate_usd: float, actual_usd: float) -> None:
        delta = round(actual_usd * 1_000_000) - round(estimate_usd * 1_000_000)
        self._client.update_item(
            TableName=self._table,
            Key=self._usage_key(project),
            UpdateExpression="ADD #c :delta",
            ExpressionAttributeNames={"#c": "micro_usd"},
            ExpressionAttributeValues={":delta": {"N": str(delta)}},
        )

    # -- answer cache -----------------------------------------------------

    cache_key = staticmethod(StateStore.cache_key)

    def get_answer(self, key: str) -> dict | None:
        item = self._client.get_item(TableName=self._table, Key={"pk": {"S": f"answer#{key}"}}).get("Item")
        return json.loads(item["payload"]["S"]) if item else None

    def put_answer(self, key: str, payload: dict) -> None:
        self._client.put_item(
            TableName=self._table,
            Item={
                "pk": {"S": f"answer#{key}"},
                "payload": {"S": json.dumps(payload, ensure_ascii=False)},
                "expires": self._expires(30 * 86400),
            },
        )
