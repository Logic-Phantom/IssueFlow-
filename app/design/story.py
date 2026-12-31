"""대화 캡처 이미지 (content.style: story). Pillow로만 그린다.

휴대폰 화면(말풍선·문자·잠금화면 알림·최근 검색어)을 그린 뒤, 책상 위에 놓인 휴대폰을 비스듬히 찍은 사진처럼 앉힌다.
- 특정 앱의 로고·이름·아이콘은 쓰지 않는다. 화면 모양만 일반적인 메신저·알림처럼 그린다.
- 지어낸 대화이므로 story.label("각색한 이야기")을 사진 아래에 반드시 넣는다. 문구가 없으면 그리지 않는다.
- 글이 화면을 넘치면 글자를 줄이고, 최소 크기로도 넘치면 TextOverflow.
"""

from __future__ import annotations

import hashlib
import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from app.config import Settings
from app.content import story as storymod
from app.design import fonts
from app.design.layouts import TextOverflow, wrap
from app.schemas import Asset, Story

SW, SH = 1170, 2080          # 휴대폰 화면(그리는 크기). 사진에는 줄여서 들어가 글자가 매끈해진다
PAD = 48
VISIBLE = 1500               # 사진에 보이는 화면 높이 (이보다 길면 휴대폰을 더 작게 앉힌다)
SURFACES = ("wood", "stone", "fabric")
WALLPAPERS = (((232, 122, 104), (250, 190, 120), (40, 96, 140)), ((60, 84, 150), (150, 120, 190), (240, 170, 160)),
              ((24, 70, 78), (70, 140, 130), (232, 200, 140)))


def _font(kind: str, size: int):
    return fonts.load(kind, size)


def _w(font, text: str) -> int:
    return int(font.getlength(text))


def _rows(text: str, font, max_w: int) -> list[str]:
    """줄바꿈. 마지막 줄에 한두 글자만 남으면 같은 줄 수 안에서 폭을 줄여 고르게 나눈다."""
    rows = wrap(text, font, max_w)
    for k in (0.92, 0.84, 0.76, 0.68, 0.6):
        if len(rows) < 2 or len(rows[-1].replace(" ", "")) > 2:
            break
        trial = wrap(text, font, int(max_w * k))
        if len(trial) > len(rows):
            break
        rows = trial
    return rows


def _mix(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


# ---------------------------------------------------------------- 화면 공통
def _status_bar(d: ImageDraw.ImageDraw, clock: str, fg: str) -> None:
    d.text((92, 44), clock, font=_font("bold", 46), fill=fg)
    x = SW - 300
    for i in range(4):  # 신호
        h = 14 + i * 8
        d.rounded_rectangle([x + i * 15, 88 - h, x + i * 15 + 10, 88], 3, fill=fg)
    cx, cy = SW - 200, 86  # 와이파이
    for r in (34, 22):
        d.arc([cx - r, cy - r, cx + r, cy + r], 225, 315, fill=fg, width=7)
    d.ellipse([cx - 6, cy - 9, cx + 6, cy + 3], fill=fg)
    d.rounded_rectangle([SW - 150, 54, SW - 80, 88], 10, outline=fg, width=4)
    d.rounded_rectangle([SW - 143, 61, SW - 102, 81], 5, fill=fg)
    d.rounded_rectangle([SW - 76, 64, SW - 70, 78], 3, fill=fg)


def _avatar(d: ImageDraw.ImageDraw, x: int, y: int, size: int, bg: str, fg: str, initial: str = "") -> None:
    d.rounded_rectangle([x, y, x + size, y + size], int(size * 0.4), fill=bg)
    if initial:
        f = _font("bold", int(size * 0.46))
        d.text((x + size / 2, y + size / 2), initial, font=f, fill=fg, anchor="mm")
        return
    cx = x + size / 2
    d.ellipse([cx - size * 0.16, y + size * 0.2, cx + size * 0.16, y + size * 0.52], fill=fg)
    d.pieslice([cx - size * 0.3, y + size * 0.56, cx + size * 0.3, y + size * 1.1], 180, 360, fill=fg)


def _screen_clock(s: Story) -> str:
    """상태 표시줄 시각: 마지막 메시지 시각에 맞춘다."""
    if s.clock:
        return s.clock
    for ln in reversed(s.lines):
        if ":" in ln.time:
            return ln.time.split()[-1]
    return "9:41"


# ---------------------------------------------------------------- 말풍선 화면
def _bubbles(s: Story, size: int) -> tuple[Image.Image, int]:
    """(화면, 내용이 끝난 y). chat = 어두운 화면·노란 말풍선, message = 검은 화면·파란 말풍선."""
    chat = s.kind == "chat"
    bg = "#111214" if chat else "#000000"
    mine, mine_fg = ("#FEE500", "#191919") if chat else ("#2F7CF6", "#FFFFFF")
    other, other_fg = ("#2B2C30", "#F1F1F1") if chat else ("#2A2A2D", "#F4F4F4")
    img = Image.new("RGB", (SW, SH), bg)
    d = ImageDraw.Draw(img)
    _status_bar(d, _screen_clock(s), "#F2F2F2")
    muted = "#8D8F94"
    if chat:
        d.line([(78, 190), (52, 216), (78, 242)], fill="#F2F2F2", width=8, joint="curve")
        d.text((SW / 2, 216), s.name, font=_font("bold", 50), fill="#F2F2F2", anchor="mm")
        for i in range(3):
            d.rounded_rectangle([SW - 110, 194 + i * 19, SW - 58, 200 + i * 19], 3, fill="#F2F2F2")
        y = 320
    else:
        d.line([(84, 200), (56, 230), (84, 260)], fill="#3D8BFF", width=9, joint="curve")
        d.ellipse([SW / 2 - 62, 150, SW / 2 + 62, 274], fill="#5B4B8A")
        d.text((SW / 2, 212), s.name[:1], font=_font("bold", 60), fill="#FFFFFF", anchor="mm")
        d.text((SW / 2, 318), s.name, font=_font("bold", 38), fill="#F2F2F2", anchor="mm")
        first = next((ln.time for ln in s.lines if ln.time), "")
        d.text((SW / 2, 408), f"(오늘) {first}".strip() if first else "오늘", font=_font("regular", 32), fill=muted, anchor="mm")
        y = 470
    f, small = _font("regular", size), _font("regular", 31)
    lh, px, py = int(size * 1.36), int(size * 0.72), int(size * 0.5)
    left = PAD + (140 if chat else 0)
    max_w = int(SW * (0.60 if chat else 0.68))
    prev = None
    last_mine = max((i for i, ln in enumerate(s.lines) if ln.who == "me" and not ln.typing), default=-1)
    for i, ln in enumerate(s.lines):
        me = ln.who == "me"
        new = prev != ln.who
        y += (int(size * 0.72) if new else int(size * 0.24)) if prev else 0
        if chat and not me and new:
            _avatar(d, PAD, y, 112, "#9CC9F5", "#5B9DE0")
            d.text((left, y + 2), s.name, font=_font("regular", 38), fill="#C9CBD0")
            y += 58
        rows = ["● ● ●"] if ln.typing else _rows(ln.text, f, max_w)
        bw = max(_w(f, r) for r in rows) + px * 2
        bh = lh * len(rows) + py * 2 - int(size * 0.2)
        x = SW - PAD - bw if me else left
        fill, fg = (mine, mine_fg) if me else (other, other_fg)
        if ln.typing:
            fill, fg = "#2A2A2D", "#8A8A8E"
        d.rounded_rectangle([x, y, x + bw, y + bh], min(int(size * 0.8), bh // 2), fill=fill)
        if chat and new:  # 말꼬리
            tip = [(x + bw - 26, y + 6), (x + bw + 16, y + 2), (x + bw - 4, y + 40)] if me else [(x + 26, y + 6), (x - 16, y + 2), (x + 4, y + 40)]
            d.polygon(tip, fill=fill)
        elif not chat and (i + 1 == len(s.lines) or s.lines[i + 1].who != ln.who):
            tip = [(x + bw - 44, y + bh), (x + bw + 14, y + bh + 6), (x + bw - 8, y + bh - 44)] if me else [(x + 44, y + bh), (x - 14, y + bh + 6), (x + 8, y + bh - 44)]
            d.polygon(tip, fill=fill)
        for j, r in enumerate(rows):
            d.text((x + px, y + py + j * lh), r, font=f, fill=fg)
        nxt = s.lines[i + 1] if i + 1 < len(s.lines) else None
        if chat and ln.time and not (nxt and nxt.who == ln.who and nxt.time == ln.time):  # 같은 분에 이어 보낸 말은 마지막에만 시각
            tw = _w(small, ln.time)
            d.text((x - tw - 16 if me else x + bw + 16, y + bh - 40), ln.time, font=small, fill=muted)
        y += bh
        if not chat and i == last_mine:
            t = "읽음"
            d.text((SW - PAD - _w(small, t), y + 14), t, font=small, fill=muted)
            y += 48
        prev = ln.who
    return img, y


# ---------------------------------------------------------------- 알림 화면
def _notice(img: Image.Image, y: int, sender: str, text: str, when: str, *, dark: bool, size: int) -> int:
    """반투명 알림 카드 한 장을 그리고 끝난 y를 돌려준다."""
    f, bold, small = _font("regular", size), _font("bold", size), _font("regular", int(size * 0.76))
    x0, x1, tx = 40, SW - 40, 40 + 168
    rows = _rows(text, f, x1 - tx - 44)
    if len(rows) > 4:
        raise TextOverflow(f"알림 넘침: '{text[:20]}…'")
    lh = int(size * 1.34)
    h = max(170, 40 + int(size * 1.4) + lh * len(rows) + 30)
    box = (x0, y, x1, y + h)
    glass = img.crop(box).filter(ImageFilter.GaussianBlur(22))
    glass = Image.blend(glass, Image.new("RGB", glass.size, "#1B1C20" if dark else "#FFFFFF"), 0.42 if dark else 0.86)
    mask = Image.new("L", glass.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, glass.width - 1, glass.height - 1], 52, fill=255)
    img.paste(glass, box[:2], mask)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box, 52, outline="#6C6F78" if dark else "#D9DADF", width=2)
    fg, muted = ("#F7F7F7", "#C2C5CC") if dark else ("#17181A", "#85878D")
    _avatar(d, x0 + 34, y + (h - 104) // 2, 104, "#8FA7D8", "#FFFFFF", sender[:1])
    d.text((tx, y + 34), sender, font=bold, fill=fg)
    d.text((x1 - 40 - _w(small, when), y + 40), when, font=small, fill=muted)
    for j, r in enumerate(rows):
        d.text((tx, y + 34 + int(size * 1.4) + j * lh), r, font=f, fill=fg)
    return y + h


def _wallpaper(rnd: random.Random) -> Image.Image:
    a, b, c = rnd.choice(WALLPAPERS)
    small = Image.new("RGB", (60, 108))
    px = small.load()
    p = rnd.uniform(0, 3)
    for yy in range(108):
        for xx in range(60):
            t = yy / 108 + 0.16 * math.sin(xx / 13 + p)
            px[xx, yy] = _mix(a, b, min(1, max(0, t * 2))) if t < 0.5 else _mix(b, c, min(1, (t - 0.5) * 2))
    return small.resize((SW, SH), Image.Resampling.BICUBIC)


def _lockscreen(s: Story, size: int, rnd: random.Random) -> tuple[Image.Image, int]:
    img = _wallpaper(rnd)
    img = Image.blend(img, Image.new("RGB", img.size, "#0B0E16"), 0.22)
    d = ImageDraw.Draw(img)
    _status_bar(d, "", "#FFFFFF")
    d.text((SW / 2, 300), rnd.choice(["금요일", "목요일", "토요일", "수요일"]), font=_font("bold", 54), fill="#FFFFFF", anchor="mm")
    d.text((SW / 2, 480), s.clock or "9:41", font=_font("bold", 280), fill="#FFFFFF", anchor="mm")
    y = 780
    for ln in s.lines:
        y = _notice(img, y, ln.sender, ln.text, ln.time, dark=True, size=size) + 26
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([SW / 2 - 200, SH - 46, SW / 2 + 200, SH - 34], 6, fill="#FFFFFF")
    return img, y


def _search(s: Story, size: int) -> tuple[Image.Image, int]:
    img = Image.new("RGB", (SW, SH), "#FBFBFC")
    d = ImageDraw.Draw(img)
    _status_bar(d, _screen_clock(s), "#17181A")
    y = 150
    for ln in s.lines[:2]:
        y = _notice(img, y, ln.sender, ln.text, ln.time, dark=False, size=size) + 26
    d = ImageDraw.Draw(img)
    y += 22
    d.rounded_rectangle([48, y, SW - 48, y + 124], 62, outline="#2B2D33", width=5)
    d.text((112, y + 62), "검색어를 입력하세요", font=_font("regular", 46), fill="#A6A8AE", anchor="lm")
    d.ellipse([SW - 158, y + 36, SW - 116, y + 78], outline="#2B2D33", width=7)
    d.line([(SW - 121, y + 73), (SW - 102, y + 92)], fill="#2B2D33", width=8)
    y += 190
    d.text((64, y), "최근 검색어", font=_font("bold", 48), fill="#17181A")
    d.text((SW - 64 - _w(_font("regular", 40), "전체 삭제"), y + 5), "전체 삭제", font=_font("regular", 40), fill="#85878D")
    y += 104
    for q in s.searches:
        d.ellipse([64, y + 12, 128, y + 76], fill="#EFF0F3")
        d.ellipse([80, y + 28, 112, y + 60], outline="#8B8E95", width=4)
        d.line([(96, y + 35), (96, y + 45), (104, y + 49)], fill="#8B8E95", width=4)
        d.text((160, y + 44), q, font=_font("regular", size + 4), fill="#22242A", anchor="lm")
        cx, cy = SW - 86, y + 44
        d.line([(cx - 15, cy - 15), (cx + 15, cy + 15)], fill="#8B8E95", width=5)
        d.line([(cx - 15, cy + 15), (cx + 15, cy - 15)], fill="#8B8E95", width=5)
        y += 118
    return img, y


def draw_screen(s: Story, rnd: random.Random) -> tuple[Image.Image, int]:
    """화면을 그린다. 넘치면 글자를 줄여 다시 그린다. (화면, 내용이 끝난 y)"""
    if s.kind not in storymod.KINDS:
        raise TextOverflow(f"모르는 화면 종류 {s.kind}")
    state = rnd.getstate()
    # 사진에 휴대폰 아래쪽은 잘려 나간다 → 되도록 내용이 VISIBLE 안에 끝나는 가장 큰 글자를 쓰고, 안 되면 화면 끝까지 쓴다
    for limit, sizes in ((VISIBLE, (68, 64, 60, 56, 52)), (SH - 120, (52, 48, 44))):
        for size in sizes:
            rnd.setstate(state)  # 글자 크기만 바꿔 다시 그릴 때 배경이 달라지지 않게
            if s.kind in storymod.BUBBLES:
                img, end = _bubbles(s, size)
            elif s.kind == "lockscreen":
                img, end = _lockscreen(s, size, rnd)
            else:
                img, end = _search(s, size)
            if end <= limit:
                return img, end
    raise TextOverflow(f"대화가 화면을 넘침 ({s.kind}, {len(s.lines)}줄)")


# ---------------------------------------------------------------- 사진처럼 앉히기
def _surface(w: int, h: int, kind: str, rnd: random.Random) -> Image.Image:
    base = {"wood": (150, 124, 97), "stone": (120, 121, 118), "fabric": (84, 90, 104)}[kind]
    img = Image.new("RGB", (w, h), base)

    def noise(size: tuple[int, int], amount: float, blur: float = 0) -> None:
        nonlocal img
        n = Image.effect_noise((max(2, size[0]), max(2, size[1])), 60).resize((w, h), Image.Resampling.BICUBIC)
        n = (n.filter(ImageFilter.GaussianBlur(blur)) if blur else n).convert("RGB")
        img = Image.blend(img, ImageChops.overlay(img, n), amount)

    if kind == "wood":
        noise((w // 260, h // 7), 0.42, 2)   # 넓은 나뭇결
        noise((w // 90, h // 3), 0.20, 1)    # 가는 결
        d = ImageDraw.Draw(img)
        y = rnd.randint(60, 240)
        while y < h:  # 판자 이음매
            tilt = rnd.randint(-5, 5)
            d.line([(0, y), (w, y + tilt)], fill=_mix(base, (0, 0, 0), 0.6), width=4)
            d.line([(0, y + 4), (w, y + 4 + tilt)], fill=_mix(base, (255, 255, 255), 0.18), width=2)
            y += rnd.randint(360, 460)
    elif kind == "stone":
        noise((w // 150, h // 150), 0.45, 12)
        noise((w // 3, h // 3), 0.16, 1)
    else:
        noise((w // 200, h // 200), 0.40, 16)
        noise((w // 90, h // 3), 0.14, 0)
        noise((w // 3, h // 90), 0.14, 0)
    return img


def _persp_coeffs(dst: list[tuple[float, float]], src: list[tuple[float, float]]) -> list[float]:
    """PIL PERSPECTIVE 계수 (결과 좌표 → 원본 좌표). 8원 1차 연립방정식을 가우스 소거로 푼다."""
    m = []
    for (x, y), (u, v) in zip(dst, src):
        m.append([x, y, 1, 0, 0, 0, -u * x, -u * y, u])
        m.append([0, 0, 0, x, y, 1, -v * x, -v * y, v])
    for i in range(8):
        p = max(range(i, 8), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        m[i] = [v / m[i][i] for v in m[i]]
        for r in range(8):
            if r != i and m[r][i]:
                m[r] = [a - m[r][i] * b for a, b in zip(m[r], m[i])]
    return [row[8] for row in m]


def _phone(screen: Image.Image) -> Image.Image:
    """화면에 테두리를 두른다 (RGBA)."""
    b = 34
    w, h = screen.width + b * 2, screen.height + b * 2
    body = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(body)
    d.rounded_rectangle([0, 0, w - 1, h - 1], 150, fill="#4A4C50")
    d.rounded_rectangle([6, 6, w - 7, h - 7], 145, fill="#0A0A0B")
    mask = Image.new("L", screen.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, screen.width - 1, screen.height - 1], 118, fill=255)
    body.paste(screen, (b, b), mask)
    d.rounded_rectangle([w / 2 - 150, b + 26, w / 2 + 150, b + 104], 39, fill="#000000")
    return body


def photo(screen: Image.Image, end: int, size: tuple[int, int], rnd: random.Random, tilt: tuple[float, float], surface: str) -> Image.Image:
    """휴대폰을 비스듬히 놓고 찍은 듯한 사진. 내용이 끝난 높이(end)를 기준으로 확대해 글자가 크게 보이게 한다."""
    w, h = size
    img = _surface(w, h, surface, rnd)
    phone = _phone(screen)
    scale = min(w * 0.90 / phone.width, h * 1.02 / (end + 180))
    pw, ph = phone.width * scale, phone.height * scale
    ang = math.radians(rnd.uniform(*tilt) * rnd.choice([-1, 1]))
    top = h * 0.045
    if end + 180 < phone.height and ph > h:  # 아래쪽은 사진 밖으로 잘린다
        cy = top + ph / 2
    else:
        cy = max(h / 2, top + ph / 2) if ph > h else h / 2
    cx, shrink = w / 2, 0.965
    corners = []
    for x, y in ((-pw / 2, -ph / 2), (pw / 2, -ph / 2), (pw / 2, ph / 2), (-pw / 2, ph / 2)):
        x *= shrink if y < 0 else 1  # 먼 쪽(위)이 살짝 좁아 보이게
        corners.append((cx + x * math.cos(ang) - y * math.sin(ang), cy + x * math.sin(ang) + y * math.cos(ang)))
    # 회전축이 휴대폰 가운데라 위쪽이 옆으로 밀린다 → 보이는 부분이 가운데 오도록 당긴다
    shift = w / 2 - sum((a[0] + b[0]) / 2 for a, b in ((corners[0], corners[1]), ((cx, 0), (cx, 0)))) / 2
    corners = [(x + shift, y) for x, y in corners]
    # 크게 줄일 때 글자가 깨지지 않도록 먼저 가까운 크기로 줄인 뒤 원근 변환한다
    pre = min(1.0, scale * 1.5)
    phone = phone.resize((int(phone.width * pre), int(phone.height * pre)), Image.Resampling.LANCZOS)
    src = [(0, 0), (phone.width, 0), (phone.width, phone.height), (0, phone.height)]
    warped = phone.transform((w, h), Image.Transform.PERSPECTIVE, _persp_coeffs(corners, src), Image.Resampling.BICUBIC)
    alpha = warped.getchannel("A")
    shadow = ImageChops.offset(alpha, 16, 26).filter(ImageFilter.GaussianBlur(26)).point(lambda v: int(v * 0.6))
    img.paste((12, 11, 10), (0, 0, w, h), shadow)
    img.paste(warped, (0, 0), alpha)
    # 화면에 비친 옅은 빛 + 가장자리 어둡게 + 아주 약한 입자
    glare = Image.new("L", (w, h), 0)
    gx = rnd.randint(int(w * 0.55), int(w * 0.9))
    ImageDraw.Draw(glare).polygon([(gx, 0), (gx + 150, 0), (gx - 260, h), (gx - 470, h)], fill=20)
    img.paste((255, 255, 255), (0, 0, w, h), glare.filter(ImageFilter.GaussianBlur(40)))
    vig = Image.radial_gradient("L").resize((w, h)).point(lambda v: max(0, v - 120) // 2)
    img.paste((0, 0, 0), (0, 0, w, h), vig)
    grain = Image.effect_noise((w, h), 10).convert("RGB")
    return Image.blend(img, ImageChops.overlay(img, grain), 0.35)


def _stamp(img: Image.Image, text: str) -> Image.Image:
    """왼쪽 아래 작은 표시. 어떤 배경에서도 읽히게 어두운 바탕을 깐다."""
    d = ImageDraw.Draw(img, "RGBA")
    f = _font("regular", 28)
    w = _w(f, text)
    x, y = 32, img.height - 82
    d.rounded_rectangle([x, y, x + w + 40, y + 50], 25, fill=(0, 0, 0, 165))
    d.text((x + 20, y + 25), text, font=f, fill=(255, 255, 255, 235), anchor="lm")
    return img


def render_story(settings: Settings, s: Story, out: Path, key: str) -> Asset:
    """사연 한 건 → 1080×1350 JPEG 1장. key가 같으면 배치·배경·기울기가 같다 (다음 실행이 다시 그려도 같은 사진으로 보인다)."""
    text = storymod.label(settings)
    if not text:
        raise TextOverflow("story.label 없음 → 지어낸 대화를 표시 없이 그리지 않는다")
    rnd = random.Random(int(hashlib.sha256(key.encode()).hexdigest()[:12], 16))
    size = settings.get("design.image_size", [1080, 1350])
    lo, hi = settings.get("story.tilt_degrees", [2.5, 6.0])
    screen, end = draw_screen(s, rnd)
    surface = rnd.choice(SURFACES)
    img = _stamp(photo(screen, end, (int(size[0]), int(size[1])), rnd, (float(lo), float(hi)), surface), text)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=int(settings.get("design.jpeg_quality", 92)), optimize=True, progressive=True)
    return Asset(kind="image", path=str(out), width=img.width, height=img.height, bytes=out.stat().st_size, order=0,
                 meta={"role": "story", "screen": s.kind, "surface": surface, "label": text})
