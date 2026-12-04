"""공용 데이터 모델 (Pydantic)."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class PostFormat(str, Enum):
    TEXT = "TEXT"
    IMAGE = "IMAGE"
    CAROUSEL = "CAROUSEL"
    VIDEO = "VIDEO"


class PublishStatus(str, Enum):
    PENDING = "PENDING"
    CREATING_CONTAINER = "CREATING_CONTAINER"
    PROCESSING = "PROCESSING"
    READY = "READY"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class Contrast(BaseModel):
    left_label: str = ""
    left: str = ""
    right_label: str = ""
    right: str = ""

    def filled(self) -> bool:
        return all([self.left_label, self.left, self.right_label, self.right])


class TopicCandidate(BaseModel):
    seed_id: str | None = None
    category: str
    topic: str
    title: str
    angle: str = ""
    keywords: list[str] = Field(default_factory=list)
    source: str = "bank"  # bank | gemini
    interest: float = 0.5
    discussion: float = 0.5
    freshness: float = 0.5
    relevance: float = 0.5
    evidence: float = 0.0
    originality: float = 0.5
    duplicate_penalty: float = 0.0
    policy_risk_penalty: float = 0.0
    score: float = 0.0
    notes: list[str] = Field(default_factory=list)


class Fact(BaseModel):
    """검증된 사실 한 건. verification이 verified일 때만 본문 수치로 쓸 수 있다."""

    source: str
    source_url: str
    published_at: str = ""
    data_period: str
    retrieved_at: str
    claim: str
    value: str = ""
    unit: str = ""
    verification: str = "verified"  # verified | unverified | failed
    series_id: str = ""


class Draft(BaseModel):
    """콘텐츠 본문 구성요소. 형식(TEXT/IMAGE/CAROUSEL/VIDEO)과 무관한 원재료."""

    title: str
    hook: str
    problem: str
    claim: str
    perspectives: list[str] = Field(default_factory=list)
    core: str
    conclusion: str
    question: str
    keywords: list[str] = Field(default_factory=list)
    contrast: Contrast | None = None
    scene: list[str] = Field(default_factory=list)
    reversal: str = ""
    facts: list[Fact] = Field(default_factory=list)
    poll: list[str] = Field(default_factory=list)  # Threads 투표 선택지 (TEXT 게시물에만 붙는다)


class Slide(BaseModel):
    role: str  # cover | problem | fact | perspectives | core | conclusion | question | image
    title: str = ""
    body: str = ""
    emphasis: str = ""
    left_label: str = ""
    left: str = ""
    right_label: str = ""
    right: str = ""
    source_note: str = ""


class ContentPackage(BaseModel):
    content_id: int | None = None
    run_date: str
    category: str
    topic: str
    structure: str  # A~G
    format: PostFormat
    draft: Draft
    text: str  # Threads 게시 본문
    slides: list[Slide] = Field(default_factory=list)
    layout: str = ""
    palette: str = ""
    topic_tag: str = ""
    made_with_ai: bool = True
    writer: str = "offline"  # offline | gemini
    notes: list[str] = Field(default_factory=list)


class CheckResult(BaseModel):
    name: str
    passed: bool
    severity: str = "block"  # block | warn
    detail: str = ""


class Report(BaseModel):
    kind: str  # quality | policy
    passed: bool
    score: float = 1.0
    checks: list[CheckResult] = Field(default_factory=list)

    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed and c.severity == "block"]

    def warnings(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed and c.severity == "warn"]

    def summary(self) -> str:
        fails = self.failures()
        if not fails:
            return f"{self.kind} PASS (경고 {len(self.warnings())})"
        return f"{self.kind} FAIL: " + "; ".join(f"{c.name}: {c.detail}" for c in fails)


class Asset(BaseModel):
    kind: str  # image | video | cover
    path: str
    width: int = 0
    height: int = 0
    bytes: int = 0
    order: int = 0
    public_url: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)
