"""카드뉴스 → 세로 영상 (1080x1920, H.264 yuv420p, 30fps, AAC, moov 앞쪽, closed GOP).

Threads 영상 규격(공식): MOV/MP4, moov atom 앞, edit list 없음, H.264/HEVC 4:2:0, 23~60fps, 너비 ≤1920,
AAC ≤48kHz 1~2채널, 최대 300초, 최대 1GB. 오디오는 무음 AAC 트랙 (외부 음원을 쓰지 않는다).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import imageio_ffmpeg

from app.config import Settings


class VideoError(RuntimeError):
    pass


def ffmpeg_exe() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def build_video(settings: Settings, frames: list[Path], out: Path) -> Path:
    if len(frames) < 2:
        raise VideoError("영상에는 카드가 2장 이상 필요합니다")
    v = settings.get("video", {})
    fps = int(v.get("fps", 30))
    dur = float(v.get("seconds_per_slide", 4.0))
    tr = float(v.get("transition_seconds", 0.6))
    total = len(frames) * dur - (len(frames) - 1) * tr
    if total > float(v.get("max_seconds", 300)):
        raise VideoError(f"영상 길이 초과 {total:.1f}s")
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error"]
    for f in frames:
        cmd += ["-loop", "1", "-t", f"{dur}", "-framerate", str(fps), "-i", str(f)]
    cmd += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    parts = []
    prev = "[0:v]"
    for k in range(1, len(frames)):
        label = f"[x{k}]"
        parts.append(f"{prev}[{k}:v]xfade=transition=fade:duration={tr}:offset={k * (dur - tr):.3f}{label}")
        prev = label
    parts.append(f"{prev}format=yuv420p,setsar=1[vout]")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd += [
        "-filter_complex", ";".join(parts), "-map", "[vout]", "-map", f"{len(frames)}:a",
        "-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "20", "-r", str(fps),
        "-g", str(fps * 2), "-flags", "+cgop", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", "-use_editlist", "0", "-shortest", str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not out.exists():
        raise VideoError(f"ffmpeg 실패: {proc.stderr[-600:]}")
    return out


@dataclass
class VideoInfo:
    width: int
    height: int
    fps: float
    vcodec: str
    pix_fmt: str
    acodec: str
    sample_rate: int
    channels: str
    duration: float
    bytes: int
    faststart: bool


def probe(path: Path) -> VideoInfo:
    proc = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    err = proc.stderr
    vm = re.search(r"Video: (\w+)[^,]*, (\w+)[^,]*?(?:\([^)]*\))?, (\d+)x(\d+)", err)
    fm = re.search(r"(\d+(?:\.\d+)?) fps", err)
    am = re.search(r"Audio: (\w+)[^,]*, (\d+) Hz, (\w+)", err)
    dm = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if not (vm and fm and dm):
        raise VideoError(f"영상 정보를 읽을 수 없음: {err[-300:]}")
    data = path.read_bytes()[:4096]
    moov, mdat = data.find(b"moov"), data.find(b"mdat")
    return VideoInfo(
        width=int(vm.group(3)), height=int(vm.group(4)), fps=float(fm.group(1)), vcodec=vm.group(1), pix_fmt=vm.group(2),
        acodec=am.group(1) if am else "", sample_rate=int(am.group(2)) if am else 0, channels=am.group(3) if am else "",
        duration=int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3)), bytes=path.stat().st_size,
        faststart=moov != -1 and (mdat == -1 or moov < mdat),
    )


def check_spec(settings: Settings, info: VideoInfo) -> list[str]:
    """Threads 규격 위반 목록 (빈 목록이면 통과)."""
    v = settings.get("video", {})
    size = settings.get("design.video_size", [1080, 1920])
    errs = []
    if (info.width, info.height) != (int(size[0]), int(size[1])):
        errs.append(f"해상도 {info.width}x{info.height}")
    if info.width > 1920:
        errs.append("너비 1920 초과")
    if not (23 <= info.fps <= 60) or abs(info.fps - float(v.get("fps", 30))) > 0.01:
        errs.append(f"fps {info.fps}")
    if info.vcodec not in ("h264", "hevc"):
        errs.append(f"비디오 코덱 {info.vcodec}")
    if info.pix_fmt != "yuv420p":
        errs.append(f"픽셀 형식 {info.pix_fmt}")
    if info.acodec != "aac":
        errs.append(f"오디오 코덱 {info.acodec or '없음'}")
    if info.sample_rate > 48000:
        errs.append(f"샘플레이트 {info.sample_rate}")
    if info.channels not in ("mono", "stereo"):
        errs.append(f"채널 {info.channels}")
    if not (0 < info.duration <= float(v.get("max_seconds", 300))):
        errs.append(f"길이 {info.duration}")
    if info.bytes > int(v.get("max_bytes", 1_000_000_000)):
        errs.append(f"크기 {info.bytes}")
    if not info.faststart:
        errs.append("moov atom이 앞에 없음")
    return errs
