"""카드 렌더러: 레이아웃·팔레트 선택(최근 중복 회피) → 카드별 PNG·JPG → 규격 검사.

- 한 게시물 안에서는 레이아웃을 통일하고, 카드마다 배경 톤·장식 위치를 바꿔 같은 배경을 반복하지 않는다.
- 텍스트가 넘치면 다른 레이아웃으로 최대 3번 시도하고, 모두 실패하면 RenderError.
- 결과 규격: 1080x1350(이미지·캐러셀) 또는 1080x1920(영상용), sRGB, JPEG ≤ 8MB, 너비 ≤ 1440.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PIL import Image

from app.config import Settings
from app.database.db import Database
from app.design.layouts import LAYOUTS, Canvas, Ctx, TextOverflow, background, compose
from app.schemas import Asset, ContentPackage, Slide
from app.utils.logger import get_logger
from app.utils.timeutil import iso

log = get_logger("design")


class RenderError(RuntimeError):
    pass


def _h(*parts: object) -> int:
    return int(hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def choose_design(settings: Settings, db: Database, run_date: str, exclude: set[str] | None = None) -> tuple[str, str]:
    n = int(settings.get("design.recent_layout_window", 3))
    recent = [r["layout"] for r in db.all("SELECT layout FROM content_posts WHERE layout != '' ORDER BY id DESC LIMIT ?", (n,))]
    conf = settings.designs.get("layouts", {})
    names = [k for k in conf if k in LAYOUTS and k not in (exclude or set())]
    pool = [k for k in names if k not in recent] or names
    usage = {r["layout"]: r["used_count"] for r in db.all("SELECT layout, SUM(used_count) AS used_count FROM design_templates GROUP BY layout")}
    layout = sorted(pool, key=lambda k: (usage.get(k, 0), _h(run_date, k) % 1000))[0]
    pals = conf[layout].get("palettes", ["paper"])
    recent_pals = [r["palette"] for r in db.all("SELECT palette FROM content_posts WHERE palette != '' ORDER BY id DESC LIMIT 2")]
    pal_pool = [p for p in pals if p not in recent_pals] or pals
    palette = pal_pool[_h(run_date, layout, "pal") % len(pal_pool)]
    return layout, palette


def _palette(settings: Settings, name: str) -> dict:
    p = dict(settings.designs.get("palettes", {}).get(name) or {})
    if not p:
        raise RenderError(f"팔레트 없음: {name}")
    return p


def render_slides(settings: Settings, slides: list[Slide], layout: str, palette: str, out_dir: Path, *,
                  category: str, issue_no: int, date: str, vertical: bool = False, prefix: str = "card") -> list[Asset]:
    if layout not in LAYOUTS:
        raise RenderError(f"레이아웃 없음: {layout}")
    size = settings.get("design.video_size" if vertical else "design.image_size", [1080, 1350])
    w, h = int(size[0]), int(size[1])
    pal = _palette(settings, palette)
    spec = LAYOUTS[layout]
    brand = settings.designs.get("brand", {}).get("label", "ISSUE FLOW")
    out_dir.mkdir(parents=True, exist_ok=True)
    assets: list[Asset] = []
    signatures: set[str] = set()
    q = int(settings.get("design.jpeg_quality", 92))
    for i, slide in enumerate(slides):
        tone = "bg" if i % 2 == 0 else "bg2"
        if slide.role in ("cover", "question"):
            tone = "bg"
        c = Canvas(w, h, pal, seed=_h(date, layout, i), vertical=vertical)
        img = background(c, tone)
        ctx = Ctx(idx=i, total=len(slides), category=category, issue_no=issue_no, date=date, brand=brand)
        compose(img, c, spec, slide, ctx)
        sig = hashlib.sha256(img.tobytes()).hexdigest()
        if sig in signatures:
            raise RenderError(f"카드 {i + 1}이 이전 카드와 같은 이미지")
        signatures.add(sig)
        png = out_dir / f"{prefix}_{i + 1:02d}.png"
        jpg = out_dir / f"{prefix}_{i + 1:02d}.jpg"
        img.save(png, "PNG", compress_level=3)
        img.convert("RGB").save(jpg, "JPEG", quality=q, optimize=True, progressive=True)
        size_b = jpg.stat().st_size
        if size_b > int(settings.get("design.max_image_bytes", 8_000_000)) or w > 1440:
            raise RenderError(f"이미지 규격 초과: {jpg.name} {size_b}B, 너비 {w}")
        assets.append(Asset(kind="image" if not vertical else "frame", path=str(jpg), width=w, height=h, bytes=size_b,
                            order=i, meta={"png": str(png), "role": slide.role, "tone": tone}))
    return assets


def render_package(settings: Settings, db: Database, pkg: ContentPackage, out_dir: Path, issue_no: int) -> list[Asset]:
    """레이아웃 넘침 시 다른 레이아웃으로 재시도. 성공한 레이아웃·팔레트를 pkg에 기록."""
    if not pkg.slides:
        return []
    tried: set[str] = set()
    last: Exception | None = None
    layout, palette = (pkg.layout, pkg.palette) if pkg.layout else choose_design(settings, db, pkg.run_date)
    for _ in range(3):
        tried.add(layout)
        try:
            assets = render_slides(settings, pkg.slides, layout, palette, out_dir, category=settings.category(pkg.category).get("name", pkg.category),
                                   issue_no=issue_no, date=pkg.run_date.replace("-", "."))
            pkg.layout, pkg.palette = layout, palette
            _mark_used(db, layout, palette)
            return assets
        except TextOverflow as exc:
            last = exc
            pkg.notes.append(f"{layout} 텍스트 넘침 → 다른 레이아웃: {exc}")
            log.warning("텍스트 넘침(%s): %s", layout, exc)
            layout, palette = choose_design(settings, db, pkg.run_date, exclude=tried)
    raise RenderError(f"모든 레이아웃에서 텍스트 넘침: {last}")


def _mark_used(db: Database, layout: str, palette: str) -> None:
    db.execute(
        "INSERT INTO design_templates(layout, palette, used_count, last_used_at) VALUES (?, ?, 1, ?) "
        "ON CONFLICT(layout, palette) DO UPDATE SET used_count = used_count + 1, last_used_at = excluded.last_used_at",
        (layout, palette, iso()))


def contact_sheet(paths: list[str], out: Path, cols: int = 4, thumb_w: int = 360) -> Path:
    """미리보기용 모아 보기 이미지."""
    ims = [Image.open(p) for p in paths]
    if not ims:
        raise RenderError("미리보기할 이미지 없음")
    th = int(ims[0].height * thumb_w / ims[0].width)
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * thumb_w + (cols + 1) * 16, rows * th + (rows + 1) * 16), "#DDDDDD")
    for i, im in enumerate(ims):
        t = im.convert("RGB").resize((thumb_w, th))
        sheet.paste(t, (16 + (i % cols) * (thumb_w + 16), 16 + (i // cols) * (th + 16)))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, "JPEG", quality=88)
    return out
