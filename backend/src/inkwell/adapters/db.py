"""SQLite 어댑터: 마이그레이션·UnitOfWork(트랜잭션 하나 = 유스케이스 하나).

설계서는 PostgreSQL을 기본안으로 했지만, 단일 사용자 노트북 서비스이고 이 저장소의 시험 환경에서
실제로 돌려볼 수 있도록 SQLite(WAL)로 구현했다. 대응 관계:
- SELECT … FOR UPDATE  →  BEGIN IMMEDIATE(쓰기 잠금을 먼저 잡아 취소·커밋을 직렬화)
- 소속 삽입 거부 트리거 →  migrations/001_init.sql 의 trg_membership_run_running
- SKIP LOCKED 작업 큐   →  lease_until 조건부 UPDATE(한 번에 한 작업자만 임대)
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def _connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    if path != ":memory:":
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
    return con


class Tx:
    """트랜잭션 안에서 쓰는 SQL 포트. 유스케이스는 이 객체만 받는다."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        self.after_commit: list[Any] = []

    def q(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        return [dict(r) for r in self.con.execute(sql, params).fetchall()]

    def one(self, sql: str, *params: Any) -> dict[str, Any] | None:
        r = self.con.execute(sql, params).fetchone()
        return dict(r) if r else None

    def val(self, sql: str, *params: Any) -> Any:
        r = self.con.execute(sql, params).fetchone()
        return None if r is None else r[0]

    def x(self, sql: str, *params: Any) -> int:
        return self.con.execute(sql, params).rowcount

    def insert(self, table: str, row: dict[str, Any]) -> None:
        cols = list(row)
        vals = [json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in row.values()]
        self.con.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)

    def update(self, table: str, key: dict[str, Any], row: dict[str, Any]) -> int:
        sets = ",".join(f"{k}=?" for k in row)
        where = " AND ".join(f"{k}=?" for k in key)
        vals = [json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in row.values()]
        return self.con.execute(f"UPDATE {table} SET {sets} WHERE {where}", vals + list(key.values())).rowcount


class Database:
    """DB 파일 하나. uow()가 트랜잭션 경계, read()는 읽기 전용 스냅샷."""

    def __init__(self, path: str, migrations_prefix: str = "0") -> None:
        self.path = path
        self._prefix = migrations_prefix
        self._mem: sqlite3.Connection | None = _connect(path) if path == ":memory:" else None
        self._lock = threading.RLock()
        self.fail_on_commit = False  # 장애 주입(테스트): 커밋 직전 실패

    def migrate(self) -> list[str]:
        """번호 순 SQL 마이그레이션 적용. 적용 이력은 schema_migrations 표."""
        con = self._conn()
        con.execute("CREATE TABLE IF NOT EXISTS schema_migrations(name TEXT PRIMARY KEY, applied_at TEXT)")
        done = {r[0] for r in con.execute("SELECT name FROM schema_migrations")}
        applied = []
        for f in sorted(MIGRATIONS.glob(f"{self._prefix}*.sql")):
            if f.name in done:
                continue
            con.executescript("BEGIN;" + f.read_text(encoding="utf-8") + f";INSERT INTO schema_migrations VALUES('{f.name}', datetime('now'));COMMIT;")
            applied.append(f.name)
        if self._mem is None:
            con.close()
        return applied

    def _conn(self) -> sqlite3.Connection:
        return self._mem if self._mem is not None else _connect(self.path)

    @contextmanager
    def uow(self, immediate: bool = True) -> Iterator[Tx]:
        """쓰기 트랜잭션. BEGIN IMMEDIATE로 시작해 동시 쓰기를 직렬화한다."""
        con = self._conn()
        lock = self._lock if self._mem is not None else None
        if lock:
            lock.acquire()
        tx = Tx(con)
        try:
            con.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield tx
            if self.fail_on_commit:
                raise sqlite3.OperationalError("injected commit failure")
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        finally:
            if lock:
                lock.release()
            if self._mem is None:
                con.close()
        for fn in tx.after_commit:
            fn()

    @contextmanager
    def read(self) -> Iterator[Tx]:
        con = self._conn()
        lock = self._lock if self._mem is not None else None
        if lock:
            lock.acquire()
        try:
            con.execute("BEGIN")
            yield Tx(con)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        finally:
            if lock:
                lock.release()
            if self._mem is None:
                con.close()


def loads(s: Any, default: Any = None) -> Any:
    if s is None or s == "":
        return default
    if isinstance(s, (dict, list)):
        return s
    return json.loads(s)
