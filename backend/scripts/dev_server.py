"""개발 도구(제품 기본 실행 아님): api + worker를 한 프로세스로 띄우고, 로컬 AI 대신 ScriptedAi(규칙 기반 모의 응답)를 쓴다.

    python scripts/dev_server.py --data /tmp/inkwell-dev --static ../frontend/dist --port 8765 [--seed]

모델 없이 화면·흐름을 확인할 때만 쓴다. 실제 실행은 docker compose(gpt-oss 연결)다.
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from inkwell.adapters.ai.local_ai import ScriptedAi  # noqa: E402
from inkwell.adapters.blobstore import FileBlobStore, TempFiles  # noqa: E402
from inkwell.adapters.db import Database  # noqa: E402
from inkwell.adapters.http.app import create_app  # noqa: E402
from inkwell.adapters.parsers import Parsers  # noqa: E402
from inkwell.adapters.visual_fetch import OfflineFetcher  # noqa: E402
from inkwell.bootstrap.container import build_container  # noqa: E402
from inkwell.bootstrap.worker import Worker  # noqa: E402
from inkwell.shared.app import Deps, Settings  # noqa: E402
from inkwell.shared.kernel import SystemClock, UuidIds  # noqa: E402
from support.harness import scripted_intent, scripted_posting, scripted_profile  # noqa: E402

TOPICS = {"학교 축제": ["학교 축제", "학교축제"], "장학금": ["장학금"], "향수 체험": ["향수 체험", "향을 조합"], "졸업프로젝트": ["졸업프로젝트", "캡스톤"], "포트폴리오": ["포트폴리오"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/tmp/inkwell-dev")
    ap.add_argument("--static", default=str(ROOT.parent / "frontend" / "dist"))
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--seed", action="store_true", help="tests/fixtures/build.py 합성 자료를 넣는다")
    a = ap.parse_args()
    root = Path(a.data)
    root.mkdir(parents=True, exist_ok=True)
    db, tdb = Database(str(root / "inkwell.db")), Database(str(root / "temp.db"), "temp_")
    db.migrate()
    tdb.migrate()
    ai = ScriptedAi(profiles=scripted_profile(TOPICS), postings=scripted_posting, intents=scripted_intent)
    s = Settings(data_dir=str(root), allowed_hosts=("localhost", "127.0.0.1"))
    c = build_container(Deps(db, tdb, FileBlobStore(root / "originals"), TempFiles(root / "temp"), ai, SystemClock(), UuidIds(), OfflineFetcher(), Parsers(), s))
    w = Worker(c)
    if a.seed:
        import importlib.util
        import uuid

        from inkwell.catalog.application import CaptureItem

        spec = importlib.util.spec_from_file_location("build", ROOT / "tests" / "fixtures" / "build.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        files = m.build(root / "fixtures")
        for name in files:
            c.capture.execute(str(uuid.uuid4()), [CaptureItem("f", "file", "drop", filename=name, chunks=[(root / "fixtures" / name).read_bytes()])])

    def loop() -> None:
        while True:
            w.heartbeat()
            if not w.run_once():
                time.sleep(0.3)

    threading.Thread(target=loop, daemon=True).start()
    import uvicorn

    uvicorn.run(create_app(c, a.static), host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
