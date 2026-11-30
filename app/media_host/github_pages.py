"""GitHub Pages 공개 미디어 호스팅 (무료, 저장소가 공개일 때).

- gh-pages 브랜치를 .pages 워크트리로 체크아웃해 두고(워크플로가 준비), media/<날짜>/ 아래에 복사 → 커밋·푸시.
- 푸시 후 Pages 배포가 끝나 URL이 200을 줄 때까지 기다린다 (wait_public).
- 사이트 권장 한도 1GB → max_total_bytes(900MB)를 넘으면 업로드 중단.
- 이 저장소(Logic-Phantom/IssueFlow-)는 공개다. 게시될 이미지만 올린다 (어차피 Threads에 공개되는 파일).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import httpx

from app.config import ROOT
from app.media_host.base import HostError, HostQuotaExceeded, MediaHost, Uploaded


class GitHubPagesHost(MediaHost):
    name = "github_pages"

    def __init__(self, settings):
        conf = settings.get("media_host.github_pages", {}) or {}
        wt = Path(conf.get("worktree", ".pages"))
        self.dir = wt if wt.is_absolute() else ROOT / wt
        self.branch = conf.get("branch", "gh-pages")
        self.base_url = str(conf.get("base_url", "")).rstrip("/")
        self.max_bytes = int(conf.get("max_total_bytes", 900_000_000))
        self.wait_seconds = float(conf.get("wait_public_seconds", 600))
        self._checked: tuple[bool, str] | None = None

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=self.dir, capture_output=True, text=True, encoding="utf-8", errors="replace")

    MARKER = "pages-check.txt"

    def available(self) -> tuple[bool, str]:
        if not self.base_url:
            return False, "media_host.github_pages.base_url 없음"
        if not (self.dir / ".git").exists():
            return False, f"{self.dir.name} 워크트리 없음 (워크플로가 gh-pages를 체크아웃해야 함)"
        if self._checked is None:
            self._checked = self._pages_live()
        return self._checked

    def _pages_live(self) -> tuple[bool, str]:
        """Pages가 켜져 있고 배포되는지 표식 파일로 확인. 없으면 표식을 올려 두고(다음 실행부터 사용) 이번에는 불가."""
        marker = self.dir / self.MARKER
        if not marker.exists():
            marker.write_text("issueflow media host", encoding="utf-8")
            (self.dir / ".nojekyll").write_text("", encoding="utf-8")
            try:
                self._commit_push("media: pages check marker")
            except HostError as exc:
                return False, f"gh-pages 준비 실패: {exc}"
        try:
            r = httpx.head(f"{self.base_url}/{self.MARKER}", timeout=10, follow_redirects=True)
        except httpx.HTTPError as exc:
            return False, f"GitHub Pages 확인 실패: {exc}"
        if r.status_code != 200:
            return False, f"GitHub Pages가 아직 공개되지 않음 ({r.status_code}) → Settings > Pages 에서 gh-pages 브랜치를 켜세요"
        return True, f"GitHub Pages {self.base_url}"

    def used_bytes(self) -> int:
        media = self.dir / "media"
        return sum(p.stat().st_size for p in media.rglob("*") if p.is_file()) if media.exists() else 0

    def _target(self, key_hint: str) -> Path:
        dst = self.dir / "media" / key_hint
        i = 1
        while dst.exists():  # 덮어쓰지 않는다
            dst = dst.with_name(f"{dst.stem}-{i}{dst.suffix}")
            i += 1
        return dst

    def upload(self, file_path: Path, key_hint: str) -> Uploaded:
        return self.upload_many([(file_path, key_hint)])[0]

    def upload_many(self, files: list[tuple[Path, str]]) -> list[Uploaded]:
        ok, why = self.available()
        if not ok:
            raise HostError(why)
        incoming = sum(Path(p).stat().st_size for p, _ in files)
        if self.used_bytes() + incoming > self.max_bytes:
            raise HostQuotaExceeded(f"GitHub Pages 무료 권장 한도 초과 예상 ({self.used_bytes() + incoming} > {self.max_bytes})")
        out: list[Uploaded] = []
        for src, key in files:
            dst = self._target(key)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            rel = dst.relative_to(self.dir).as_posix()
            out.append(Uploaded(rel, f"{self.base_url}/{rel}", dst.stat().st_size))
        if not (self.dir / ".nojekyll").exists():
            (self.dir / ".nojekyll").write_text("", encoding="utf-8")
        self._commit_push("media: add " + ", ".join(u.file_id for u in out[:3]))
        self.wait_public([u.public_url for u in out], timeout=self.wait_seconds)
        return out

    def _commit_push(self, message: str) -> None:
        self._git("config", "user.name", "issueflow-bot")
        self._git("config", "user.email", "issueflow-bot@users.noreply.github.com")
        self._git("add", "-A")
        if self._git("diff", "--cached", "--quiet").returncode == 0:
            return
        c = self._git("commit", "-q", "-m", message)
        if c.returncode != 0:
            raise HostError(f"gh-pages 커밋 실패: {c.stderr[-300:]}")
        for _ in range(3):
            p = self._git("push", "-q", "origin", f"HEAD:{self.branch}")
            if p.returncode == 0:
                return
            self._git("pull", "--rebase", "-q", "origin", self.branch)
        raise HostError("gh-pages 푸시 실패")

    def get_public_url(self, file_id: str) -> str:
        return f"{self.base_url}/{file_id}"

    def cleanup(self, file_id: str) -> None:
        target = self.dir / file_id
        if target.exists():
            target.unlink()
            self._commit_push(f"media: cleanup {file_id}")
