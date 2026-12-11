"""백업·복원 CLI(스크립트가 컨테이너 안에서 부른다). 종료 코드 0=성공, 1=실패(현재 자료실 유지).

    python -m inkwell.ops.cli backup  --data /data --out /backups/<이름>
    python -m inkwell.ops.cli verify  --backup /restore
    python -m inkwell.ops.cli restore --backup /restore --data /data
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from inkwell.ops.application import create_backup, restore_backup, verify_backup


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="inkwell.ops.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup"); b.add_argument("--data", required=True); b.add_argument("--out", required=True)
    v = sub.add_parser("verify"); v.add_argument("--backup", required=True)
    r = sub.add_parser("restore"); r.add_argument("--backup", required=True); r.add_argument("--data", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "backup":
            out = create_backup(str(Path(a.data) / "inkwell.db"), str(Path(a.data) / "originals"), a.out)
            print(json.dumps({"ok": True, **out}, ensure_ascii=False))
            return 0
        if a.cmd == "verify":
            if not (Path(a.backup) / "manifest.json").exists():
                print(json.dumps({"ok": False, "reason": "no_manifest"}, ensure_ascii=False))
                return 1
            bad = verify_backup(a.backup)
            print(json.dumps({"ok": not bad, "failed": bad}, ensure_ascii=False))
            return 0 if not bad else 1
        res = restore_backup(a.backup, a.data)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 1
    except Exception as e:  # noqa: BLE001 — 실패해도 현재 자료실은 건드리지 않은 상태
        print(json.dumps({"ok": False, "reason": type(e).__name__, "detail": str(e)[:200]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
