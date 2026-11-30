"""텍스트 도우미: Threads 글자 수, 유사도, 정규화."""

from __future__ import annotations

import re
import unicodedata


def _is_emoji(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x1F000 <= cp <= 0x1FAFF
        or 0x2600 <= cp <= 0x27BF
        or 0x1F900 <= cp <= 0x1F9FF
        or cp in (0x200D, 0xFE0F)
        or 0x2B00 <= cp <= 0x2BFF
    )


def threads_length(text: str) -> int:
    """Threads 문서: 텍스트는 500자 제한, 이모지는 UTF-8 바이트 수로 센다.
    일반 문자는 1자, 이모지(및 결합 문자)는 UTF-8 바이트 수로 보수적으로 계산한다."""
    total = 0
    for ch in text:
        total += len(ch.encode("utf-8")) if _is_emoji(ch) else 1
    return total


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", normalize(text))


def bigrams(text: str) -> set[str]:
    t = compact(text)
    return {t[i : i + 2] for i in range(len(t) - 1)} if len(t) > 1 else {t}


def similarity(a: str, b: str) -> float:
    """문자 2-gram 자카드 유사도 (한국어 짧은 문장에 형태소 분석기 없이 쓰기 좋다)."""
    x, y = bigrams(a), bigrams(b)
    if not x or not y:
        return 0.0
    return len(x & y) / len(x | y)


def keyword_overlap(a: list[str], b: list[str]) -> float:
    sa, sb = {compact(k) for k in a if k}, {compact(k) for k in b if k}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


def text_fingerprint(text: str, n: int = 120) -> str:
    """게시 확인용: 공백·문장부호를 뺀 앞부분."""
    return compact(text)[:n]
