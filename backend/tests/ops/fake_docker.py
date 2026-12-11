#!/usr/bin/env python3
"""restore.sh·backup.sh 검증용 가짜 docker(시험 전용). compose 명령을 기록하고, `run … api python -m inkwell.ops.cli`는
-v 마운트와 data 볼륨(FAKE_DATA)을 호스트 경로로 바꿔 실제 CLI를 실행한다. 서비스 상태는 FAKE_STATE 파일에 남긴다."""
import json, os, subprocess, sys
from pathlib import Path

state = Path(os.environ["FAKE_STATE"])
log = Path(os.environ["FAKE_LOG"])
args = sys.argv[1:]
with log.open("a") as f:
    f.write(" ".join(args) + "\n")
st = json.loads(state.read_text()) if state.exists() else {"api": "up", "worker": "up", "web": "up"}
if args[:1] == ["compose"]:
    a = args[1:]
    if a[0] == "stop":
        for s in a[1:] or ["api", "worker", "web"]:
            if not s.startswith("-"):
                st[s] = "down"
    elif a[0] in ("start",):
        for s in a[1:]:
            st[s] = "up"
    elif a[0] == "up":
        st = {k: "up" for k in st}
    elif a[0] == "exec":  # health 확인: api가 up이면 성공
        state.write_text(json.dumps(st)); sys.exit(0 if st.get("api") == "up" else 1)
    elif a[0] == "run":
        maps = {"/data": os.environ["FAKE_DATA"]}
        i = 1
        while i < len(a) and a[i].startswith("-"):
            if a[i] == "-v":
                h, c = a[i + 1].split(":")[:2]; maps[c] = h; i += 2
            elif a[i] in ("--user",):
                i += 2
            else:
                i += 1
        cmd = a[i + 1:]  # 서비스 이름 다음
        cmd = [next((x.replace(c, h, 1) for c, h in sorted(maps.items(), key=lambda kv: -len(kv[0])) if x.startswith(c)), x) for x in cmd]
        if cmd[:1] == ["chown"]:
            state.write_text(json.dumps(st)); sys.exit(0)
        if os.environ.get("FAKE_FAIL_RESTORE") and "restore" in cmd:  # 복원 단계 장애 주입(예: 용량 부족·권한)
            print('{"ok": false, "reason": "injected"}'); state.write_text(json.dumps(st)); sys.exit(1)
        cmd = [sys.executable if cmd[0] == "python" else cmd[0]] + cmd[1:]
        r = subprocess.run(cmd, env={**os.environ, "PYTHONPATH": os.environ["INKWELL_SRC"]})
        state.write_text(json.dumps(st)); sys.exit(r.returncode)
state.write_text(json.dumps(st))
