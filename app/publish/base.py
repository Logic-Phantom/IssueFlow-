"""게시 계층 공통: 오류 분류와 Publisher 인터페이스."""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorKind(str, Enum):
    AUTH = "AUTH"                # 토큰 만료·무효 (code 190, HTTP 401)
    PERMISSION = "PERMISSION"    # 권한 없음 (code 10, 200~299, HTTP 403)
    RATE_LIMIT = "RATE_LIMIT"    # 호출·게시 한도 (code 4, 17, 32, 613, HTTP 429)
    VALIDATION = "VALIDATION"    # 잘못된 요청 (HTTP 400 기타, 링크 5개 초과 등)
    MEDIA = "MEDIA"              # 미디어 처리 실패 (컨테이너 ERROR)
    TRANSIENT = "TRANSIENT"      # 5xx·네트워크·일시 오류 → 재시도 가능
    UNCERTAIN = "UNCERTAIN"      # 게시 요청 후 응답을 못 받음 → 재전송 금지, 조회로 판정
    QUOTA = "QUOTA"              # 무료 한도(미디어 호스팅 등) 초과
    UNKNOWN = "UNKNOWN"


RETRYABLE = {ErrorKind.TRANSIENT}


class PublishError(RuntimeError):
    def __init__(self, message: str, kind: ErrorKind = ErrorKind.UNKNOWN, http_status: int | None = None,
                 code: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status
        self.code = code

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE


def classify(http_status: int | None, body: Any) -> ErrorKind:
    err = (body or {}).get("error", body or {}) if isinstance(body, dict) else {}
    code = err.get("code") if isinstance(err, dict) else None
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    msg = str(err.get("message") or err.get("error_message") or "") if isinstance(err, dict) else ""
    etype = str(err.get("type") or err.get("error_type") or "") if isinstance(err, dict) else ""
    transient = bool(err.get("is_transient")) if isinstance(err, dict) else False
    if http_status == 401 or code == 190 or ("OAuthException" in etype and ("expired" in msg.lower() or "validat" in msg.lower())):
        return ErrorKind.AUTH
    if http_status == 429 or code in (4, 17, 32, 613) or "rate limit" in msg.lower() or "limit reached" in msg.lower():
        return ErrorKind.RATE_LIMIT
    if http_status == 403 or code == 10 or (code is not None and 200 <= code <= 299):
        return ErrorKind.PERMISSION
    if transient or (http_status is not None and http_status >= 500) or code in (1, 2):
        return ErrorKind.TRANSIENT
    if http_status == 400:
        return ErrorKind.VALIDATION
    return ErrorKind.UNKNOWN


class Publisher:
    """게시 대상 플랫폼 인터페이스 (현재 구현: Threads)."""

    def create_container(self, params: dict[str, Any]) -> str:
        raise NotImplementedError

    def container_status(self, container_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def publish(self, creation_id: str) -> str:
        raise NotImplementedError

    def find_recent_by_fingerprint(self, fingerprint: str, since_ts: float) -> dict[str, Any] | None:
        raise NotImplementedError
