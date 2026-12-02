"""Model providers behind one small interface.

The model's only job is to turn (system prompt, user prompt) into text. It has
no tools, no network access of its own and never sees a credential, so the
worst a successful prompt injection can do is produce bad text, which the
answer pipeline then validates.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

MODEL_ALIASES = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
}

# USD per million tokens (input, output), used to estimate spend for budgets.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}


def resolve_model(name: str) -> str:
    return MODEL_ALIASES.get(name, name)


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES.get(model, PRICES["claude-sonnet-5-5"])
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


class ProviderError(RuntimeError):
    """The provider could not produce a completion. Safe to show as 'unavailable'."""


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int


class Provider(Protocol):
    name: str

    def complete(self, *, system: str, user: str, model: str, max_tokens: int) -> Completion: ...


class MockProvider:
    """Deterministic offline provider for tests and UI work. Cites the first block."""

    name = "mock"

    def complete(self, *, system: str, user: str, model: str, max_tokens: int) -> Completion:
        marker = re.search(r"\[S\d+\.\d+\]", user)
        text = (
            f"This is a mock answer built from the first retrieved excerpt {marker.group(0)}."
            if marker
            else "NO_EVIDENCE\nNo excerpts were retrieved."
        )
        return Completion(text, "mock", len(user) // 4, len(text) // 4, 0.0, 1)


class ClaudeCliProvider:
    """Local development provider: the Claude Code CLI in headless mode.

    Uses whatever account the CLI is logged in with, so it is for running the
    assistant on your own machine. A public deployment must use
    ``AnthropicApiProvider`` with an API key instead.

    The CLI is started with every built-in tool disabled, no MCP servers, no
    user or project settings, no session persistence and an empty working
    directory, so the model can only return text.
    """

    name = "claude-cli"

    def __init__(self, executable: str | None = None, timeout_s: int = 180) -> None:
        found = executable or os.environ.get("RKP_CLAUDE_BIN") or shutil.which("claude")
        if not found:
            candidate = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
            found = str(candidate) if candidate.exists() else None
        if not found:
            raise ProviderError("Claude CLI not found; set RKP_CLAUDE_BIN to its path")
        self._executable = found
        self._timeout = timeout_s
        self._workdir = Path(tempfile.mkdtemp(prefix="rkp-claude-"))

    def _environment(self) -> dict[str, str]:
        # Do not leak a parent Claude Code session's variables into the child,
        # and never pass an API key: this provider is subscription-login only.
        blocked = ("CLAUDE", "ANTHROPIC")
        return {k: v for k, v in os.environ.items() if not k.upper().startswith(blocked)}

    def complete(self, *, system: str, user: str, model: str, max_tokens: int) -> Completion:
        command = [
            self._executable,
            "--print",
            "--model", model,
            "--output-format", "json",
            "--system-prompt", system,
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--disable-slash-commands",
            "--no-session-persistence",
        ]
        started = time.monotonic()
        try:
            result = subprocess.run(
                command,
                input=user,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self._timeout,
                cwd=self._workdir,
                env=self._environment(),
            )
        except subprocess.TimeoutExpired as exc:
            raise ProviderError("Claude CLI timed out") from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            detail = (result.stderr or result.stdout or "").strip()[:300]
            raise ProviderError(f"Claude CLI returned no JSON: {detail}") from exc
        if payload.get("is_error") or "result" not in payload:
            raise ProviderError(f"Claude CLI error: {str(payload.get('result'))[:300]}")
        usage = payload.get("usage") or {}
        input_tokens = (
            usage.get("input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
        )
        output_tokens = usage.get("output_tokens", 0)
        return Completion(
            text=payload["result"],
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            # API-equivalent estimate; a subscription login is not billed per token.
            cost_usd=estimate_cost(model, input_tokens, output_tokens),
            latency_ms=latency_ms,
        )


KEY_REFRESH_SECONDS = 300


class ApiKeySource:
    """Where the API key comes from, re-read every few minutes.

    In a deployment the key lives in AWS Systems Manager Parameter Store
    (``RKP_API_KEY_PARAMETER`` names the parameter), so it can be set or
    rotated without redeploying. Locally it is the usual environment variable.
    A parameter that still holds its placeholder counts as no key.
    """

    def __init__(self, parameter: str | None = None, fetch=None) -> None:
        self._parameter = parameter if parameter is not None else os.environ.get("RKP_API_KEY_PARAMETER", "")
        self._fetch = fetch or self._from_parameter_store
        self._value: str | None = None
        self._read_at = 0.0

    def _from_parameter_store(self, name: str) -> str:
        import boto3  # only needed where a parameter is configured

        return boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]

    def get(self) -> str | None:
        if not self._parameter:
            return os.environ.get("ANTHROPIC_API_KEY") or None
        if self._value is None or time.monotonic() - self._read_at > KEY_REFRESH_SECONDS:
            try:
                value = self._fetch(self._parameter).strip()
            except Exception as error:
                # Say why in the log: from outside, a key that cannot be read
                # and a key that was never set look the same.
                log.warning("cannot read the API key parameter %s: %s", self._parameter, type(error).__name__)
                value = ""
            else:
                if not self.looks_real(value):
                    log.warning("the API key parameter %s holds no usable key yet", self._parameter)
            self._value, self._read_at = value, time.monotonic()
        return self._value if self.looks_real(self._value) else None

    @staticmethod
    def looks_real(value: str | None) -> bool:
        return bool(value) and value.startswith("sk-ant-") and len(value) > 40


class AnthropicApiProvider:
    """Production provider: the Anthropic Messages API with an API key."""

    name = "anthropic"

    def __init__(self, keys: ApiKeySource | None = None) -> None:
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderError("install the 'api' extra to use the Anthropic provider") from exc
        self._anthropic = anthropic
        self._keys = keys or ApiKeySource()
        self._clients: dict[str, object] = {}

    def ready(self) -> bool:
        return self._keys.get() is not None

    def _client(self):
        key = self._keys.get()
        if key is None:
            raise ProviderError("no API key is configured")
        if key not in self._clients:
            self._clients = {key: self._anthropic.Anthropic(api_key=key, timeout=60.0, max_retries=1)}
        return self._clients[key]

    def complete(self, *, system: str, user: str, model: str, max_tokens: int) -> Completion:
        started = time.monotonic()
        try:
            response = self._client().messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                output_config={"effort": "low"},
                messages=[{"role": "user", "content": user}],
            )
        except self._anthropic.APIError as exc:
            raise ProviderError(f"Anthropic API error: {type(exc).__name__}") from exc
        if response.stop_reason == "refusal":
            raise ProviderError("the model declined this request")
        text = "".join(block.text for block in response.content if block.type == "text")
        usage = response.usage
        return Completion(
            text=text,
            model=model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=estimate_cost(model, usage.input_tokens, usage.output_tokens),
            latency_ms=int((time.monotonic() - started) * 1000),
        )


def create_provider(name: str) -> Provider:
    if name == "mock":
        return MockProvider()
    if name == "claude-cli":
        return ClaudeCliProvider()
    if name == "anthropic":
        return AnthropicApiProvider()
    raise ValueError(f"unknown provider {name!r}; use mock, claude-cli or anthropic")
