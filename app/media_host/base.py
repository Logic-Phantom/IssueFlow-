"""미디어 공개 호스팅. Threads는 image_url·video_url을 Meta 서버가 직접 내려받는다 → 공개 URL 필요.

- 기존 파일을 덮어쓰지 않는다 (같은 경로가 있으면 이름에 번호를 붙인다).
- 무료 저장량을 넘으면 업로드하지 않고 HostQuotaExceeded.
- 게시 후 retention_days 동안 유지하고 cleanup으로 지운다.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import httpx


class HostError(RuntimeError):
    pass


class HostQuotaExceeded(HostError):
    pass


@dataclass
class Uploaded:
    file_id: str
    public_url: str
    bytes: int


class MediaHost:
    name = "base"
    is_public = True

    def available(self) -> tuple[bool, str]:
        return False, "미구현"

    def upload(self, file_path: Path, key_hint: str) -> Uploaded:
        raise NotImplementedError

    def upload_many(self, files: list[tuple[Path, str]]) -> list[Uploaded]:
        return [self.upload(p, k) for p, k in files]

    def get_public_url(self, file_id: str) -> str:
        raise NotImplementedError

    def cleanup(self, file_id: str) -> None:
        raise NotImplementedError

    def used_bytes(self) -> int:
        return 0

    def wait_public(self, urls: list[str], timeout: float = 600, http: httpx.Client | None = None,
                    interval: float = 10) -> None:
        """Meta가 가져가기 전에 URL이 실제로 열리는지 확인한다 (GitHub Pages는 배포에 1~수 분)."""
        client = http or httpx.Client(timeout=20, follow_redirects=True)
        deadline = time.monotonic() + timeout
        pending = list(urls)
        while pending:
            still = []
            for u in pending:
                try:
                    r = client.head(u)
                    if r.status_code != 200:
                        still.append(u)
                except httpx.HTTPError:
                    still.append(u)
            pending = still
            if not pending:
                return
            if time.monotonic() >= deadline:
                raise HostError(f"공개 URL이 열리지 않음 ({len(pending)}개): {pending[0]}")
            time.sleep(interval)


def get_host(settings) -> MediaHost:
    provider = settings.media_provider
    if provider == "github_pages":
        from app.media_host.github_pages import GitHubPagesHost

        return GitHubPagesHost(settings)
    if provider == "cloudflare_r2":
        from app.media_host.cloudflare_r2 import R2Host

        return R2Host(settings)
    from app.media_host.local import LocalHost

    return LocalHost(settings)
