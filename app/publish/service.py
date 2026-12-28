"""게시 서비스: publish_queue 상태 머신 + 중복 게시 방지.

상태: PENDING → CREATING_CONTAINER → PROCESSING → READY → PUBLISHING → PUBLISHED
      (FAILED / REVIEW_REQUIRED)

중복 방지 원칙
1. PUBLISHED는 절대 다시 게시하지 않는다 (content_id UNIQUE).
2. 하루 게시 한도(max_daily_posts)를 DB로 확인한다. DB가 유실돼도 게시 전 Threads 최근 게시물에서 같은 본문을 찾는다.
3. 게시 요청이 타임아웃되면 같은 요청을 다시 보내지 않는다. 컨테이너 상태를 조회해
   PUBLISHED면 최근 게시물에서 ID를 찾아 기록하고, FINISHED(아직 게시 안 됨)일 때만 같은 컨테이너로 다시 게시한다.
4. 중단된 실행(CREATING_CONTAINER/PROCESSING/PUBLISHING)은 다음 실행이 먼저 조회로 상태를 맞춘다(reconcile).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.config import Settings
from app.content import poll as pollmod
from app.database.db import Database
from app.media_host.base import HostError, HostQuotaExceeded, MediaHost
from app.publish.base import ErrorKind, PublishError
from app.publish.threads import ThreadsClient
from app.schemas import PublishStatus as S
from app.utils.logger import get_logger
from app.utils.text import text_fingerprint
from app.utils.timeutil import iso, now, parse, today_kst

log = get_logger("publish")


@dataclass
class PublishResult:
    status: str
    content_id: int
    media_id: str = ""
    permalink: str = ""
    detail: str = ""
    mode: str = "dry"
    payloads: list[dict[str, Any]] = field(default_factory=list)


class PublishService:
    def __init__(self, settings: Settings, db: Database, client: ThreadsClient | None, host: MediaHost | None,
                 sleep: Callable[[float], None] = time.sleep):
        self.s = settings
        self.db = db
        self.client = client
        self.host = host
        self.sleep = sleep

    # ---------------- 큐 ----------------
    def queue_row(self, content_id: int) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM publish_queue WHERE content_id = ?", (content_id,))
        if row:
            return row
        c = self.content(content_id)
        status = S.REVIEW_REQUIRED.value if c["status"] == S.REVIEW_REQUIRED.value else S.PENDING.value
        self.db.insert("publish_queue", {"content_id": content_id, "run_date": c["run_date"], "status": status,
                                         "text_fingerprint": text_fingerprint(c["text"]), "updated_at": iso()})
        return self.db.one("SELECT * FROM publish_queue WHERE content_id = ?", (content_id,))

    def content(self, content_id: int) -> dict[str, Any]:
        c = self.db.one("SELECT * FROM content_posts WHERE id = ?", (content_id,))
        if not c:
            raise PublishError(f"콘텐츠 {content_id} 없음", ErrorKind.VALIDATION)
        return c

    def _set(self, qid: int, status: S | str, **extra: Any) -> None:
        values = {"status": status.value if isinstance(status, S) else status, "updated_at": iso(), **extra}
        self.db.update("publish_queue", {"id": qid}, values)
        if values["status"] in (S.PUBLISHED.value, S.FAILED.value, S.REVIEW_REQUIRED.value, S.READY.value):
            q = self.db.one("SELECT content_id FROM publish_queue WHERE id = ?", (qid,))
            self.db.update("content_posts", {"id": q["content_id"]}, {"status": values["status"], "updated_at": iso()})

    def _attempt(self, qid: int, step: str, status: str, detail: str = "", kind: str = "", http_status: int | None = None) -> None:
        self.db.insert("publish_attempts", {"queue_id": qid, "step": step, "status": status, "http_status": http_status,
                                            "error_kind": kind, "detail": detail[:1000], "created_at": iso()})

    def published_today(self, day: str | None = None) -> int:
        day = day or today_kst()
        r = self.db.one("SELECT COUNT(*) AS n FROM publish_queue WHERE status = 'PUBLISHED' AND mode = 'live' "
                        "AND substr(published_at, 1, 10) = ?", (day,))
        return int(r["n"]) if r else 0

    # ---------------- 페이로드 ----------------
    def build_payloads(self, c: dict[str, Any], urls: list[str]) -> list[dict[str, Any]]:
        """컨테이너 생성 파라미터 목록. 캐러셀은 [자식..., 부모]."""
        fmt = c["format"]
        common: dict[str, Any] = {"text": c["text"]}
        if c.get("topic_tag"):
            common["topic_tag"] = c["topic_tag"]
        ai = bool(c.get("made_with_ai"))
        if fmt == "TEXT":
            payload = {"media_type": "TEXT", **common, "is_made_with_ai": ai}
            options = self.poll_options(c)
            if pollmod.applies(self.s, fmt, options) and not pollmod.problems(self.s, options):
                payload["poll_attachment"] = pollmod.attachment(options)
            return [payload]
        if fmt == "IMAGE":
            return [{"media_type": "IMAGE", "image_url": urls[0], **common, "is_made_with_ai": ai}]
        if fmt == "VIDEO":
            return [{"media_type": "VIDEO", "video_url": urls[0], **common, "is_made_with_ai": ai}]
        if fmt == "CAROUSEL":
            if not 2 <= len(urls) <= 20:
                raise PublishError(f"캐러셀 항목 수 {len(urls)} (2~20)", ErrorKind.VALIDATION)
            children = [{"media_type": "IMAGE", "image_url": u, "is_carousel_item": True} for u in urls]
            # is_made_with_ai는 부모에만 (자식에 넣으면 API 오류)
            return children + [{"media_type": "CAROUSEL", "children": "__CHILDREN__", **common, "is_made_with_ai": ai}]
        raise PublishError(f"알 수 없는 형식 {fmt}", ErrorKind.VALIDATION)

    @staticmethod
    def poll_options(c: dict[str, Any]) -> list[str]:
        try:
            return [str(o) for o in (json.loads(c.get("draft_json") or "{}").get("poll") or [])]
        except (ValueError, AttributeError):
            return []

    def media_files(self, content_id: int, fmt: str) -> list[dict[str, Any]]:
        kind = "video" if fmt == "VIDEO" else "image"
        return self.db.all("SELECT * FROM content_assets WHERE content_id = ? AND kind = ? ORDER BY ord", (content_id, kind))

    # ---------------- 공개 진입점 ----------------
    def publish(self, content_id: int, live: bool, force_daily: bool = False) -> PublishResult:
        c = self.content(content_id)
        q = self.queue_row(content_id)
        qid = q["id"]
        if q["status"] == S.PUBLISHED.value and q["mode"] == "live":
            return PublishResult("SKIPPED", content_id, q["threads_media_id"], q["permalink"], "이미 게시됨 (재게시 안 함)", "live")
        if c["status"] == S.REVIEW_REQUIRED.value or q["status"] == S.REVIEW_REQUIRED.value:
            return PublishResult(S.REVIEW_REQUIRED.value, content_id, detail="검수 통과 전 (REVIEW_REQUIRED) → 게시 안 함")

        if not live:
            return self._dry_run(c, qid)

        if not self.s.publishing_enabled:
            return PublishResult("BLOCKED", content_id, detail="THREADS_PUBLISH_ENABLED=false → 실제 게시 차단", mode="live")
        if self.client is None:
            raise PublishError("Threads 클라이언트 없음 (토큰·사용자 ID 확인)", ErrorKind.AUTH)
        try:
            return self._publish_checked(c, q, force_daily)
        except PublishError as exc:  # 사전 조회(재조정·중복 확인·한도) 단계 오류
            self._attempt(qid, "precheck", "error", str(exc), exc.kind.value, exc.http_status)
            self._set(qid, S.FAILED, mode="live", error_kind=exc.kind.value, last_error=str(exc)[:500])
            self.db.log("ERROR", "publish_failed", f"content {content_id}: {exc.kind.value} {exc}")
            return PublishResult(S.FAILED.value, content_id, detail=f"{exc.kind.value}: {exc}", mode="live")

    def _publish_checked(self, c: dict[str, Any], q: dict[str, Any], force_daily: bool) -> PublishResult:
        assert self.client is not None
        content_id, qid = c["id"], q["id"]
        # 중단된 이전 실행을 먼저 조회로 맞춘다
        if q["status"] in (S.CREATING_CONTAINER.value, S.PROCESSING.value, S.PUBLISHING.value) or q["error_kind"] == ErrorKind.UNCERTAIN.value:
            rec = self.reconcile(content_id)
            if rec.status in (S.PUBLISHED.value, "UNCERTAIN"):
                return rec
            q = self.queue_row(content_id)

        limit = int(self.s.get("threads.max_daily_posts", 1))
        if not force_daily and self.published_today() >= limit:
            return PublishResult("SKIPPED", content_id, detail=f"오늘 이미 {limit}개 게시 (하루 한도)", mode="live")

        # DB가 유실된 경우에도 같은 본문이 최근 24시간 안에 올라갔는지 확인
        found = self.client.find_recent_by_fingerprint(q["text_fingerprint"], time.time() - 86400)
        if found:
            self._mark_published(qid, found.get("id", ""), found.get("permalink", ""), "최근 게시물에서 같은 본문 발견 → 게시하지 않고 기록만")
            return PublishResult(S.PUBLISHED.value, content_id, found.get("id", ""), found.get("permalink", ""),
                                 "이미 Threads에 있음 (중복 게시 방지)", "live")

        quota = self.client.publishing_limit()
        used, total = int(quota.get("quota_usage") or 0), int((quota.get("config") or {}).get("quota_total") or self.s.get("threads.max_posts_per_24h", 250))
        if used >= total:
            self._set(qid, S.FAILED, error_kind=ErrorKind.RATE_LIMIT.value, last_error=f"24시간 게시 한도 {used}/{total}")
            return PublishResult(S.FAILED.value, content_id, detail=f"게시 한도 소진 {used}/{total}", mode="live")

        retry = self.s.get("schedule.retry", {}) or {}
        max_attempts = int(retry.get("max_attempts", 3))
        delays = [float(x) * 60 for x in retry.get("delay_minutes", [5, 10])]
        last: PublishError | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                return self._publish_live(c, qid)
            except PublishError as exc:
                last = exc
                self._attempt(qid, "publish", "error", str(exc), exc.kind.value, exc.http_status)
                if exc.kind == ErrorKind.UNCERTAIN:
                    rec = self.reconcile(content_id)
                    if rec.status in (S.PUBLISHED.value, "UNCERTAIN"):
                        return rec
                    continue  # 조회 결과 미게시가 확실하면 같은 컨테이너로 다시
                if not exc.retryable or attempt == max_attempts:
                    break
                wait = delays[min(attempt - 1, len(delays) - 1)] if delays else 0
                log.warning("게시 일시 오류 → %.0f초 뒤 재시도 (%d/%d): %s", wait, attempt, max_attempts, exc)
                self.db.execute("UPDATE publish_queue SET attempts = attempts + 1 WHERE id = ?", (qid,))
                self.sleep(wait)
            except (HostError, HostQuotaExceeded, OSError) as exc:  # OSError: 결과 파일 없음 등 → 기록하고 실패 처리
                kind = (ErrorKind.QUOTA if isinstance(exc, HostQuotaExceeded)
                        else ErrorKind.MEDIA if isinstance(exc, OSError) else ErrorKind.TRANSIENT)
                last = PublishError(str(exc), kind)
                self._attempt(qid, "media_host", "error", str(exc), kind.value)
                break
        assert last is not None
        status = S.FAILED
        self._set(qid, status, error_kind=last.kind.value, last_error=str(last)[:500])
        self.db.log("ERROR", "publish_failed", f"content {content_id}: {last.kind.value} {last}")
        return PublishResult(status.value, content_id, detail=f"{last.kind.value}: {last}", mode="live")

    # ---------------- 내부 ----------------
    def _dry_run(self, c: dict[str, Any], qid: int) -> PublishResult:
        files = self.media_files(c["id"], c["format"])
        urls = [f["public_url"] or f"https://example.invalid/dry-run/{Path(f['path']).name}" for f in files]
        payloads = self.build_payloads(c, urls)
        self._attempt(qid, "dry_run", "ok", json.dumps([{k: (v if k != "text" else f"{len(v)}자") for k, v in p.items()} for p in payloads], ensure_ascii=False))
        self._set(qid, S.READY, mode="dry")
        return PublishResult(S.READY.value, c["id"], detail="dry-run: 페이로드만 검증 (게시 안 함)", payloads=payloads)

    def _upload_media(self, c: dict[str, Any]) -> list[str]:
        files = self.media_files(c["id"], c["format"])
        if not files:
            raise PublishError(f"{c['format']} 게시에 필요한 미디어가 없음", ErrorKind.VALIDATION)
        if all(f["public_url"] and f["public_url"].startswith("https://") for f in files):
            return [f["public_url"] for f in files]
        if self.host is None or not self.host.is_public:
            raise PublishError("공개 미디어 호스팅이 없어 이미지·영상을 게시할 수 없음", ErrorKind.VALIDATION)
        ok, why = self.host.available()
        if not ok:
            raise HostError(why)
        uploads = self.host.upload_many([(Path(f["path"]), f"{c['run_date']}/c{c['id']}_{Path(f['path']).name}") for f in files])
        for f, u in zip(files, uploads):
            self.db.update("content_assets", {"id": f["id"]}, {"public_url": u.public_url, "host_file_id": u.file_id, "uploaded_at": iso()})
        return [u.public_url for u in uploads]

    def _publish_live(self, c: dict[str, Any], qid: int) -> PublishResult:
        assert self.client is not None
        q = self.queue_row(c["id"])
        urls = [] if c["format"] == "TEXT" else self._upload_media(c)
        payloads = self.build_payloads(c, urls)
        container = q["container_id"]
        if container:
            st = self.client.container_status(container).get("status")
            if st in ("ERROR", "EXPIRED"):
                container = ""
        if not container:
            self._set(qid, S.CREATING_CONTAINER, mode="live", last_error="", error_kind="")
            self._attempt(qid, "create_container", "start")
            children: list[str] = json.loads(q["children"] or "[]") if c["format"] == "CAROUSEL" else []
            if c["format"] == "CAROUSEL":
                children = self._valid_children(children)
                for p in payloads[len(children):-1]:
                    children.append(self.client.create_container(p))
                    self.db.update("publish_queue", {"id": qid}, {"children": children, "updated_at": iso()})
                self._set(qid, S.PROCESSING)
                for ch in children:  # 모든 자식이 처리된 뒤 부모를 만든다
                    self.client.wait_finished(ch, float(self.s.get("threads.status_poll_interval", 20)),
                                              float(self.s.get("threads.status_poll_max_seconds", 300)))
                parent = dict(payloads[-1], children=",".join(children))
                container = self.client.create_container(parent)
            else:
                container = self._create_text_or_single(c, qid, payloads[0])
            self._set(qid, S.PROCESSING, container_id=container)
            self._attempt(qid, "create_container", "ok", container)
        # 처리 완료 대기 (공식 권장: 약 30초 후 게시, 상태는 1분 간격 최대 5분)
        self.sleep(float(self.s.get("threads.container_wait_seconds", 30)))
        self.client.wait_finished(container, float(self.s.get("threads.status_poll_interval", 20)),
                                  float(self.s.get("threads.status_poll_max_seconds", 300)))
        self._set(qid, S.READY)
        self._set(qid, S.PUBLISHING, publishing_started_at=iso())
        self._attempt(qid, "threads_publish", "start", container)
        media_id = self.client.publish(container)
        info = self._verify(media_id)
        self._mark_published(qid, media_id, info.get("permalink", ""), "게시 API 응답 + 게시물 조회 확인")
        return PublishResult(S.PUBLISHED.value, c["id"], media_id, info.get("permalink", ""), "게시 완료", "live", payloads)

    def _create_text_or_single(self, c: dict[str, Any], qid: int, payload: dict[str, Any]) -> str:
        """단일 컨테이너 생성. 투표 선택지 때문에 거부(400)되면 한 번만 다시 만든다.
        poll.required면 기본 선택지로 바꿔서(그래도 거부되면 투표 없이 올리지 않고 실패), 아니면 투표를 떼고.

        400 검증 오류는 컨테이너가 만들어지지 않은 것이 확실하므로 재전송해도 중복 게시가 없다
        (타임아웃과 다르다: 타임아웃은 재전송하지 않고 조회로 판정한다). 선택지 하나 때문에 그날 글 전체를 잃지 않게 한다.
        """
        try:
            return self.client.create_container(payload)
        except PublishError as exc:
            # 오류 문구에 기대지 않는다: 투표를 붙인 요청이 400 검증 오류면 투표를 바꿔 한 번 더 (다른 원인이면 다시 같은 오류로 실패)
            if not ("poll_attachment" in payload and exc.kind == ErrorKind.VALIDATION and exc.http_status == 400):
                raise
            self._attempt(qid, "create_container", "poll_rejected", str(exc)[:300], exc.kind.value, exc.http_status)
            options = pollmod.default_options(self.s) if pollmod.required(self.s) else []
            if pollmod.required(self.s) and (not options or payload["poll_attachment"] == pollmod.attachment(options)):
                raise  # 기본 선택지까지 거부됐다: 투표 없는 글은 올리지 않는다
            log.warning("투표 선택지가 거부되어 %s 다시 생성: %s", "기본 선택지로" if options else "투표 없이", str(exc)[:200])
            draft = json.loads(c.get("draft_json") or "{}")
            draft["poll"] = options  # 실제로 붙은 투표와 맞춘다 (성과 수집이 없는 투표를 찾지 않게)
            self.db.update("content_posts", {"id": c["id"]}, {"draft_json": json.dumps(draft, ensure_ascii=False),
                                                              "updated_at": iso()})
            retry = {k: v for k, v in payload.items() if k != "poll_attachment"}
            if options:
                retry["poll_attachment"] = pollmod.attachment(options)
            return self.client.create_container(retry)

    def _valid_children(self, children: list[str]) -> list[str]:
        """이전 실행에서 만든 캐러셀 자식 컨테이너 중 아직 유효한(FINISHED/IN_PROGRESS) 것만 재사용."""
        assert self.client is not None
        out = []
        for ch in children:
            try:
                if self.client.container_status(ch).get("status") in ("FINISHED", "IN_PROGRESS"):
                    out.append(ch)
                else:
                    return []
            except PublishError:
                return []
        return out

    def _verify(self, media_id: str) -> dict[str, Any]:
        assert self.client is not None
        try:
            info = self.client.get_media(media_id)
        except PublishError as exc:
            raise PublishError(f"게시 ID {media_id} 조회 실패: {exc}", ErrorKind.UNCERTAIN) from exc
        if str(info.get("id")) != str(media_id):
            raise PublishError(f"게시 ID 불일치 {info.get('id')} != {media_id}", ErrorKind.UNCERTAIN)
        return info

    def _mark_published(self, qid: int, media_id: str, permalink: str, detail: str) -> None:
        self._set(qid, S.PUBLISHED, mode="live", threads_media_id=str(media_id), permalink=permalink or "",
                  published_at=iso(), last_error="", error_kind="")
        self._attempt(qid, "verify", "ok", f"{media_id} {permalink} — {detail}")
        self.db.log("INFO", "published", f"queue {qid} media {media_id}")

    def reconcile(self, content_id: int) -> PublishResult:
        """중단·불확실한 게시를 조회로 판정한다. 재전송하지 않는다."""
        assert self.client is not None
        q = self.queue_row(content_id)
        qid = q["id"]
        since = (parse(q["publishing_started_at"]) or parse(q["updated_at"]) or now()).timestamp() - 600
        container = q["container_id"]
        st = ""
        if container:
            try:
                st = str(self.client.container_status(container).get("status", ""))
            except PublishError as exc:
                if exc.kind == ErrorKind.AUTH:
                    raise
                st = "UNKNOWN"
        found = self.client.find_recent_by_fingerprint(q["text_fingerprint"], since)
        if found:
            self._mark_published(qid, found.get("id", ""), found.get("permalink", ""), f"재조회로 게시 확인 (컨테이너 {st or '-'})")
            return PublishResult(S.PUBLISHED.value, content_id, found.get("id", ""), found.get("permalink", ""), "재조회로 게시 확인", "live")
        if st == "PUBLISHED":
            # 컨테이너는 게시됐는데 목록에서 아직 못 찾음 → 다시 게시하면 중복. 사람 확인 대기.
            self._set(qid, S.PUBLISHING, error_kind=ErrorKind.UNCERTAIN.value, last_error="컨테이너 PUBLISHED, 게시물 ID 미확인")
            self._attempt(qid, "reconcile", "uncertain", "컨테이너 PUBLISHED, 목록에 없음")
            return PublishResult("UNCERTAIN", content_id, detail="컨테이너는 게시됨, 게시물 ID 확인 대기 (재게시 안 함)", mode="live")
        if st in ("FINISHED", "IN_PROGRESS"):
            self._set(qid, S.PROCESSING, error_kind="", last_error="")
            self._attempt(qid, "reconcile", "not_published", f"컨테이너 {st} → 같은 컨테이너로 게시 가능")
            return PublishResult(S.PROCESSING.value, content_id, detail=f"미게시 확인 (컨테이너 {st})", mode="live")
        self._set(qid, S.PENDING, container_id="", error_kind="", last_error=f"컨테이너 {st or '없음'} → 새로 생성")
        self._attempt(qid, "reconcile", "reset", f"컨테이너 {st or '없음'}")
        return PublishResult(S.PENDING.value, content_id, detail=f"컨테이너 {st or '없음'} → 새로 생성", mode="live")
