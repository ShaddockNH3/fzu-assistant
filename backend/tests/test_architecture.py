from __future__ import annotations

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def _imported_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def test_zero_langchain_imports() -> None:
    """严禁在业务代码中引入 langchain* 黑盒抽象（仅允许使用 langgraph 状态机）。"""
    violations: list[str] = []
    for py_file in APP_DIR.rglob("*.py"):
        for mod in _imported_modules(py_file):
            if mod == "langchain" or mod.startswith("langchain_") or mod.startswith("langchain."):
                violations.append(f"{py_file.relative_to(APP_DIR)} -> {mod}")
    assert not violations, f"发现禁止的 langchain 导入: {violations}"


def test_domain_has_no_framework_or_outer_imports() -> None:
    forbidden = ("fastapi", "qdrant_client", "openai", "langgraph", "app.infrastructure", "app.application", "app.api")
    violations: list[str] = []
    for py_file in (APP_DIR / "domain").rglob("*.py"):
        for mod in _imported_modules(py_file):
            if mod.startswith(forbidden):
                violations.append(f"{py_file.name} -> {mod}")
    assert not violations, f"domain 层越界依赖: {violations}"


def test_application_does_not_depend_on_api_or_infrastructure() -> None:
    forbidden = ("fastapi", "qdrant_client", "sqlite3", "app.infrastructure", "app.api")
    violations: list[str] = []
    for py_file in (APP_DIR / "application").rglob("*.py"):
        for mod in _imported_modules(py_file):
            if mod.startswith(forbidden):
                violations.append(f"{py_file.relative_to(APP_DIR)} -> {mod}")
    assert not violations, f"application 层越界依赖: {violations}"
