"""의존 방향(원칙 1): domain은 shared·같은 계층 domain·표준 라이브러리만, application은 adapters를 import하지 않는다."""
import ast
import pathlib

SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "inkwell"


def imports(p):
    out = []
    for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
        if isinstance(n, ast.ImportFrom) and n.module:
            out.append(n.module)
        elif isinstance(n, ast.Import):
            out += [a.name for a in n.names]
    return out


def test_domain은_바깥을_모른다():
    for p in SRC.glob("*/domain.py"):
        bad = [m for m in imports(p) if m.startswith("inkwell") and not (m.startswith("inkwell.shared.kernel") or m.endswith(".domain"))]
        bad += [m for m in imports(p) if m.split(".")[0] in ("starlette", "sqlite3", "openpyxl", "numpy", "PIL")]
        assert not bad, (p, bad)


def test_application은_어댑터를_import하지_않는다():
    for p in [x for x in SRC.glob("*/application.py") if x.parent.name != "ops"]:  # ops는 설계서 §5의 어댑터 묶음
        bad = [m for m in imports(p) if m.startswith("inkwell.adapters") or m.split(".")[0] in ("starlette", "sqlite3", "openpyxl", "PIL")]
        assert not bad, (p, bad)
