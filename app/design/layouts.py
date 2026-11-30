"""레이아웃 8종. 공통 원칙: 여백·타이포그래피 중심, 강조색 1개, 가는 선과 작은 메타 라벨.

각 레이아웃은 LayoutSpec(제목 서체·정렬·세로 기준·장식 함수)으로 정의하고, 카드 역할(cover/problem/fact/…)별
배치는 공통 compose()가 맡는다. 텍스트가 최소 글자 크기로도 상자에 안 들어가면 TextOverflow (= 렌더 실패).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Callable

from PIL import Image, ImageChops, ImageDraw

from app.design import fonts
from app.schemas import Slide


class TextOverflow(RuntimeError):
    pass


# ---------------------------------------------------------------- 텍스트 배치
def _text_w(font, text: str) -> int:
    b = font.getbbox(text)
    return b[2] - b[0]


def wrap(text: str, font, max_w: int) -> list[str]:
    lines: list[str] = []
    for para in (text or "").split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            trial = (cur + " " + w).strip()
            if _text_w(font, trial) <= max_w:
                cur = trial
                continue
            if cur:
                lines.append(cur)
            if _text_w(font, w) <= max_w:
                cur = w
            else:  # 한 단어가 너무 길면 글자 단위로 자른다
                cur = ""
                for ch in w:
                    if _text_w(font, cur + ch) > max_w and cur:
                        lines.append(cur)
                        cur = ch
                    else:
                        cur += ch
        lines.append(cur)
    return [l for l in lines]


@dataclass
class Block:
    text: str
    kind: str = "bold"
    max_size: int = 64
    min_size: int = 28
    color: str = "fg"
    spacing: float = 1.38
    highlight: bool = False
    max_lines: int = 0
    tracking_tight: bool = False
    # 배치 결과
    font: object = None
    lines: list[str] = field(default_factory=list)
    line_h: int = 0

    @property
    def height(self) -> int:
        return self.line_h * len(self.lines)


def fit(block: Block, max_w: int, max_h: int) -> Block:
    size = block.max_size
    while size >= block.min_size:
        f = fonts.load(block.kind, size)
        lines = wrap(block.text, f, max_w)
        lh = int(size * block.spacing)
        if lh * len(lines) <= max_h and (not block.max_lines or len(lines) <= block.max_lines):
            if not _orphan(lines) or size - 2 < block.min_size:
                block.font, block.lines, block.line_h = f, lines, lh
                return block
        size -= 2
    raise TextOverflow(f"텍스트 넘침: '{block.text[:24]}…' ({max_w}x{max_h}, 최소 {block.min_size}px)")


def _orphan(lines: list[str]) -> bool:
    """마지막 줄에 한두 글자만 남는 '과부 줄'을 피한다 (자연스러운 조판)."""
    return len(lines) >= 2 and len(lines[-1].replace(" ", "")) <= 2


def draw_block(d: ImageDraw.ImageDraw, b: Block, x: int, y: int, w: int, pal: dict, align: str = "left") -> int:
    color = pal.get(b.color, b.color)
    for line in b.lines:
        lw = _text_w(b.font, line)
        lx = x if align == "left" else x + (w - lw) // 2
        fill = color
        if b.highlight and line.strip():
            if _is_dark(pal["bg"]):
                fill = pal["accent"]  # 어두운 배경은 형광펜 대신 강조색 글자
            else:
                # 형광펜처럼 글자 아래쪽 절반에만 칠한다 (취소선처럼 보이지 않게)
                size = getattr(b.font, "size", b.line_h)
                top, bottom = y + int(size * 0.62), y + int(size * 1.18)
                marker = pal["accent"] if pal["accent"] != pal["fg"] else pal["bg2"]
                d.rectangle([lx - 4, top, lx + lw + 4, bottom], fill=marker)
        d.text((lx, y), line, font=b.font, fill=fill)
        y += b.line_h
    return y


def _is_dark(hex_color: str) -> bool:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return (0.299 * r + 0.587 * g + 0.114 * b) < 128


# ---------------------------------------------------------------- 캔버스
@dataclass
class Canvas:
    w: int
    h: int
    pal: dict
    seed: int
    vertical: bool = False

    @property
    def s(self) -> float:
        return self.w / 1080

    @property
    def margin(self) -> int:
        return int(88 * self.s)

    @property
    def top(self) -> int:  # 세로 영상은 위 12% UI 영역을 피한다
        return int(self.h * 0.12) if self.vertical else self.margin

    @property
    def bottom(self) -> int:  # 세로 영상은 아래 20%를 피한다
        return self.h - (int(self.h * 0.20) if self.vertical else self.margin)


def background(c: Canvas, tone: str) -> Image.Image:
    img = Image.new("RGB", (c.w, c.h), c.pal[tone])
    amp = int(c.pal.get("grain", 0) or 0)
    if amp:
        noise = Image.effect_noise((c.w // 2, c.h // 2), 40).resize((c.w, c.h)).convert("RGB")
        # 종이 질감: 아주 약하게 섞는다 (눈에 띄지 않는 수준)
        img = Image.blend(img, ImageChops.multiply(img, noise.point(lambda v: 255 - amp * 4 + (v * amp * 4) // 255)), 0.5)
    return img


# ---------------------------------------------------------------- 레이아웃 명세
@dataclass
class Ctx:
    idx: int
    total: int
    category: str
    issue_no: int
    date: str
    brand: str


@dataclass
class LayoutSpec:
    name: str
    title_kind: str
    align: str
    anchor: str  # top | middle | bottom
    title_max: int
    width_ratio: float
    decorate: Callable[[ImageDraw.ImageDraw, Canvas, Ctx, Slide], tuple[int, int]]  # → (content_top, content_bottom)


def _small(c: Canvas, size: int = 26, kind: str = "regular"):
    return fonts.load(kind, int(size * c.s))


def _page(c: Canvas, ctx: Ctx) -> str:
    return f"{ctx.idx + 1:02d} / {ctx.total:02d}" if ctx.total > 1 else f"No.{ctx.issue_no:03d}"


def deco_cinematic(d, c: Canvas, ctx: Ctx, slide: Slide):
    m, f = c.margin, _small(c, 24)
    d.text((m, c.top), ctx.brand, font=_small(c, 24, "bold"), fill=c.pal["fg"])
    d.text((c.w - m - _text_w(f, ctx.category), c.top), ctx.category, font=f, fill=c.pal["muted"])
    d.line([m, c.bottom, c.w - m, c.bottom], fill=c.pal["muted"], width=1)
    d.text((c.w - m - _text_w(f, _page(c, ctx)), c.bottom + int(14 * c.s)), _page(c, ctx), font=f, fill=c.pal["muted"])
    return c.top + int(120 * c.s), c.bottom - int(40 * c.s)


def deco_editorial(d, c: Canvas, ctx: Ctx, slide: Slide):
    m, f = c.margin, _small(c, 24)
    y = c.top
    d.line([m, y, c.w - m, y], fill=c.pal["fg"], width=max(2, int(2 * c.s)))
    d.text((m, y + int(16 * c.s)), f"{ctx.brand}  —  {ctx.category}", font=f, fill=c.pal["fg"])
    no = f"No.{ctx.issue_no:03d}"
    d.text((c.w - m - _text_w(f, no), y + int(16 * c.s)), no, font=f, fill=c.pal["muted"])
    pf = _small(c, 72, "light")
    d.text((m, c.bottom - int(78 * c.s)), f"{ctx.idx + 1:02d}", font=pf, fill=c.pal["muted"])
    return y + int(130 * c.s), c.bottom - int(120 * c.s)


def deco_bold(d, c: Canvas, ctx: Ctx, slide: Slide):
    m, f = c.margin, _small(c, 24, "bold")
    d.text((m, c.top), ctx.brand, font=f, fill=c.pal["fg"])
    pg = _page(c, ctx)
    d.text((c.w - m - _text_w(f, pg), c.top), pg, font=f, fill=c.pal["fg"])
    return c.top + int(110 * c.s), c.bottom


def deco_split(d, c: Canvas, ctx: Ctx, slide: Slide):
    m, f = c.margin, _small(c, 24)
    d.text((m, c.top), ctx.brand, font=_small(c, 24, "bold"), fill=c.pal["fg"])
    d.text((c.w - m - _text_w(f, _page(c, ctx)), c.top), _page(c, ctx), font=f, fill=c.pal["muted"])
    mid = (c.top + c.bottom) // 2 + int(40 * c.s)
    d.line([m, mid, c.w - m, mid], fill=c.pal["fg"], width=max(2, int(2 * c.s)))
    d.ellipse([c.w - m - 14, mid - 7, c.w - m, mid + 7], fill=c.pal["accent"] if c.pal["accent"] != c.pal["bg"] else c.pal["fg"])
    return c.top + int(110 * c.s), c.bottom


def deco_newspaper(d, c: Canvas, ctx: Ctx, slide: Slide):
    m = c.margin
    y = c.top
    w = max(1, int(1 * c.s))
    d.line([m, y, c.w - m, y], fill=c.pal["fg"], width=max(3, int(3 * c.s)))
    d.line([m, y + int(8 * c.s), c.w - m, y + int(8 * c.s)], fill=c.pal["fg"], width=w)
    mf = fonts.load("serif", int(40 * c.s))
    title = ctx.brand.title()
    d.text(((c.w - _text_w(mf, title)) // 2, y + int(22 * c.s)), title, font=mf, fill=c.pal["fg"])
    yy = y + int(86 * c.s)
    d.line([m, yy, c.w - m, yy], fill=c.pal["fg"], width=w)
    f = _small(c, 22)
    d.text((m, yy + int(10 * c.s)), ctx.date, font=f, fill=c.pal["muted"])
    sec = f"{ctx.category} · {_page(c, ctx)}"
    d.text((c.w - m - _text_w(f, sec), yy + int(10 * c.s)), sec, font=f, fill=c.pal["muted"])
    yy2 = yy + int(48 * c.s)
    d.line([m, yy2, c.w - m, yy2], fill=c.pal["fg"], width=w)
    return yy2 + int(50 * c.s), c.bottom


def deco_statistic(d, c: Canvas, ctx: Ctx, slide: Slide):
    m = c.margin
    big = fonts.load("light", int(200 * c.s))
    num = f"{ctx.idx + 1:02d}"
    d.text((m - int(8 * c.s), c.top - int(40 * c.s)), num, font=big, fill=c.pal["bg2"] if c.pal["bg2"] != c.pal["bg"] else c.pal["muted"])
    f = _small(c, 24, "bold")
    d.text((c.w - m - _text_w(f, ctx.brand), c.top), ctx.brand, font=f, fill=c.pal["fg"])
    return c.top + int(230 * c.s), c.bottom


def deco_documentary(d, c: Canvas, ctx: Ctx, slide: Slide):
    m = c.margin
    inset = int(36 * c.s)
    d.rectangle([inset, inset, c.w - inset, c.h - inset], outline=c.pal["muted"], width=1)
    f = _small(c, 22)
    r = int(7 * c.s)
    d.ellipse([m, c.top + 6, m + 2 * r, c.top + 6 + 2 * r], fill=c.pal["accent"])
    d.text((m + 3 * r, c.top), f"기록 {ctx.idx + 1:02d}  ·  {ctx.category}", font=f, fill=c.pal["muted"])
    d.text((c.w - m - _text_w(f, ctx.date), c.top), ctx.date, font=f, fill=c.pal["muted"])
    return c.top + int(160 * c.s), c.bottom - int(30 * c.s)


def deco_infographic(d, c: Canvas, ctx: Ctx, slide: Slide):
    m = c.margin
    step = int(54 * c.s)
    rng = random.Random(c.seed)
    off = rng.randint(0, step - 1)
    for x in range(m + off, c.w - m, step):  # 아주 옅은 점 격자
        for y in range(c.top + off, c.bottom, step):
            d.point((x, y), fill=c.pal["muted"])
    f = _small(c, 24, "bold")
    d.text((m, c.top), ctx.brand, font=f, fill=c.pal["fg"])
    r = int(26 * c.s)
    cx, cy = c.w - m - r, c.top + r // 2
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c.pal["fg"], width=max(2, int(2 * c.s)))
    n = str(ctx.idx + 1)
    nf = _small(c, 24, "bold")
    d.text((cx - _text_w(nf, n) // 2, cy - int(16 * c.s)), n, font=nf, fill=c.pal["fg"])
    return c.top + int(120 * c.s), c.bottom


LAYOUTS: dict[str, LayoutSpec] = {
    "cinematic_poster": LayoutSpec("cinematic_poster", "bold", "left", "bottom", 92, 0.86, deco_cinematic),
    "editorial_magazine": LayoutSpec("editorial_magazine", "serif", "left", "top", 84, 0.80, deco_editorial),
    "bold_typography": LayoutSpec("bold_typography", "bold", "left", "middle", 128, 0.92, deco_bold),
    "split_comparison": LayoutSpec("split_comparison", "bold", "left", "top", 80, 0.84, deco_split),
    "newspaper": LayoutSpec("newspaper", "serif", "center", "top", 80, 0.90, deco_newspaper),
    "statistic_focus": LayoutSpec("statistic_focus", "bold", "left", "top", 84, 0.86, deco_statistic),
    "documentary": LayoutSpec("documentary", "regular", "center", "bottom", 64, 0.84, deco_documentary),
    "minimal_infographic": LayoutSpec("minimal_infographic", "bold", "left", "middle", 78, 0.82, deco_infographic),
}


# ---------------------------------------------------------------- 역할별 구성
def _kicker(d, c: Canvas, text: str, x: int, y: int, align: str, w: int) -> int:
    f = fonts.load("bold", int(26 * c.s))
    tw = _text_w(f, text)
    lx = x if align == "left" else x + (w - tw) // 2
    bar = int(36 * c.s)
    if align == "left":
        d.line([lx, y + int(17 * c.s), lx + bar, y + int(17 * c.s)], fill=c.pal["accent"] if c.pal["accent"] != c.pal["bg"] else c.pal["fg"], width=max(3, int(4 * c.s)))
        lx += bar + int(14 * c.s)
    d.text((lx, y), text, font=f, fill=c.pal["muted"] if c.pal["muted"] else c.pal["fg"])
    return y + int(64 * c.s)


def _stack(d, c: Canvas, spec: LayoutSpec, blocks: list[tuple[Block, float]], top: int, bottom: int,
           kicker: str = "") -> None:
    m = c.margin
    w = int((c.w - 2 * m) * spec.width_ratio) if spec.align == "left" else c.w - 2 * m
    x = m
    avail = bottom - top - (int(64 * c.s) if kicker else 0)
    gap = int(36 * c.s)
    avail_blocks = avail - gap * (len(blocks) - 1)
    for b, frac in blocks:
        fit(b, w, max(int(avail_blocks * frac), b.min_size * 2))
    total = sum(b.height for b, _ in blocks) + gap * (len(blocks) - 1) + (int(64 * c.s) if kicker else 0)
    if total > bottom - top:
        raise TextOverflow(f"카드 전체 높이 초과 ({total}>{bottom - top})")
    y = {"top": top, "middle": top + (bottom - top - total) // 2, "bottom": bottom - total}[spec.anchor]
    if kicker:
        y = _kicker(d, c, kicker, x, y, spec.align, w)
    for i, (b, _) in enumerate(blocks):
        y = draw_block(d, b, x, y, w, c.pal, spec.align) + (gap if i < len(blocks) - 1 else 0)


def compose(img: Image.Image, c: Canvas, spec: LayoutSpec, slide: Slide, ctx: Ctx) -> None:
    d = ImageDraw.Draw(img)
    top, bottom = spec.decorate(d, c, ctx, slide)
    tk, tmax = spec.title_kind, int(spec.title_max * c.s)
    if c.vertical:
        tmax = int(tmax * 1.08)
    role = slide.role
    if role == "perspectives":
        _split(d, c, spec, slide, top, bottom)
        return
    if role == "fact":
        _stat(d, c, spec, slide, top, bottom)
        return
    if role == "cover" and slide.emphasis:  # 단일 이미지 게시물
        blocks = [(Block(slide.title, tk, tmax, int(40 * c.s)), 0.36),
                  (Block(slide.emphasis, "bold", int(44 * c.s), int(28 * c.s), highlight=True), 0.24),
                  (Block(slide.body, "regular", int(34 * c.s), int(24 * c.s), color="fg"), 0.2),
                  (Block(slide.source_note, "bold", int(32 * c.s), int(24 * c.s), color="muted"), 0.14)]
        _stack(d, c, spec, blocks, top, bottom)
        return
    if role == "cover":
        blocks = [(Block(slide.title, tk, tmax, int(44 * c.s), spacing=1.28), 0.68),
                  (Block(slide.body, "regular", int(34 * c.s), int(24 * c.s), color="muted"), 0.28)]
        _stack(d, c, spec, blocks, top, bottom)
        return
    if role == "question":
        blocks = [(Block(slide.body, tk, int(tmax * 0.82), int(36 * c.s), spacing=1.32), 0.9)]
        _stack(d, c, spec, blocks, top, bottom, kicker=slide.title)
        return
    # problem / scene / core / conclusion
    main_kind = "regular" if role == "scene" else ("serif" if tk == "serif" else "bold")
    blocks = [(Block(slide.body, main_kind, int(62 * c.s), int(30 * c.s), spacing=1.45), 0.62)]
    if slide.emphasis:
        blocks.append((Block(slide.emphasis, "bold", int(44 * c.s), int(26 * c.s), highlight=True, spacing=1.5), 0.3))
    _stack(d, c, spec, blocks, top, bottom, kicker=slide.title)


def _split(d, c: Canvas, spec: LayoutSpec, s: Slide, top: int, bottom: int) -> None:
    m = c.margin
    w = c.w - 2 * m
    y = _kicker(d, c, s.title, m, top, "left", w)
    half = (bottom - y) // 2
    for i, (label, text) in enumerate([(s.left_label, s.left), (s.right_label, s.right)]):
        y0 = y + i * half + (int(24 * c.s) if i else 0)
        lb = fit(Block(label, "bold", int(30 * c.s), int(22 * c.s), color="muted", max_lines=2), w, int(half * 0.3))
        yy = draw_block(d, lb, m, y0, w, c.pal)
        tb = fit(Block(text, spec.title_kind, int(64 * c.s), int(30 * c.s), spacing=1.3), w, int(half * 0.62))
        draw_block(d, tb, m, yy + int(10 * c.s), w, c.pal)
    if spec.name != "split_comparison":
        mid = y + half
        d.line([m, mid, c.w - m, mid], fill=c.pal["muted"], width=max(1, int(2 * c.s)))


def _stat(d, c: Canvas, spec: LayoutSpec, s: Slide, top: int, bottom: int) -> None:
    m = c.margin
    w = c.w - 2 * m
    y = _kicker(d, c, s.title, m, top, "left", w)
    big = fit(Block(s.emphasis, "bold", int(220 * c.s), int(80 * c.s), spacing=1.1, max_lines=1), w, int((bottom - y) * 0.42))
    y = draw_block(d, big, m - int(6 * c.s), y, w, c.pal)
    d.line([m, y + int(8 * c.s), m + int(120 * c.s), y + int(8 * c.s)], fill=c.pal["accent"] if c.pal["accent"] != c.pal["bg"] else c.pal["fg"], width=max(4, int(6 * c.s)))
    y += int(48 * c.s)
    body = fit(Block(s.body, "regular", int(44 * c.s), int(26 * c.s)), int(w * 0.92), int((bottom - y) * 0.6))
    y = draw_block(d, body, m, y, w, c.pal) + int(30 * c.s)
    note = fit(Block(s.source_note, "regular", int(22 * c.s), int(16 * c.s), color="muted"), w, max(1, bottom - y))
    draw_block(d, note, m, bottom - note.height, w, c.pal)
