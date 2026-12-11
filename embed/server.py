"""INKWELL 로컬 임베더: BAAI/bge-m3 공식 ONNX를 Docker 안에서 직접 실행(Ollama·외부 API 키 없음).

전처리: XLM-R 토크나이저, 최대 512토큰 자르기, CLS 토큰 벡터, L2 정규화(=bge-m3 dense, 2026-12-09 Ollama bge-m3와 코사인 1.0000 확인).
GET /info → {ready, index_id, dim}; POST /embed {texts:[...]} → {index_id, dim, vectors: base64(float32)}
"""
import base64
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

M = os.environ.get("EMBED_MODEL_DIR", "/models/onnx")
MAX = 512
REV = "5617a9f6"
_sha = hashlib.sha256(open(os.path.join(M, "model.onnx_data"), "rb").read(1 << 24)).hexdigest()[:12]  # 앞 16MB 지문(전체 해시는 빌드 때 확인)
INDEX_ID = f"bge-m3-onnx@{REV}:{_sha}:cls-l2:max{MAX}"
opts = ort.SessionOptions()
opts.intra_op_num_threads = int(os.environ.get("EMBED_THREADS", "4"))
SESSION = ort.InferenceSession(os.path.join(M, "model.onnx"), opts, providers=["CPUExecutionProvider"])
TOK = Tokenizer.from_file(os.path.join(M, "tokenizer.json"))
TOK.enable_truncation(MAX)
TOK.enable_padding(pad_id=1, pad_token="<pad>")
LOCK = threading.Lock()  # 추론은 한 번에 하나(동시 요청이 메모리·CPU를 나눠 먹다 시간 초과→재요청으로 쌓이는 것 방지)


def embed(texts: list[str]) -> np.ndarray:
    out = []
    for i in range(0, len(texts), 16):
        enc = TOK.encode_batch([t or " " for t in texts[i:i + 16]])
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        with LOCK:
            tok = SESSION.run(["token_embeddings"], {"input_ids": ids, "attention_mask": mask})[0]
        cls = tok[:, 0]
        out.append(cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-12))
    return np.concatenate(out).astype(np.float32)


class H(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict) -> None:
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self) -> None:
        if self.path == "/info":
            return self._send(200, {"ready": True, "index_id": INDEX_ID, "dim": 1024, "model": "BAAI/bge-m3 (official ONNX)"})
        self._send(404, {})

    def do_POST(self) -> None:
        if self.path != "/embed":
            return self._send(404, {})
        try:
            texts = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))["texts"]
            v = embed([str(t)[:4000] for t in texts][:256])
        except Exception as e:  # noqa: BLE001
            return self._send(400, {"error": type(e).__name__})
        self._send(200, {"index_id": INDEX_ID, "dim": int(v.shape[1]), "vectors": base64.b64encode(v.tobytes()).decode()})

    def log_message(self, *a) -> None:  # 본문은 남기지 않음
        pass


if __name__ == "__main__":
    embed(["준비"])  # 첫 요청 지연 줄이기
    ThreadingHTTPServer(("0.0.0.0", 8100), H).serve_forever()
