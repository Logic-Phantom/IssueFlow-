"""폰트 해석: designs.yaml 후보를 앞에서부터 찾는다. 한글 글리프가 있는 폰트만 쓴다."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

from app.config import ROOT, get_settings


class FontMissing(RuntimeError):
    pass


def _candidates(kind: str) -> list[str]:
    fonts = get_settings().designs.get("fonts", {})
    return list(fonts.get(kind) or []) + list(fonts.get("bold") or []) + list(fonts.get("regular") or [])


@lru_cache(maxsize=16)
def font_path(kind: str) -> str:
    for c in _candidates(kind):
        p = Path(c).expanduser()
        if not p.is_absolute():
            p = ROOT / p
        if p.exists() and _has_hangul(str(p)):
            return str(p)
    raise FontMissing(f"한글 폰트를 찾을 수 없습니다 ({kind}). Ubuntu: sudo apt-get install fonts-nanum")


def _has_hangul(path: str) -> bool:
    try:
        f = ImageFont.truetype(path, 40)
        box = f.getbbox("한")
        return (box[2] - box[0]) > 10
    except Exception:
        return False


@lru_cache(maxsize=256)
def load(kind: str, size: int) -> ImageFont.FreeTypeFont:
    path = font_path(kind)
    f = ImageFont.truetype(path, size)
    if path.endswith("-VF.ttf"):  # 가변 폰트는 굵기를 지정
        try:
            f.set_variation_by_name("Bold" if kind in ("bold", "serif") else ("Light" if kind == "light" else "Regular"))
        except Exception:
            pass
    return f
