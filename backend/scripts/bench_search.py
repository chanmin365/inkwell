"""M02 측정 도구: 자료 1,000개 / 구간 10,000개에서 예열 후 대표 질의 30개 × 3회, 첫 페이지 응답 시간(의미 검색·AI 답 제외).

    python scripts/bench_search.py /tmp/bench
"""
import random, sys, time, uuid, statistics
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from support.harness import App  # noqa: E402

root = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/bench"); root.mkdir(parents=True, exist_ok=True)
app = App(root)
random.seed(7)
W = "축제 무대 음향 마이크 견적 장학금 마감 연장 공지 회의록 배치도 부스 향수 체험 프론트엔드 리액트 도커 예산 현수막 조명 스피커 대여 학기 신청 안내 포스터 디자인 회고 과제 발표 강의 교안 자료구조 그래프 힙 정렬".split()
for i in range(1000):
    body = "\n\n".join(" ".join(random.choice(W) for _ in range(12)) + f" 항목{i}-{j} {random.randint(1000, 999999):,}원" for j in range(10))
    app.c.capture.execute(str(uuid.uuid4()), [__import__("inkwell.catalog.application", fromlist=["CaptureItem"]).CaptureItem("k", "text", text=body)])
app.ai.embed_down = True  # 의미 검색 제외
app.settle()
segs = app.val("SELECT COUNT(*) FROM segments")
qs = [" ".join(random.sample(W, 2)) for _ in range(28)] + ["항목500-3", "350,000원"]
for q in qs[:5]:
    app.c.search.execute(q, with_semantic=False)
ts = []
for _ in range(3):
    for q in qs:
        t = time.perf_counter(); app.c.search.execute(q, with_semantic=False); ts.append(time.perf_counter() - t)
ts.sort()
print(f"docs=1000 segments={segs} runs={len(ts)} p50={statistics.median(ts)*1000:.0f}ms p95={ts[int(len(ts)*0.95)-1]*1000:.0f}ms max={ts[-1]*1000:.0f}ms")
