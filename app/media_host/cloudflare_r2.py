"""Cloudflare R2 공개 미디어 호스팅 (무료 한도: 저장 10GB, Class A 100만 회/월).

S3 호환 API에 AWS SigV4 서명으로 PUT/HEAD/DELETE (추가 의존성 없음).
공개 URL은 버킷에 연결한 r2.dev 또는 사용자 도메인(CLOUDFLARE_R2_PUBLIC_URL).
주의: R2는 무료 한도 안이라도 Cloudflare 계정에 결제 수단 등록을 요구한다 → 기본값은 GitHub Pages.
"""

from __future__ import annotations

import hashlib
import hmac
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx

from app.ai.usage import UsageLedger
from app.config import env
from app.database.db import get_db
from app.media_host.base import HostError, HostQuotaExceeded, MediaHost, Uploaded

REQUIRED = ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID", "CLOUDFLARE_R2_SECRET_ACCESS_KEY",
            "CLOUDFLARE_R2_BUCKET", "CLOUDFLARE_R2_PUBLIC_URL")


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sigv4_headers(method: str, host: str, path: str, payload_hash: str, access_key: str, secret_key: str,
                  region: str = "auto", service: str = "s3", now: datetime | None = None,
                  extra: dict[str, str] | None = None) -> dict[str, str]:
    t = now or datetime.now(timezone.utc)
    amz_date, date = t.strftime("%Y%m%dT%H%M%SZ"), t.strftime("%Y%m%d")
    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    headers.update({k.lower(): v for k, v in (extra or {}).items()})
    signed = ";".join(sorted(headers))
    canonical = "\n".join([method, path, "", "".join(f"{k}:{headers[k].strip()}\n" for k in sorted(headers)), signed, payload_hash])
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + secret_key).encode(), date), region), service), "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={sig}"
    return headers


class R2Host(MediaHost):
    name = "cloudflare_r2"

    def __init__(self, settings, http: httpx.Client | None = None):
        conf = settings.get("media_host.cloudflare_r2", {}) or {}
        self.max_bytes = int(conf.get("max_total_bytes", 9_000_000_000))
        self.max_class_a = int(conf.get("max_monthly_class_a", 900_000))
        self.http = http or httpx.Client(timeout=120)
        self.settings = settings

    def available(self) -> tuple[bool, str]:
        missing = [k for k in REQUIRED if not env(k)]
        return (not missing, "R2 준비됨" if not missing else f"R2 설정 누락: {missing}")

    @property
    def host(self) -> str:
        return f"{env('CLOUDFLARE_ACCOUNT_ID')}.r2.cloudflarestorage.com"

    def _path(self, key: str) -> str:
        return f"/{env('CLOUDFLARE_R2_BUCKET')}/{quote(key)}"

    def _req(self, method: str, key: str, body: bytes = b"", extra: dict[str, str] | None = None) -> httpx.Response:
        ph = hashlib.sha256(body).hexdigest()
        h = sigv4_headers(method, self.host, self._path(key), ph, env("CLOUDFLARE_R2_ACCESS_KEY_ID"),
                          env("CLOUDFLARE_R2_SECRET_ACCESS_KEY"), extra=extra)
        return self.http.request(method, f"https://{self.host}{self._path(key)}", headers=h, content=body)

    def used_bytes(self) -> int:
        db = get_db(self.settings)
        r = db.one("SELECT COALESCE(SUM(bytes),0) AS b FROM content_assets WHERE host_file_id LIKE 'r2:%' AND cleaned_at = ''")
        return int(r["b"] if r else 0)

    def upload(self, file_path: Path, key_hint: str) -> Uploaded:
        ok, why = self.available()
        if not ok:
            raise HostError(why)
        data = Path(file_path).read_bytes()
        if self.used_bytes() + len(data) > self.max_bytes:
            raise HostQuotaExceeded("R2 무료 저장 한도 초과 예상")
        ledger = UsageLedger(get_db(self.settings))
        month_calls = sum(r["calls"] for r in ledger.summary(31) if r["provider"] == "r2_class_a")
        if month_calls >= self.max_class_a:
            raise HostQuotaExceeded("R2 Class A 무료 요청 한도 초과 예상")
        key, i = f"media/{key_hint}", 1
        while self._req("HEAD", key).status_code == 200:  # 덮어쓰지 않는다
            stem, dot, ext = key_hint.rpartition(".")
            key = f"media/{stem}-{i}.{ext}" if dot else f"media/{key_hint}-{i}"
            i += 1
        ctype = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        r = self._req("PUT", key, data, extra={"content-type": ctype})
        ledger.add("r2_class_a", nbytes=len(data))
        if r.status_code not in (200, 201):
            raise HostError(f"R2 업로드 실패 {r.status_code}: {r.text[:200]}")
        return Uploaded(f"r2:{key}", self.get_public_url(f"r2:{key}"), len(data))

    def get_public_url(self, file_id: str) -> str:
        return f"{env('CLOUDFLARE_R2_PUBLIC_URL').rstrip('/')}/{file_id.removeprefix('r2:')}"

    def cleanup(self, file_id: str) -> None:
        r = self._req("DELETE", file_id.removeprefix("r2:"))
        if r.status_code not in (200, 204, 404):
            raise HostError(f"R2 삭제 실패 {r.status_code}")
