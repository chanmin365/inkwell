"""pytest 공통 설정: src를 import 경로에 둔다(pyproject의 pythonpath와 동일)."""
import sys, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
