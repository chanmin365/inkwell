"""원본 볼륨 BlobStore: 임시 쓰기 → 스트리밍 해시 → 원자적 이동(R01).

파일명은 내용 해시(sha256)로 정한다. 원래 파일명은 DB의 Capture·Version 메타데이터에만 둔다.
"""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable

from inkwell.shared.kernel import DiskFull, DomainError, TooLarge


class WriteDenied(DomainError):
    code, status = "write_denied", 500


@dataclass(frozen=True)
class StoredBlob:
    sha256: str
    size: int
    storage_key: str
    head: bytes  # 내용 검사용 앞부분


class FileBlobStore:
    def __init__(self, root: str | Path, max_bytes: int = 200 * 1024 * 1024) -> None:
        self.root = Path(root)
        self.tmp = self.root / ".tmp"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.fail_after_move = False  # 장애 주입: 이동 직후 실패(X03 재현용)

    def path_of(self, storage_key: str) -> Path:
        return self.root / storage_key

    def put_stream(self, chunks: Iterable[bytes]) -> StoredBlob:
        """스트리밍으로 받아 해시를 계산하고, 끝까지 받은 뒤에만 영구 경로로 옮긴다."""
        h = hashlib.sha256()
        size = 0
        head = b""
        fd, tmp_path = tempfile.mkstemp(dir=self.tmp, prefix="up-")
        try:
            with os.fdopen(fd, "wb") as f:
                for c in chunks:
                    size += len(c)
                    if size > self.max_bytes:
                        raise TooLarge(f"파일이 너무 커요(최대 {self.max_bytes // (1024 * 1024)} MiB)")
                    if len(head) < 8192:
                        head += c[: 8192 - len(head)]
                    h.update(c)
                    f.write(c)
                f.flush()
                os.fsync(f.fileno())
            digest = h.hexdigest()
            key = f"{digest[:2]}/{digest[2:4]}/{digest}"
            dest = self.root / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                os.unlink(tmp_path)  # 같은 바이트는 Blob 하나
            else:
                os.replace(tmp_path, dest)  # 같은 파일시스템 안의 원자적 이동
            if self.fail_after_move:
                raise RuntimeError("injected crash after move")
            return StoredBlob(digest, size, key, head)
        except OSError as e:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            if e.errno == errno.ENOSPC:
                raise DiskFull("디스크 공간이 부족해 저장하지 못했어요") from e
            if e.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise WriteDenied("원본 폴더에 쓸 권한이 없어요") from e
            raise
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def put_bytes(self, data: bytes) -> StoredBlob:
        return self.put_stream([data])

    def read(self, storage_key: str) -> bytes:
        return self.path_of(storage_key).read_bytes()

    def delete(self, storage_key: str) -> None:
        p = self.path_of(storage_key)
        if p.exists():
            p.unlink()

    def cleanup_orphans(self, referenced: set[str], grace_seconds: float = 3600, now: float | None = None) -> list[str]:
        """참조 없는 영구 파일·남은 임시 파일을 유예 시간 뒤 지운다(X03)."""
        now = now or time.time()
        removed = []
        for p in self.tmp.glob("*"):
            if now - p.stat().st_mtime > grace_seconds:
                p.unlink()
                removed.append(str(p))
        for p in self.root.glob("??/??/*"):
            key = str(p.relative_to(self.root))
            if key not in referenced and now - p.stat().st_mtime > grace_seconds:
                p.unlink()
                removed.append(key)
        return removed

    def all_keys(self) -> list[str]:
        return [str(p.relative_to(self.root)) for p in self.root.glob("??/??/*")]


class TempFiles:
    """임시 입력 파일(temp 볼륨). 백업·영구 색인과 분리한다."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def write(self, name: str, data: bytes) -> str:
        p = self.root / name
        p.write_bytes(data)
        return str(p)

    def remove(self, path: str | None) -> None:
        if path and os.path.exists(path):
            os.unlink(path)

    def clear(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
