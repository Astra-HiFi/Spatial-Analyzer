"""#122: Vorhersage und Freigabe haben genau einen gemeinsamen Aufrufer."""
import ast
from pathlib import Path


def test_pipeline_owns_release():
    root = Path(__file__).resolve().parents[1] / "spatial_analyzer"
    calls = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases = {"validate_no_harm"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                aliases.update(a.asname or a.name for a in node.names if a.name == "validate_no_harm")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if ast.unparse(node.func).split(".")[-1] in aliases:
                    calls.append(path)
                if ast.unparse(node.func).split(".")[-1] == "NoHarmResult":
                    assert path == root / "eq_solver.py", path
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                if ast.unparse(node.value).endswith("NoHarmStatus.SAFE"):
                    assert path == root / "eq_solver.py", path
    assert calls == [root / "pipeline.py"]
