"""gpt-oss 실측에서 나온 응답 모양(출력 한도 초과로 JSON이 잘림)을 재현해 어댑터가 버티는지 본다."""
import json

from inkwell.adapters.ai.local_ai import OpenAiCompatAi


class Fake(OpenAiCompatAi):
    def __init__(self, limit_chars):
        super().__init__()
        self.limit, self.calls = limit_chars, []

    def _post(self, path, payload):
        body = payload["messages"][1]["content"]
        ids = [x.split("]")[0] for x in body.split("\n[")[1:]] or []
        self.calls.append((len(body), payload["temperature"], payload["max_tokens"]))
        if len(body) > self.limit:  # 실측: finish=length, 잘린 JSON
            return {"choices": [{"finish_reason": "length", "message": {"content": '{"title": "자바 GUI", "topics": [{"na'}}]}
        sid = ids[0] if ids else "s0"
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(
            {"title": "자바 GUI", "summary": "Swing 컴포넌트를 다룬다.", "summary_segment_ids": [sid],
             "topics": [{"name": "Java GUI", "segment_id": sid, "main": True}], "ownership": "reference",
             "primary_topic": {"name": "Java", "segment_id": sid}, "segment_ids": [sid], "ownership_segment_id": sid}, ensure_ascii=False)}}]}


def segs(n):
    return [{"id": f"s{i}", "text": "JFrame 내용 " * 40} for i in range(n)]


def test_출력_한도로_잘리면_두번째는_온도를_바꾸고_그래도_잘리면_반으로_나눠_합친다():
    ai = Fake(limit_chars=3000)
    out = ai.profile({"title": "참고4", "segments": segs(12)}, [])
    assert [t["name"] for t in out["topics"]] == ["Java", "Java GUI"] and out["topics"][0]["main"] and not out["topics"][1]["main"]
    assert ai.calls[0][1] == 0 and ai.calls[1][1] == 0.3  # 같은 입력을 같은 설정으로 반복하지 않음
    assert all(c[2] == 3000 for c in ai.calls)


def test_한도와_무관한_형식_오류는_나누지_않고_오류로_올린다():
    class Bad(Fake):
        def _post(self, path, payload):
            self.calls.append(1)
            return {"choices": [{"finish_reason": "stop", "message": {"content": "설명문입니다"}}]}
    ai = Bad(0)
    try:
        ai.profile({"title": "t", "segments": segs(4)}, [])
        assert False
    except ValueError as e:
        assert "finish=stop" in str(e) and len(ai.calls) == 2


def test_빠른_요약_분류도_출력_한도로_잘리면_앞부분_절반으로_다시():
    ai = Fake(limit_chars=2600)
    out = ai.summarize("참고4", segs(12), ["Java"])
    assert out["topics"][0] == {"name": "Java", "segment_id": out["topics"][0]["segment_id"], "main": True}
    assert len(ai.calls) >= 3 and ai.calls[-1][0] < ai.calls[0][0]


def test_세_단계_주제에서_가운데를_대표_주제로_세부는_태그로():
    from inkwell.adapters.ai.local_ai import validate_profile
    out = validate_profile({"topic_path": ["요리", "제빵", "크루아상"], "primary_topic": {"name": "크루아상", "segment_id": "s1"},
                            "detail_topics": [{"name": "버터 비율", "segment_id": "s1"}]}, {"s1"})
    assert out["topics"][0] == {"name": "제빵", "segment_id": "s1", "main": True, "field": "요리"}  # 넓은 분야는 통 이름이 아니라 참고 정보
    assert [t["name"] for t in out["topics"][1:]] == ["크루아상", "버터 비율"]


def test_한국어_판정은_코드_이름을_영어_문장으로_세지_않는다():
    from inkwell.extraction.domain import summary_ok
    assert summary_ok("React의 useState와 useEffect로 할 일 목록 앱을 만든 실습이다. localStorage에 todos를 저장하고 AbortController로 정리 함수를 처리했다.")
    assert not summary_ok("This document explains how to use React hooks to build a todo list app.")
