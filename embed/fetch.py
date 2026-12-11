"""빌드 때 한 번: BAAI/bge-m3 공식 ONNX(고정 커밋)를 받아 sha256을 확인한다. 해시가 다르면 빌드 실패."""
import hashlib
import sys
import urllib.request
from pathlib import Path

REV = "5617a9f61b028005a4858fdac845db406aefb181"
FILES = {
    "onnx/model.onnx": "f84251230831afb359ab26d9fd37d5936d4d9bb5d1d5410e66442f630f24435b",
    "onnx/model.onnx_data": "1eebfb28493f67bba03ce0ef64bfdc7fc5a3bd9d7493f818bb1d78cd798416b4",
    "onnx/tokenizer.json": "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790",
}
out = Path(sys.argv[1] if len(sys.argv) > 1 else "/models")
for name, sha in FILES.items():
    p = out / name
    p.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    with urllib.request.urlopen(f"https://huggingface.co/BAAI/bge-m3/resolve/{REV}/{name}", timeout=600) as r, open(p, "wb") as f:
        while chunk := r.read(1 << 22):
            h.update(chunk)
            f.write(chunk)
    if h.hexdigest() != sha:
        sys.exit(f"sha256 mismatch: {name}")
    print("ok", name)
