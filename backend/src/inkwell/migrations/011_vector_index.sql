-- 2026-12-09 Ollama 없이 의미 검색: 로컬 ONNX 임베더의 벡터를 색인 식별자(모델·전처리)별로 따로 보관.
-- 예전 seg_vectors(Ollama bge-m3)는 그대로 두고 섞지 않는다. 검색은 settings.semantic_index(검증 후 전환)의 색인만 쓴다.
CREATE TABLE seg_vectors2 (
  segment_id TEXT NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
  index_id TEXT NOT NULL,
  vec BLOB NOT NULL,
  PRIMARY KEY (segment_id, index_id)
);
CREATE INDEX seg_vectors2_index ON seg_vectors2(index_id);
