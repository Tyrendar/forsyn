"""OpenAI-compatible chat client with precise error classification. Never logs or echoes keys."""

import email.utils
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import requests

from app.llm.catalog import ProviderDef

RETRYABLE = {"timeout", "unreachable", "rate_limited", "server"}


class LlmError(Exception):
    """kind: timeout | unreachable | rate_limited | auth | forbidden | not_found | bad_request |
    server | malformed_output | budget | not_configured"""

    def __init__(
        self, kind: str, message: str, retry_after: float | None = None, status: int | None = None
    ):
        super().__init__(message)
        self.kind, self.retry_after, self.status = kind, retry_after, status

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE


@dataclass
class ChatResult:
    content: str
    provider: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: int


_DURATION = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?$")


def parse_retry_after(headers: dict) -> float | None:
    """Seconds to wait from Retry-After (seconds or HTTP date) or x-ratelimit-reset-* ("1m2.5s")."""
    h = {k.lower(): v for k, v in headers.items()}
    ra = h.get("retry-after")
    if ra:
        try:
            return max(0.0, float(ra))
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(ra)
                return max(0.0, (when - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError):
                pass
    for key in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        v = h.get(key, "").strip()
        if v.endswith("ms") and v[:-2].replace(".", "", 1).isdigit():
            return float(v[:-2]) / 1000
        m = _DURATION.match(v)
        if m and any(m.groups()):
            hh, mm, ss = (float(g) if g else 0.0 for g in m.groups())
            return hh * 3600 + mm * 60 + ss
    return None


def classify_status(status: int, body: str) -> str:
    if status == 429:
        return "rate_limited"
    if status == 401:
        return "auth"
    if status == 403:
        return "forbidden"  # often geo-blocking or a key without access
    if status == 404:
        return "not_found"
    if status in (400, 413, 422):
        return "bad_request"
    if status >= 500:
        return "server"
    return "bad_request"


class OpenAICompatClient:
    def __init__(
        self,
        provider: ProviderDef,
        key: str | None,
        account_id: str | None = None,
        session: Any = None,
        timeout: float = 90,
    ):
        self.p = provider
        self.key = key
        self.base = provider.base_url.replace("{account_id}", account_id or "")
        self.account_id = account_id
        self.http = session or requests.Session()
        self.timeout = max(timeout, provider.timeout_s)

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "User-Agent": "Forsyn research app"}
        if self.key and self.p.code != "ollama":
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def _request(self, method: str, url: str, **kw) -> requests.Response:
        try:
            r = self.http.request(method, url, headers=self._headers(), timeout=self.timeout, **kw)
        except requests.Timeout as exc:
            raise LlmError("timeout", f"{self.p.code}: request timed out") from exc
        except requests.ConnectionError as exc:
            raise LlmError("unreachable", f"{self.p.code}: connection failed") from exc
        if r.status_code >= 400:
            kind = classify_status(r.status_code, r.text)
            raise LlmError(
                kind,
                f"{self.p.code}: HTTP {r.status_code}: {r.text[:200]}",
                parse_retry_after(dict(r.headers)),
                r.status_code,
            )
        return r

    def chat(
        self,
        model: str,
        messages: list[dict],
        max_tokens: int = 2048,
        temperature: float = 0.2,
        json_mode: bool = False,
        extra: dict | None = None,
    ) -> ChatResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        body.update(extra or {})
        t0 = time.perf_counter()
        r = self._request("POST", f"{self.base}/chat/completions", json=body)
        ms = int((time.perf_counter() - t0) * 1000)
        try:
            data = r.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LlmError("malformed_output", f"{self.p.code}: unexpected response shape") from exc
        if not isinstance(content, str) or not content.strip():
            raise LlmError("malformed_output", f"{self.p.code}: empty completion")
        usage = data.get("usage") or {}
        return ChatResult(
            content,
            self.p.code,
            model,
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
            ms,
        )

    def list_models(self) -> set[str]:
        """Model IDs the provider currently serves to this key (live check)."""
        if self.p.code == "cloudflare":
            url = (
                f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}/ai/models/search"
            )
            data = self._request("GET", url, params={"per_page": 200}).json()
            return {m["name"] for m in data.get("result") or []}
        if self.p.code == "github":
            data = self._request("GET", "https://models.github.ai/catalog/models").json()
            return {m["id"] for m in data}
        if self.p.code == "ollama":
            data = self._request("GET", "http://127.0.0.1:11434/api/tags").json()
            return {m["name"] for m in data.get("models") or []}
        data = self._request("GET", f"{self.base}/models").json()
        ids = {m["id"] for m in data.get("data") or []}
        if self.p.code == "gemini":  # Gemini's OpenAI-compatible list prefixes "models/"
            ids |= {i.removeprefix("models/") for i in ids}
        return ids
