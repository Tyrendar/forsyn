"""Structured logging with secret redaction."""

import json
import logging
import re
from datetime import UTC, datetime

# Masks credentials in URLs (scheme://user:pass@host) and key=value style secrets.
_URL_CREDS = re.compile(r"(://[^:/@\s]+:)[^@\s]+(@)")
_KV_SECRET = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|authorization)(\"?\s*[=:]\s*)(\"?)[^\s\",]+"
)


# Bearer tokens and common provider key formats appearing anywhere in a message.
_BEARER = re.compile(r"(?i)\b(bearer\s+)[^\s\",]+")
_KEYLIKE = re.compile(r"\b(sk-|gsk_|AIza|ghp_|github_pat_|xai-)[A-Za-z0-9_\-]{8,}")


def redact(text: str) -> str:
    text = _URL_CREDS.sub(r"\1***\2", text)
    text = _BEARER.sub(r"\1***", text)
    text = _KEYLIKE.sub(r"\1***", text)
    return _KV_SECRET.sub(r"\1\2\3***", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        return True


class RedactingFormatter(logging.Formatter):
    """Plain-text formatter that also redacts tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO", as_json: bool = True) -> None:
    handler = logging.StreamHandler()
    handler.addFilter(RedactingFilter())
    plain = RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    handler.setFormatter(JsonFormatter() if as_json else plain)
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # Route uvicorn's own loggers through the same redacting handler.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
