"""로거: 토큰·App Secret·API 키가 로그에 찍히지 않도록 마스킹 필터를 건다."""

from __future__ import annotations

import logging
import os
import re
import sys

_SECRET_ENV = (
    "THREADS_ACCESS_TOKEN", "THREADS_APP_SECRET", "GEMINI_API_KEY", "STATE_DB_KEY",
    "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "CLOUDFLARE_R2_ACCESS_KEY_ID", "ECOS_API_KEY", "GH_TOKEN", "GITHUB_TOKEN",
)
_PATTERNS = [
    re.compile(r"(access_token=)[^&\s\"']+"),
    re.compile(r"(client_secret=)[^&\s\"']+"),
    re.compile(r"(key=)[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(\"access_token\"\s*:\s*\")[^\"]+"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+"),
    re.compile(r"\b(TH|IG|EA)[A-Za-z0-9]{40,}\b"),  # Threads/Meta 토큰 형태
]
_extra_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    """실행 중 새로 얻은 비밀값(갱신된 토큰 등)도 마스킹 대상에 넣는다."""
    if value and len(value) >= 8:
        _extra_secrets.add(value)


def mask(text: str) -> str:
    if not text:
        return text
    out = str(text)
    for name in _SECRET_ENV:
        v = (os.environ.get(name) or "").strip()
        if len(v) >= 8:
            out = out.replace(v, "***")
    for v in _extra_secrets:
        out = out.replace(v, "***")
    for p in _PATTERNS[:-1]:
        out = p.sub(lambda m: m.group(1) + "***", out)
    out = _PATTERNS[-1].sub("***", out)
    return out


class _MaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        record.msg = mask(msg)
        record.args = ()
        return True


_configured = False


def get_logger(name: str = "issueflow") -> logging.Logger:
    global _configured
    logger = logging.getLogger("issueflow")
    if not _configured:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
        handler.addFilter(_MaskFilter())
        logger.addHandler(handler)
        logger.setLevel(os.environ.get("ISSUEFLOW_LOG_LEVEL", "INFO"))
        logger.propagate = False
        _configured = True
    return logger if name == "issueflow" else logger.getChild(name.split(".")[-1])
