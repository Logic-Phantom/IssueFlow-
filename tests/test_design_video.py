"""디자인 렌더링·텍스트 넘침·배경 중복·영상 규격."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from app.content.composer import build_slides, offline_draft
from app.design.layouts import LAYOUTS, Block, TextOverflow, fit
from app.design.renderer import RenderError, choose_design, render_package, render_slides
from app.schemas import ContentPackage, Fact, PostFormat, Slide, TopicCandidate
from app.video.builder import VideoError, build_video, check_spec, probe


def _draft(settings, seed_id="dual_income_chores", facts=None):
    s = next(x for x in settings.seeds if x["id"] == seed_id)
    c = TopicCandidate(seed_id=s["id"], category=s["category"], topic=s["topic"], title=s["title"])
    return offline_draft(settings, c, facts or [])


FACT = Fact(source="한국은행 경제통계시스템(ECOS) 소비자물가지수", source_url="https://ecos.bok.or.kr/", data_period="2026년 10월",
            retrieved_at="2026-11-30T09:00:00+09:00", claim="소비자물가는 2026년 10월 기준 1년 전보다 2.1% 올랐다.", value="2.1", unit="%")


def test_at_least_8_layouts(settings):
    names = set(settings.designs["layouts"])
    assert {"cinematic_poster", "editorial_magazine", "bold_typography", "split_comparison", "newspaper",
            "statistic_focus", "documentary", "minimal_infographic"} <= names
    assert names <= set(LAYOUTS)


@pytest.mark.parametrize("layout", list(LAYOUTS))
def test_every_layout_renders_carousel_spec(settings, tmp_path, layout):
    slides = build_slides(_draft(settings, facts=[FACT]), "B", PostFormat.CAROUSEL)
    pal = settings.designs["layouts"][layout]["palettes"][0]
    assets = render_slides(settings, slides, layout, pal, tmp_path, category="남녀 관계와 역할", issue_no=1, date="2026.11.30")
    assert len(assets) == len(slides) == 7
    for a in assets:
        im = Image.open(a.path)
        assert im.size == (1080, 1350) and im.mode == "RGB" and im.format == "JPEG"
        assert a.bytes <= 8_000_000 and im.width <= 1440
        assert Path(a.meta["png"]).exists()  # PNG·JPG 둘 다
    # 같은 배경(이미지)을 반복하지 않는다
    hashes = {Image.open(a.path).tobytes() for a in assets}
    assert len(hashes) == len(assets)


@pytest.mark.parametrize("part", range(4))
def test_all_seeds_render_without_overflow(settings, tmp_path, part):
    """모든 시드 × 카드 구성이 기본 레이아웃 몇 가지에서 넘침 없이 그려진다."""
    for i, seed in list(enumerate(settings.seeds))[part::4]:
        layout = list(LAYOUTS)[i % len(LAYOUTS)]
        slides = build_slides(_draft(settings, seed["id"]), "A", PostFormat.CAROUSEL)
        render_slides(settings, slides, layout, settings.designs["layouts"][layout]["palettes"][0], tmp_path / seed["id"],
                      category="x", issue_no=i, date="2026.11.30")
        single = build_slides(_draft(settings, seed["id"]), "A", PostFormat.IMAGE)
        render_slides(settings, single, layout, settings.designs["layouts"][layout]["palettes"][-1], tmp_path / (seed["id"] + "_1"),
                      category="x", issue_no=i, date="2026.11.30")


def test_text_overflow_is_render_failure(settings, tmp_path, db):
    """완료 기준 5: 넘치는 텍스트는 실패로 처리 (잘린 카드를 만들지 않음)."""
    with pytest.raises(TextOverflow):
        fit(Block("아주 긴 문장 " * 200, "bold", 64, 40), 800, 300)
    slides = [Slide(role="cover", title="넘치는 제목 " * 60, body="본문"), Slide(role="question", title="?", body="질문?")]
    pkg = ContentPackage(run_date="2026-11-30", category="economy", topic="t", structure="A", format=PostFormat.CAROUSEL,
                         draft=_draft(settings), text="t", slides=slides)
    with pytest.raises(RenderError):
        render_package(settings, db, pkg, tmp_path, 1)
    assert any("넘침" in n for n in pkg.notes)


def test_design_avoids_recent_layouts(settings, db):
    used = []
    for i in range(3):
        layout, pal = choose_design(settings, db, f"2026-11-{10 + i}")
        used.append(layout)
        db.insert("content_posts", {"run_date": f"2026-11-{10 + i}", "category": "economy", "topic": "t", "title": f"t{i}", "structure": "A",
                                    "format": "CAROUSEL", "writer": "offline", "layout": layout, "palette": pal, "text": "x",
                                    "draft_json": "{}", "status": "PUBLISHED", "created_at": "x", "updated_at": "x"})
    assert len(set(used)) == 3
    nxt, _ = choose_design(settings, db, "2026-11-20")
    assert nxt not in used


def test_font_fallback_has_hangul(settings):
    from app.design.fonts import font_path

    for k in ("bold", "regular", "serif", "light"):
        assert Path(font_path(k)).exists()


def test_video_codec_and_spec(settings, tmp_path):
    """완료 기준 7: 1080x1920 · H.264 yuv420p · 30fps · AAC · moov 앞 · 300초 이하."""
    slides = build_slides(_draft(settings, "food_cost_lunch"), "D", PostFormat.VIDEO)
    frames = render_slides(settings, slides, "documentary", "ink", tmp_path / "f", category="서민경제", issue_no=1,
                           date="2026.11.30", vertical=True, prefix="frame")
    assert all(Image.open(f.path).size == (1080, 1920) for f in frames)
    mp4 = build_video(settings, [Path(f.meta["png"]) for f in frames], tmp_path / "v.mp4")
    info = probe(mp4)
    assert check_spec(settings, info) == [], info
    assert info.vcodec == "h264" and info.acodec == "aac" and info.fps == 30 and info.faststart
    expected = len(frames) * 4.0 - (len(frames) - 1) * 0.6
    assert abs(info.duration - expected) < 0.3


def test_video_spec_violation_detected(settings):
    from app.video.builder import VideoInfo

    bad = VideoInfo(1280, 720, 24.0, "vp9", "yuv444p", "", 0, "", 400.0, 2_000_000_000, False)
    errs = check_spec(settings, bad)
    assert len(errs) >= 6


def test_video_needs_two_frames(settings, tmp_path):
    with pytest.raises(VideoError):
        build_video(settings, [tmp_path / "a.png"], tmp_path / "x.mp4")
