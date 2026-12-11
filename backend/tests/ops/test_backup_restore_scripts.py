"""scripts/backup.sh·restore.sh 흐름 검증(가짜 docker로 compose 호출을 흉내 내고, 백업·복원은 실제 CLI·실제 파일로).

- 정상 백업 → 빈 저장소 복원 → 원본 해시·메모·원문 위치(locator) 비교
- 손상 백업 → 서비스를 멈추지 않고 거부, 기존 자료실 그대로
- 복원 단계에서 실패 → 기존 자료실 그대로, 서비스 다시 켜짐(health 확인)
"""
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

from support.harness import App

ROOT = Path(__file__).resolve().parents[3]


def snapshot(data: Path) -> dict:
    con = sqlite3.connect(data / "inkwell.db")
    out = {
        "blobs": sorted((r[0], hashlib.sha256((data / "originals" / r[1]).read_bytes()).hexdigest()) for r in con.execute("SELECT sha256, storage_key FROM blobs")),
        "memos": sorted(r[0] for r in con.execute("SELECT body FROM annotations")),
        "locators": sorted(con.execute("SELECT id, version_id, locator FROM segments").fetchall()),
        "docs": con.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
    }
    con.close()
    return out


@pytest.fixture
def env(tmp_path):
    proj = tmp_path / "proj"
    (proj / "scripts").mkdir(parents=True)
    for s in ("backup.sh", "restore.sh"):
        shutil.copy(ROOT / "scripts" / s, proj / "scripts" / s)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").symlink_to(ROOT / "backend" / "tests" / "ops" / "fake_docker.py")
    data = tmp_path / "data"
    data.mkdir()
    app = App(data, {"학교 축제": ["학교 축제"]})
    r = app.put_file("회고.md", "학교 축제 회고\n\n나는 무대 진행표를 만들었다. 총액 350,000원".encode())
    app.put_file("표.csv", "품목,수량,단가\n무선 마이크,2,175000\n".encode())
    app.settle()
    seg = app.q("SELECT id FROM segments WHERE version_id=? ORDER BY ordinal", r["version_id"])[1]["id"]
    app.c.annotate.create(r["version_id"], "복원 검증용 메모", seg)
    e = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_STATE": str(tmp_path / "state.json"), "FAKE_LOG": str(tmp_path / "docker.log"),
         "FAKE_DATA": str(data), "INKWELL_SRC": str(ROOT / "backend" / "src")}
    return proj, data, e, tmp_path


def sh(proj, e, *args):
    return subprocess.run(["bash", *args], cwd=proj, env=e, capture_output=True, text=True, timeout=120)


def state(tmp):
    return json.loads((tmp / "state.json").read_text())


def test_정상_백업을_빈_저장소에_복원하면_해시_메모_위치가_같다(env):
    proj, data, e, tmp = env
    before = snapshot(data)
    r = sh(proj, e, "scripts/backup.sh", "bk1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert state(tmp)["worker"] == "up"  # 백업 뒤 worker 다시 켜짐
    empty = tmp / "empty-data"
    empty.mkdir()
    r = sh(proj, {**e, "FAKE_DATA": str(empty)}, "scripts/restore.sh", "backups/bk1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert snapshot(empty) == before
    assert all(v == "up" for v in state(tmp).values()) and "서비스가 다시 열렸어요" in r.stdout


def test_손상된_백업은_서비스를_멈추지_않고_거부하고_자료실은_그대로(env):
    proj, data, e, tmp = env
    before = snapshot(data)
    assert sh(proj, e, "scripts/backup.sh", "bk2").returncode == 0
    victim = next(p for p in (proj / "backups" / "bk2" / "originals").rglob("*") if p.is_file())
    victim.write_bytes(b"tampered")
    (tmp / "docker.log").write_text("")
    r = sh(proj, e, "scripts/restore.sh", "backups/bk2")
    assert r.returncode == 1 and "손상" in r.stdout
    assert "compose stop" not in (tmp / "docker.log").read_text()  # 서비스를 멈추지 않음
    assert all(v == "up" for v in state(tmp).values()) and snapshot(data) == before


def test_복원_단계에서_실패해도_서비스가_다시_열리고_자료실은_그대로(env):
    proj, data, e, tmp = env
    assert sh(proj, e, "scripts/backup.sh", "bk3").returncode == 0
    before = snapshot(data)
    r = sh(proj, {**e, "FAKE_FAIL_RESTORE": "1"}, "scripts/restore.sh", "backups/bk3")
    assert r.returncode == 1 and "복원 실패" in r.stdout
    log = (tmp / "docker.log").read_text()
    assert "compose stop api worker web" in log and log.rstrip().splitlines()[-1].startswith("compose exec")  # 멈췄다가 다시 켜고 health 확인
    assert all(v == "up" for v in state(tmp).values()) and "서비스가 다시 열렸어요" in r.stdout
    assert snapshot(data) == before
