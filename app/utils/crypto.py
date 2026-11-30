"""STATE_DB_KEY 기반 대칭 암호화 (Fernet = AES-128-CBC + HMAC-SHA256, 키는 PBKDF2-SHA256 39만 회).

용도
- 공개 저장소의 state 브랜치에 SQLite DB를 올릴 때 (성과·운영 이력 보호)
- 갱신된 Threads 장기 토큰 보관 (GitHub Secrets는 워크플로에서 쓸 수 없으므로 암호화 파일로 이어 쓴다)
파일 형식: b"IFv1" + salt(16) + fernet_token
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

MAGIC = b"IFv1"
ITERATIONS = 390_000


class CryptoError(RuntimeError):
    pass


def _fernet(password: str, salt: bytes) -> Fernet:
    if not password:
        raise CryptoError("STATE_DB_KEY가 없습니다")
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8"))))


def encrypt_bytes(data: bytes, password: str) -> bytes:
    salt = os.urandom(16)
    return MAGIC + salt + _fernet(password, salt).encrypt(data)


def decrypt_bytes(blob: bytes, password: str) -> bytes:
    if not blob.startswith(MAGIC):
        raise CryptoError("IssueFlow 암호화 파일 형식이 아닙니다")
    salt, token = blob[4:20], blob[20:]
    try:
        return _fernet(password, salt).decrypt(token)
    except InvalidToken as exc:
        raise CryptoError("복호화 실패: STATE_DB_KEY가 다르거나 파일이 손상됐습니다") from exc


def encrypt_file(src: Path, dst: Path, password: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    tmp.write_bytes(encrypt_bytes(src.read_bytes(), password))
    tmp.replace(dst)


def decrypt_file(src: Path, dst: Path, password: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    tmp.write_bytes(decrypt_bytes(src.read_bytes(), password))
    tmp.replace(dst)
