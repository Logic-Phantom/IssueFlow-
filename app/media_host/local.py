"""로컬 호스트 (dry-run·테스트 전용). 공개 URL이 아니므로 실제 게시에는 쓸 수 없다."""

from __future__ import annotations

import shutil
from pathlib import Path

from app.media_host.base import MediaHost, Uploaded


class LocalHost(MediaHost):
    name = "local"
    is_public = False

    def __init__(self, settings):
        self.root = settings.output_dir / "local_host"

    def available(self) -> tuple[bool, str]:
        return True, "로컬 (공개 아님, dry-run 전용)"

    def upload(self, file_path: Path, key_hint: str) -> Uploaded:
        dst = self.root / key_hint
        i = 1
        while dst.exists():
            dst = dst.with_name(f"{dst.stem}-{i}{dst.suffix}")
            i += 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file_path, dst)
        return Uploaded(str(dst.relative_to(self.root)).replace("\\", "/"), dst.resolve().as_uri(), dst.stat().st_size)

    def get_public_url(self, file_id: str) -> str:
        return (self.root / file_id).resolve().as_uri()

    def cleanup(self, file_id: str) -> None:
        (self.root / file_id).unlink(missing_ok=True)

    def used_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file()) if self.root.exists() else 0
