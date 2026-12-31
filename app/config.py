"""설정 로더: config/*.yaml + 환경변수(.env). 수치는 YAML이 기준이다.

환경변수 덮어쓰기
- THREADS_PUBLISH_ENABLED=true  → threads.publishing_enabled (기본 false). 이 값과 --live 가 모두 있어야 실제 게시
- ISSUEFLOW_MEDIA_HOST         → media_host.provider
- ISSUEFLOW_DATA_DIR            → paths.data_dir (테스트 격리용)
- ISSUEFLOW_OUTPUT_DIR          → paths.output_dir
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"

try:  # .env는 로컬 개발용. 이미 설정된 환경변수는 덮어쓰지 않는다.
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
except Exception:  # pragma: no cover
    pass


def _truthy(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def load_yaml(name: str) -> dict[str, Any]:
    path = CONFIG_DIR / name
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def env(name: str) -> str:
    """비밀값 읽기. 따옴표·공백 제거. 없으면 빈 문자열."""
    return (os.environ.get(name) or "").strip().strip('"').strip("'")


@dataclass
class Settings:
    raw: dict[str, Any]
    categories: dict[str, Any]
    policy: dict[str, Any]
    designs: dict[str, Any]
    prompts: dict[str, Any]
    seeds: list[dict[str, Any]]
    data_dir: Path = field(default=Path("data"))
    output_dir: Path = field(default=Path("output"))
    reports_dir: Path = field(default=Path("reports"))
    story_categories: dict[str, Any] = field(default_factory=dict)
    story_seeds: list[dict[str, Any]] = field(default_factory=list)

    # --- 편의 접근자 ---
    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def db_path(self) -> Path:
        return self.data_dir / self.get("paths.db_file", "issueflow.db")

    @property
    def publishing_enabled(self) -> bool:
        return _truthy(os.environ.get("THREADS_PUBLISH_ENABLED"), bool(self.get("threads.publishing_enabled", False)))

    # --- 콘텐츠 방식 (content.style) ---
    @property
    def story_mode(self) -> bool:
        return str(self.get("content.style", "essay")) == "story"

    @property
    def active_categories(self) -> dict[str, Any]:
        return self.story_categories if self.story_mode else self.categories

    @property
    def active_seeds(self) -> list[dict[str, Any]]:
        return self.story_seeds if self.story_mode else self.seeds

    def seed(self, seed_id: str | None) -> dict[str, Any] | None:
        """방식을 바꾼 뒤에도 예전 콘텐츠의 시드를 찾을 수 있게 두 은행을 모두 본다."""
        return next((s for s in [*self.seeds, *self.story_seeds] if s["id"] == seed_id), None) if seed_id else None

    @property
    def media_provider(self) -> str:
        return env("ISSUEFLOW_MEDIA_HOST") or str(self.get("media_host.provider", "local"))

    @property
    def gemini_key(self) -> str:
        return env("GEMINI_API_KEY")

    @property
    def gemini_available(self) -> bool:
        return bool(self.get("gemini.enabled", True)) and bool(self.gemini_key)

    def category(self, key: str) -> dict[str, Any]:
        return self.categories.get(key) or self.story_categories.get(key, {})


def load_settings() -> Settings:
    raw = load_yaml("settings.yaml")
    data_dir = Path(env("ISSUEFLOW_DATA_DIR") or (ROOT / raw.get("paths", {}).get("data_dir", "data")))
    output_dir = Path(env("ISSUEFLOW_OUTPUT_DIR") or (ROOT / raw.get("paths", {}).get("output_dir", "output")))
    reports_dir = Path(env("ISSUEFLOW_REPORTS_DIR") or (ROOT / raw.get("paths", {}).get("reports_dir", "reports")))
    story = load_yaml("story_bank.yaml")
    s = Settings(
        raw=raw,
        categories=load_yaml("categories.yaml").get("categories", {}),
        policy=load_yaml("policy.yaml"),
        designs=load_yaml("designs.yaml"),
        prompts=load_yaml("prompts.yaml"),
        seeds=load_yaml("topic_bank.yaml").get("seeds", []),
        data_dir=data_dir,
        output_dir=output_dir,
        reports_dir=reports_dir,
        story_categories=story.get("categories", {}),
        story_seeds=story.get("seeds", []),
    )
    _guard_cost(s)
    return s


def _guard_cost(s: Settings) -> None:
    """무료 우선 원칙: 유료 허용 플래그가 켜져 있으면 시작하지 않는다."""
    cost = s.get("cost", {}) or {}
    paid = [k for k, v in cost.items() if k.startswith("allow_") and v]
    if paid:
        raise RuntimeError(f"유료 사용 플래그가 켜져 있습니다: {paid}. IssueFlow는 무료 한도 안에서만 동작합니다.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
